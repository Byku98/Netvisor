"""Hostname evidence folder (issue #49 M1) — per-IP candidate names.

The scapy parser (services/parser.py) emits per-packet HINT tuples:

    (source, name, target_ip, confidence)

for every observed hostname claim (DHCP option 12, DHCP vendor class,
mDNS A/AAAA/SRV/PTR + queries, NBNS registrations, DNS answers/PTR
queries). This module FOLDS the hints into per-IP evidence aggregates —
like the classifier's behavior fold, folding is order-independent in its
dominant case (max confidence wins per candidate name, repeats bump the
count), so session builds (collect_hostnames over the packet list) and
the live mission merge (fold per chunk packet) always agree.

Two packet-order caveats — both invisible while the fold order equals
the packet order (the live merge folds chunks in apply order, and a
from-scratch build folds the merged capture chronologically, so the two
agree only when those orders match):
- vendor_class is LAST-WINS when two DIFFERENT DHCP vendor-class hints
  name one host;
- an equal-confidence tie between two different SOURCES for one name
  keeps the first-seen source.

Evidence sources (the vocabulary shipped in the topology schema):

    dhcp        DHCP option 12 hostname (0.9)     — self-reported
    dhcp_vendor DHCP option 60 vendor class (0.9) — vendor hint, NOT a name
    mdns_a      mDNS A answer (0.85)              — self-announcement
    mdns_aaaa   mDNS AAAA answer (0.85)
    mdns_srv    mDNS SRV target (0.6)
    mdns_ptr    mDNS PTR instance name (0.5)
    mdns_query  mDNS A probe of a .local name (0.4)
    nbns        NBNS registration/answer (0.75)
    dns_answer  DNS A/AAAA answer mapping (0.6)
    dns_ptr     DNS PTR response target (0.6)
    dns_query   DNS qname asked by the host (0.3)

The DHCP vendor class is the one source that is not a hostname — the
fold keeps it separate (vendor_class) and the device classifier uses it
as a vendor fallback (device_classifier.dhcp_vendor_hint). It never
reaches the serialized evidence trail (hostnameEvidence), so the
frontend source union deliberately excludes it.
"""

from dataclasses import dataclass, field

from src.logging import get_logger

log = get_logger("hostnames")

# How many evidence entries one node carries in the topology JSON. The
# trail is ranked (confidence, repeat count, name) and capped at the
# FOLD SITE (a host offering far more candidates than this is junk), so
# the per-IP memory stays bounded and ranked() can slice defensively.
EVIDENCE_LIMIT = 10


@dataclass
class NameEvidence:
    """One candidate name as seen from one evidence source."""

    name: str
    source: str
    confidence: float
    count: int = 1


@dataclass
class IpHostnameEvidence:
    """Per-IP hostname evidence aggregate (the per-IP folder state)."""

    names: dict[str, NameEvidence] = field(default_factory=dict)
    # DHCP option 60 vendor-class string (lowercased lookup key source;
    # the raw string is kept verbatim for the vendor fallback)
    vendor_class: str | None = None

    def fold(self, source: str, name: str, confidence: float) -> None:
        """Fold one hostname observation — max-confidence wins per
        lowercase name; display casing comes from the first sighting."""
        key = name.lower()
        existing = self.names.get(key)
        if existing is None:
            self.names[key] = NameEvidence(
                name=name, source=source, confidence=confidence
            )
        else:
            existing.count += 1
            if confidence > existing.confidence:
                existing.confidence = confidence
                existing.source = source
        self._cap()

    def _cap(self) -> None:
        """Drop every candidate the cap would never serialize (keeps the
        fold's memory bounded and ranked() exact)."""
        if len(self.names) > EVIDENCE_LIMIT:
            ranked = sorted(
                self.names.values(),
                key=lambda e: (-e.confidence, -e.count, e.name.lower()),
            )
            for dropped in ranked[EVIDENCE_LIMIT:]:
                del self.names[dropped.name.lower()]

    def best(self) -> NameEvidence | None:
        """The strongest candidate: highest confidence, then most
        repeats, then name (a total order — deterministic)."""
        return self._ranked(1)[0] if self.names else None

    def ranked(self) -> list[NameEvidence]:
        """Best-first evidence trail, capped at EVIDENCE_LIMIT."""
        return self._ranked(EVIDENCE_LIMIT)

    def _ranked(self, limit: int) -> list[NameEvidence]:
        best = sorted(
            self.names.values(),
            key=lambda e: (-e.confidence, -e.count, e.name.lower()),
        )
        return best[:limit]


def best_candidate(evidence: IpHostnameEvidence | None) -> NameEvidence | None:
    """The strongest candidate of one evidence entry, or None when the
    entry is absent or carries no names — the shared accessor for the
    node serializers (evaluates best() exactly once)."""
    return evidence.best() if evidence is not None else None


def evidence_fingerprint(evidence: IpHostnameEvidence | None) -> tuple:
    """Comparable snapshot of EVERYTHING the evidence map contributes
    to the serialized node payload — used by the live mission merge to
    re-report a node whenever any serialized field derived from the
    evidence changes between folds (not just the best candidate):
    - the ranked (name, source, confidence) trail as
      hostnameEvidence/hostname/hostnameConfidence serialize it, and
    - the DHCP vendor class, which may resolve the node's vendor field
      when the MAC OUI cannot (MAC-driven vendor changes always touch
      the node as a packet endpoint instead).
    A repeated fold of identical evidence leaves the fingerprint
    untouched — a count bump alone never re-reports a node.
    """
    if evidence is None:
        return ()
    return (
        evidence.vendor_class,
        tuple((e.name, e.source, e.confidence) for e in evidence.ranked()),
    )


def fold_hints(
    evidence: dict[str, IpHostnameEvidence],
    hints: list[tuple[str, str, str, float]],
) -> None:
    """Fold one packet's hints into the evidence map (public so the live
    mission merger folds incrementally, exactly like accumulate_packet)."""
    for source, name, target_ip, confidence in hints:
        if not name or not target_ip:
            continue
        entry = evidence.setdefault(target_ip, IpHostnameEvidence())
        if source == "dhcp_vendor":
            entry.vendor_class = name
        else:
            entry.fold(source, name, confidence)


def collect_hostnames(
    packets: list,
) -> dict[str, IpHostnameEvidence]:
    """Fold every packet's name_hints into one evidence map. Folds in
    the packet's own order — see the module docstring for the two
    packet-order caveats (vendor_class last-wins, equal-confidence
    source ties)."""
    evidence: dict[str, IpHostnameEvidence] = {}
    for pkt in packets:
        fold_hints(evidence, pkt.name_hints)
    return evidence


# DHCP option 60 vendor-class substrings → clean vendor names. A
# fallback only: a MAC OUI vendor (device_classifier) always wins.
_DHCP_VENDOR_HINTS: tuple[tuple[str, str], ...] = (
    ("android-dhcp", "Android"),
    ("msft", "Microsoft"),
    ("dd-wrt", "DD-WRT"),
    ("opnsense", "OPNsense"),
    ("pfsense", "pfSense"),
    ("cisco", "Cisco"),
    ("meraki", "Cisco Meraki"),
    ("ubiquiti", "Ubiquiti"),
    ("aruba", "Aruba"),
    ("samsung", "Samsung"),
    ("sonos", "Sonos"),
    ("dell", "Dell"),
    ("huawei", "Huawei"),
    ("tp-link", "TP-Link"),
    ("netgear", "Netgear"),
    ("linksys", "Linksys"),
    ("asus", "ASUSTeK"),
    ("actiontec", "Actiontec"),
    ("motorola", "Motorola"),
    ("grandstream", "Grandstream"),
    ("yealink", "Yealink"),
    ("hikvision", "Hikvision"),
    ("dahua", "Dahua"),
)


def dhcp_vendor_hint(value: str) -> str | None:
    """A clean vendor name for a DHCP option 60 string, or None when
    the string matches no known pattern (never expose a raw opaque
    class identifier as a vendor)."""
    lowered = value.lower()
    for needle, vendor in _DHCP_VENDOR_HINTS:
        if needle in lowered:
            return vendor
    return None
