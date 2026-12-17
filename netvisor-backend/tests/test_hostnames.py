"""Hostname evidence tests (issue #49 M1) + vendor/confidence exposure
(M2 backend) — fixture-free: every packet is built with scapy in memory
(classic pcap via PcapWriter) or hand-crafted wire bytes.

Covers, in order:
- the parser's per-packet hint extraction (DHCP 12/60, mDNS, NBNS wire
  format, DNS answers/PTR/queries — the evidence sources and their
  attachment rules),
- the evidence fold (max-confidence dedupe, counts, ranking, cap),
- the device classifier's vendor resolution (manuf DB, DHCP fallback),
- build_topology node fields (vendor, confidence, hostname trail),
- the live mission merge reproducing the session build exactly.
"""

import io

from scapy.all import (
    BOOTP,
    DHCP,
    DNS,
    DNSQR,
    DNSRR,
    IP,
    UDP,
    Ether,
    Raw,
)
from scapy.utils import PcapWriter

from src.services.device_classifier import (
    IpBehavior,
    _lookup_vendor,
    profile_all,
    profile_behaviors,
)
from src.services.hostnames import (
    EVIDENCE_LIMIT,
    IpHostnameEvidence,
    collect_hostnames,
    dhcp_vendor_hint,
    evidence_fingerprint,
    fold_hints,
)
from src.services.parser import parse_pcap_bytes
from src.services.topology import build_topology, load_topology

_T0 = 1764800000.0  # 2025-12-03T22:13:20+00:00


def _pcap_bytes(packets) -> bytes:
    """Real classic-pcap bytes built in memory (no temp file, no
    gitignored fixture) — linktype 1 = Ethernet."""
    buf = io.BytesIO()
    writer = PcapWriter(buf, linktype=1, sync=True)
    for pkt in packets:
        writer.write(pkt)
    writer.flush()
    return buf.getvalue()


def _parse(packets) -> list:
    return parse_pcap_bytes(_pcap_bytes(packets))


def _hints_of(packets) -> list:
    return [pkt.name_hints for pkt in packets]


def half_ascii(name16: bytes) -> bytes:
    """RFC 1002 §4.1 second-level ('half-ASCII') encoding of one 16-byte
    NetBIOS name — each byte as two chars A+P."""
    encoded = b""
    for byte in name16:
        encoded += bytes([0x41 + (byte >> 4), 0x41 + (byte & 0xF)])
    return encoded


def nbns_packet(src: str, dst: str, flags: int, payload: bytes):
    return (
        Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
        / IP(src=src, dst=dst)
        / UDP(sport=137, dport=137)
        / Raw(payload)
    )


def nbns_registration(name: str) -> bytes:
    """RFC 1002 §4.2.2 NAME REGISTRATION REQUEST — one question (the
    claimant name) + one additional RR (name via POINTER 0xC00C, type NB,
    rdata = the claiming address 192.168.1.15)."""
    name16 = name.encode("ascii")[:15].ljust(15, b" ") + bytes([0x00])
    return (
        b"\x00\x2a"  # NAME_TRN_ID
        + b"\x29\x10"  # R=0, OPCODE=5 (registration), B=1 broadcast
        + b"\x00\x01\x00\x00\x00\x00\x00\x01"  # QDCOUNT=1, ARCOUNT=1
        + bytes([0x20])  # length byte of the half-ASCII label
        + half_ascii(name16)  # 32 chars
        + b"\x00"  # root label (scope empty)
        + b"\x00\x20\x00\x01"  # QUESTION_TYPE=NB, QUESTION_CLASS=IN
        + b"\xc0\x0c"  # RR_NAME = label pointer to the question name
        + b"\x00\x20\x00\x01"  # RR_TYPE=NB, RR_CLASS=IN
        + b"\x00\x00\x00\x00"  # TTL
        + b"\x00\x06\x00\x00"  # RDLENGTH=6, NB_FLAGS=0
        + bytes([192, 168, 1, 15])  # NB_ADDRESS
    )


def nbns_query_response(name: str, address: bytes) -> bytes:
    """RFC 1002 §4.2.13 POSITIVE NAME QUERY RESPONSE — one answer RR
    (name, type NB, RDLENGTH=6) mapping the name to `address`."""
    name16 = name.encode("ascii")[:15].ljust(15, b" ") + bytes([0x20])
    return (
        b"\x00\x2b"
        + b"\x81\x00"  # R=1, OPCODE=0 (query response)
        + b"\x00\x00\x00\x01\x00\x00\x00\x00"  # ANCOUNT=1
        + bytes([0x20])
        + half_ascii(name16)
        + b"\x00"
        + b"\x00\x20\x00\x01"
        + b"\x00\x00\x00\x0a"  # TTL 10s
        + b"\x00\x06\x80\x00"  # RDLENGTH=6, NB_FLAGS group bit 0
        + address
    )


def nbns_name_query(name: str) -> bytes:
    """RFC 1002 §4.2.12 NAME QUERY REQUEST — a lookup for a name that
    belongs to NOBODY in the packet."""
    name16 = name.encode("ascii")[:15].ljust(15, b" ") + bytes([0x00])
    return (
        b"\x00\x2c"
        + b"\x01\x10"  # R=0, OPCODE=0 (query request)
        + b"\x00\x01\x00\x00\x00\x00\x00\x00"
        + bytes([0x20])
        + half_ascii(name16)
        + b"\x00"
        + b"\x00\x20\x00\x01"
    )


class TestParserDhcpHints:
    def test_request_hostname_and_vendor_class_attach_to_sender(self):
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.10", dst="192.168.1.1")
                / UDP(sport=68, dport=67)
                / BOOTP(
                    op=1,
                    ciaddr="192.168.1.10",
                    yiaddr="0.0.0.0",
                    siaddr="0.0.0.0",
                    chaddr=b"\xaa\xbb\xcc\xdd\xee\xff" + b"\x00" * 10,
                    xid=1,
                    flags=0,
                )
                / DHCP(
                    options=[
                        (12, b"laptop-01"),
                        (60, b"android-dhcp-13"),
                        "end",
                    ]
                )
            ]
        )
        assert packets[0].name_hints == [
            ("dhcp", "laptop-01", "192.168.1.10", 0.9),
            ("dhcp_vendor", "android-dhcp-13", "192.168.1.10", 0.9),
        ]

    def test_unconfigured_request_falls_back_to_ciaddr(self):
        """DISCOVER from 0.0.0.0: the hostname names the address the
        client already holds (ciaddr), never the unspecified address."""
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="0.0.0.0", dst="255.255.255.255")
                / UDP(sport=68, dport=67)
                / BOOTP(
                    op=1,
                    ciaddr="192.168.1.42",
                    yiaddr="0.0.0.0",
                    siaddr="0.0.0.0",
                    chaddr=b"\x11\x22\x33\x44\x55\x66" + b"\x00" * 10,
                    xid=2,
                    flags=0,
                )
                / DHCP(options=[(12, b"booting-host"), "end"])
            ]
        )
        assert packets[0].name_hints == [
            ("dhcp", "booting-host", "192.168.1.42", 0.9)
        ]

    def test_ack_hostname_names_the_leased_address(self):
        """A REPLY echoes the client's hostname for the LEASED address
        (yiaddr) — broadcast to 255.255.255.255 still names the lease."""
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.1", dst="255.255.255.255")
                / UDP(sport=67, dport=68)
                / BOOTP(
                    op=2,
                    ciaddr="0.0.0.0",
                    yiaddr="192.168.1.55",
                    siaddr="192.168.1.1",
                    chaddr=b"\xaa\xbb\xcc\xdd\xee\xff" + b"\x00" * 10,
                    xid=3,
                    flags=0x8000,
                )
                / DHCP(options=[(12, b"new-device"), "end"])
            ]
        )
        assert packets[0].name_hints == [
            ("dhcp", "new-device", "192.168.1.55", 0.9)
        ]

    def test_dhcp_without_hostname_options_has_no_hints(self):
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.10", dst="192.168.1.1")
                / UDP(sport=68, dport=67)
                / BOOTP(
                    op=1,
                    ciaddr="192.168.1.10",
                    chaddr=b"\xaa\xbb\xcc\xdd\xee\xff" + b"\x00" * 10,
                    xid=1,
                    flags=0,
                )
                / DHCP(options=[("msg-type", 3), "end"])
            ]
        )
        assert packets[0].name_hints == []


class TestParserMdnsHints:
    def _mdns(self, **dns_fields):
        return _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.20", dst="224.0.0.251")
                / UDP(sport=5353, dport=5353)
                / DNS(**dns_fields)
            ]
        )[0]

    def test_a_answer_names_the_record_address(self):
        pkt = self._mdns(
            qr=1,
            rd=0,
            an=DNSRR(rrname="chromecast.local", type="A",
                     rdata="192.168.1.20", ttl=120),
        )
        assert pkt.name_hints == [
            ("mdns_a", "chromecast.local", "192.168.1.20", 0.85)
        ]

    def test_aaaa_answer_maps_the_record_address(self):
        pkt = self._mdns(
            qr=1,
            rd=0,
            an=DNSRR(rrname="v6host.local", type="AAAA",
                     rdata="fe80::20", ttl=120),
        )
        assert pkt.name_hints == [
            ("mdns_aaaa", "v6host.local", "fe80::20", 0.85)
        ]

    def test_srv_and_ptr_name_the_announcer(self):
        """SRV targets and PTR service instances are announced BY the
        source host — modest-confidence candidates for its own IP."""
        pkt = self._mdns(
            qr=1,
            rd=0,
            an=[
                DNSRR(type=33, rrname="_http._tcp.local",
                      rdata=b"\x00\x00\x00\x00\x00\x50\x0a"
                            b"chromecast\x05local\x00"),
                DNSRR(type=12, rrname="_http._tcp.local",
                      rdata=b"Living Room TV._http._tcp.local"),
            ],
        )
        assert pkt.name_hints == [
            ("mdns_srv", "chromecast.local", "192.168.1.20", 0.6),
            ("mdns_ptr", "Living Room TV._http._tcp.local",
             "192.168.1.20", 0.5),
        ]

    def test_local_a_query_probes_own_identity(self):
        pkt = self._mdns(
            qr=0, rd=0,
            qd=DNSQR(qname="myhost.local", qtype="A"),
        )
        assert pkt.name_hints == [
            ("mdns_query", "myhost.local", "192.168.1.20", 0.4)
        ]

    def test_services_query_is_not_hostname_evidence(self):
        pkt = self._mdns(
            qr=0, rd=0,
            qd=DNSQR(qname="_services._dns-sd._udp.local", qtype="PTR"),
        )
        assert pkt.name_hints == []


class TestParserNbnsHints:
    def test_registration_claim_names_the_sender(self):
        packets = _parse(
            [
                nbns_packet(
                    "192.168.1.15", "192.168.1.255",
                    0, nbns_registration("OFFICE-PC"),
                )
            ]
        )
        # question name + additional RR (via pointer) = two observations
        # of the same claim — the fold dedupes to one candidate, count 2.
        assert packets[0].name_hints == [
            ("nbns", "OFFICE-PC", "192.168.1.15", 0.75),
            ("nbns", "OFFICE-PC", "192.168.1.15", 0.75),
        ]

    def test_query_response_maps_answer_name_to_rdata_address(self):
        packets = _parse(
            [
                nbns_packet(
                    "192.168.1.1", "192.168.1.10",
                    0, nbns_query_response("SERVER01", bytes([192, 168, 1, 1])),
                )
            ]
        )
        assert packets[0].name_hints == [
            ("nbns", "SERVER01", "192.168.1.1", 0.75)
        ]

    def test_plain_name_query_is_not_evidence(self):
        """A lookup for a name the packet does not own names nobody."""
        packets = _parse(
            [
                nbns_packet(
                    "192.168.1.10", "192.168.1.255",
                    0, nbns_name_query("SOMEBODY-ELSE"),
                )
            ]
        )
        assert packets[0].name_hints == []

    def test_garbage_nbns_payload_is_silent(self):
        packets = _parse(
            [
                nbns_packet(
                    "192.168.1.10", "192.168.1.255", 0, b"not-nbns-at-all"
                ),
                nbns_packet("192.168.1.10", "192.168.1.255", 0, b"\x00" * 12),
            ]
        )
        assert packets[0].name_hints == []
        assert packets[1].name_hints == []


class TestParserDnsHints:
    def test_answer_maps_name_to_record_address(self):
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.1", dst="192.168.1.10")
                / UDP(sport=53, dport=51000)
                / DNS(
                    qr=1,
                    qd=DNSQR(qname="nas.home.arpa", qtype="A"),
                    an=DNSRR(rrname="nas.home.arpa", type="A",
                             rdata="192.168.1.30", ttl=300),
                )
            ]
        )
        assert packets[0].name_hints == [
            ("dns_answer", "nas.home.arpa", "192.168.1.30", 0.6)
        ]

    def test_ptr_response_names_the_reversed_address(self):
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.1", dst="192.168.1.10")
                / UDP(sport=53, dport=51001)
                / DNS(
                    qr=1,
                    qd=DNSQR(qname="30.1.168.192.in-addr.arpa", qtype="PTR"),
                    an=DNSRR(
                        rrname="30.1.168.192.in-addr.arpa",
                        type="PTR",
                        rdata=b"printer.local.",
                        ttl=300,
                    ),
                )
            ]
        )
        assert packets[0].name_hints == [
            ("dns_ptr", "printer.local", "192.168.1.30", 0.6)
        ]

    def test_query_qname_is_weak_candidate_for_the_asker(self):
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.10", dst="192.168.1.1")
                / UDP(sport=51002, dport=53)
                / DNS(rd=1, qd=DNSQR(qname="example.com", qtype="A"))
            ]
        )
        assert packets[0].name_hints == [
            ("dns_query", "example.com", "192.168.1.10", 0.3)
        ]

    def test_response_question_echo_never_names_the_responder(self):
        """scapy auto-fills a missing question section from the answer
        when serializing — a response's question is an echo and must not
        become a candidate for the DNS server."""
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.1", dst="192.168.1.10")
                / UDP(sport=53, dport=51000)
                / DNS(
                    qr=1,
                    an=DNSRR(rrname="remote.example.com", type="A",
                             rdata="93.184.216.34", ttl=300),
                )
            ]
        )
        assert packets[0].name_hints == [
            ("dns_answer", "remote.example.com", "93.184.216.34", 0.6)
        ]


class TestEvidenceFold:
    def _entry(self, hints) -> IpHostnameEvidence:
        evidence: dict[str, IpHostnameEvidence] = {}
        fold_hints(evidence, hints)
        assert set(evidence) == {"192.168.1.5"}
        return evidence["192.168.1.5"]

    def test_max_confidence_wins_and_count_accumulates(self):
        entry = self._entry(
            [
                ("dns_query", "MYHOST", "192.168.1.5", 0.3),
                ("nbns", "MYHOST", "192.168.1.5", 0.75),
                ("dhcp", "MYHOST", "192.168.1.5", 0.9),
            ]
        )
        best = entry.best()
        assert best is not None
        assert (best.name, best.source, best.confidence, best.count) == (
            "MYHOST",
            "dhcp",
            0.9,
            3,
        )

    def test_first_sighting_pins_display_casing(self):
        entry = self._entry(
            [
                ("nbns", "myhost", "192.168.1.5", 0.75),
                ("dhcp", "MYHOST", "192.168.1.5", 0.9),
            ]
        )
        assert entry.best() is not None
        assert entry.best().name == "myhost"

    def test_repeat_count_is_order_independent(self):
        forward = self._entry(
            [
                ("nbns", "myhost", "192.168.1.5", 0.75),
                ("nbns", "myhost", "192.168.1.5", 0.75),
                ("dhcp", "myhost", "192.168.1.5", 0.9),
            ]
        )
        backward = self._entry(
            [
                ("dhcp", "myhost", "192.168.1.5", 0.9),
                ("nbns", "myhost", "192.168.1.5", 0.75),
                ("nbns", "myhost", "192.168.1.5", 0.75),
            ]
        )
        assert forward.best() == backward.best()
        assert forward.best().count == 3

    def test_vendor_class_is_not_a_name_candidate(self):
        evidence: dict[str, IpHostnameEvidence] = {}
        fold_hints(
            evidence, [("dhcp_vendor", "android-dhcp-13", "192.168.1.5", 0.9)]
        )
        entry = evidence["192.168.1.5"]
        assert entry.vendor_class == "android-dhcp-13"
        assert entry.best() is None

    def test_fingerprint_ignores_count_bumps(self):
        """A re-delivered identical claim only bumps the count — the
        fingerprint (and the serialized node) must stay identical."""
        hints = [("dhcp", "laptop-01", "192.168.1.5", 0.9)]
        first: dict[str, IpHostnameEvidence] = {}
        second: dict[str, IpHostnameEvidence] = {}
        fold_hints(first, hints)
        fold_hints(second, hints)
        fold_hints(second, hints)
        assert evidence_fingerprint(second["192.168.1.5"]) == (
            evidence_fingerprint(first["192.168.1.5"])
        )
        assert second["192.168.1.5"].best().count == 2

    def test_fingerprint_detects_trail_and_source_changes(self):
        """Any serialized-evidence change moves the fingerprint: a new
        weaker candidate, and a source/confidence upgrade on the best
        entry (which the old best-NAME-only delta condition missed)."""
        first: dict[str, IpHostnameEvidence] = {}
        fold_hints(first, [("dhcp", "laptop-01", "192.168.1.5", 0.9)])
        baseline = evidence_fingerprint(first["192.168.1.5"])

        # a weaker candidate joining the trail
        weaker: dict[str, IpHostnameEvidence] = {}
        fold_hints(weaker, [("dhcp", "laptop-01", "192.168.1.5", 0.9)])
        fold_hints(
            weaker, [("dns_ptr", "printer.local", "192.168.1.5", 0.6)]
        )
        assert evidence_fingerprint(weaker["192.168.1.5"]) != baseline

        # same name, higher confidence via another source
        upgraded: dict[str, IpHostnameEvidence] = {}
        fold_hints(upgraded, [("nbns", "laptop-01", "192.168.1.5", 0.75)])
        upgraded_before = evidence_fingerprint(upgraded["192.168.1.5"])
        fold_hints(upgraded, [("dhcp", "laptop-01", "192.168.1.5", 0.9)])
        assert (
            evidence_fingerprint(upgraded["192.168.1.5"])
            != upgraded_before
        )

        # a vendor_class hint alone moves the fingerprint (it may
        # resolve the node's vendor when the MAC OUI cannot)
        vendor_only: dict[str, IpHostnameEvidence] = {}
        fold_hints(
            vendor_only, [("dhcp_vendor", "android-dhcp-13", "192.168.1.5", 0.9)]
        )
        assert evidence_fingerprint(vendor_only["192.168.1.5"]) != ()
        assert evidence_fingerprint(None) == ()

    def test_fold_caps_candidates_at_evidence_limit(self):
        """The cap applies at the FOLD site (bounded memory), not only at
        serialization: folding far more candidates than the limit keeps
        the names dict at the limit, and the survivors are exactly the
        ones ranked() would serialize."""
        hints = [
            (source, f"host-{i}.example.com", "192.168.1.5", 0.3)
            for i, source in enumerate(
                ["dns_query"] * (EVIDENCE_LIMIT * 3)
            )
        ]
        hints.append(("dhcp", "the-real-host", "192.168.1.5", 0.9))
        evidence: dict[str, IpHostnameEvidence] = {}
        fold_hints(evidence, hints)
        entry = evidence["192.168.1.5"]
        assert len(entry.names) == EVIDENCE_LIMIT
        assert len(entry.ranked()) == EVIDENCE_LIMIT
        assert entry.best().name == "the-real-host"
        # strictly descending confidence
        confidences = [e.confidence for e in entry.ranked()]
        assert confidences == sorted(confidences, reverse=True)

    def test_ranking_and_cap(self):
        hints = [
            ("dns_query", f"host-{i}.example.com", "192.168.1.5", 0.3)
            for i in range(20)
        ]
        hints.append(("dhcp", "the-real-host", "192.168.1.5", 0.9))
        evidence: dict[str, IpHostnameEvidence] = {}
        fold_hints(evidence, hints)
        entry = evidence["192.168.1.5"]
        ranked = entry.ranked()
        assert len(ranked) == EVIDENCE_LIMIT
        assert ranked[0].name == "the-real-host"
        assert entry.best().name == "the-real-host"
        # strictly descending confidence
        confidences = [e.confidence for e in ranked]
        assert confidences == sorted(confidences, reverse=True)

    def test_collect_hostnames_is_order_independent(self):
        hints_a = [
            ("nbns", "MYHOST", "192.168.1.5", 0.75),
            ("dhcp", "MYHOST", "192.168.1.5", 0.9),
        ]
        hints_b = [
            ("dhcp", "MYHOST", "192.168.1.5", 0.9),
            ("nbns", "MYHOST", "192.168.1.5", 0.75),
        ]

        class _Pkt:
            def __init__(self, hints):
                self.name_hints = hints

        forward = collect_hostnames([_Pkt(hints_a)])
        backward = collect_hostnames([_Pkt(hints_b)])
        assert forward["192.168.1.5"].best() == backward["192.168.1.5"].best()

    def test_vendor_class_hints(self):
        assert dhcp_vendor_hint("android-dhcp-13") == "Android"
        assert dhcp_vendor_hint("MSFT 5.0") == "Microsoft"
        assert dhcp_vendor_hint("dd-wrt") == "DD-WRT"
        assert dhcp_vendor_hint("MEGA-1.0") is None
        assert dhcp_vendor_hint("") is None


def _behavior(**kwargs) -> IpBehavior:
    b = IpBehavior()
    for name, value in kwargs.items():
        setattr(b, name, value)
    return b


class TestVendorResolution:
    def test_manuf_db_vendor_exposed(self):
        """A real MAC's vendor surfaces even when the OUI maps no device
        type keyword (Xerox has no keyword — the type stays unknown)."""
        b = _behavior(macs={"00:00:01:02:03:04"})
        profile = profile_behaviors({"10.0.0.70": b})["10.0.0.70"]
        assert (profile.device_type, profile.confidence) == ("unknown", 0.3)
        assert profile.vendor == "Xerox Corporation"

    def test_mac_vendor_wins_over_dhcp_vendor_class(self):
        b = _behavior(macs={"20:df:b9:11:22:33"})  # Google
        ev = IpHostnameEvidence(vendor_class="android-dhcp-13")
        profile = profile_behaviors({"10.0.0.71": b}, {"10.0.0.71": ev})[
            "10.0.0.71"
        ]
        assert profile.vendor == "Google, Inc."

    def test_dhcp_vendor_class_fills_the_gap(self):
        """No manuf entry (de:ad:be:ef is not a real vendor) → the DHCP
        option 60 string resolves the vendor."""
        b = _behavior(macs={"de:ad:be:ef:11:22"})
        ev = IpHostnameEvidence(vendor_class="android-dhcp-13")
        profile = profile_behaviors({"10.0.0.72": b}, {"10.0.0.72": ev})[
            "10.0.0.72"
        ]
        assert profile.vendor == "Android"
        assert dhcp_vendor_hint("android-dhcp-13") == "Android"

    def test_no_mac_no_vendor(self):
        profile = profile_behaviors({"10.0.0.73": _behavior()})["10.0.0.73"]
        assert profile.vendor is None

    def test_lookup_vendor_is_real_mac_gated(self):
        assert _lookup_vendor("ff:ff:ff:00:00:01") is None
        assert _lookup_vendor("01:00:5e:00:00:01") is None
        assert _lookup_vendor("20:df:b9:11:22:33") == "Google, Inc."

    def test_profile_matches_the_tuple_api(self):
        """The tuple public API (classify_all/classify_behaviors) keeps
        reporting (type, confidence) — identical to the profile view."""
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="10.0.0.80", dst="10.0.0.1", ttl=128)
                / UDP(sport=51000, dport=51001),
            ]
        )
        from src.services.device_classifier import classify_all

        hostnames = collect_hostnames(packets)
        profiles = profile_all(packets, hostnames)
        tuples = classify_all(packets)
        assert set(profiles) == set(tuples)
        for ip, profile in profiles.items():
            assert tuples[ip] == (profile.device_type, profile.confidence)


class TestTopologyNodeFields:
    def test_node_fields_populated_and_json_roundtrip(self):
        packets = _parse(
            [
                # DHCP request carrying hostname + vendor class
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.10", dst="192.168.1.1", ttl=128)
                / UDP(sport=68, dport=67)
                / BOOTP(
                    op=1,
                    ciaddr="192.168.1.10",
                    chaddr=b"\xaa\xbb\xcc\xdd\xee\xff" + b"\x00" * 10,
                    xid=1,
                    flags=0,
                )
                / DHCP(options=[(12, b"laptop-01"), "end"]),
                # ordinary traffic so the host is a real node
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.10", dst="192.168.1.2", ttl=128)
                / UDP(sport=51000, dport=51001),
            ]
        )
        topo = build_topology(packets, "topo-49-a", filename="synthetic.pcap")
        node = {n.data.id: n.data for n in topo.elements.nodes}["192.168.1.10"]
        assert node.vendor is None  # no manuf entry for the empty MAC set
        assert node.confidence is not None
        assert node.hostname == "laptop-01"
        assert node.hostnameConfidence == 0.9
        assert len(node.hostnameEvidence) == 1
        evidence = node.hostnameEvidence[0]
        assert (evidence.name, evidence.source, evidence.confidence) == (
            "laptop-01",
            "dhcp",
            0.9,
        )
        # The JSON cache round-trips the new fields
        cached = load_topology("topo-49-a")
        cached_node = {
            n.data.id: n.data for n in cached.elements.nodes
        }["192.168.1.10"]
        assert cached_node.hostname == "laptop-01"
        assert cached_node.hostnameConfidence == 0.9

    def test_pre_49_cache_without_fields_still_loads(self):
        """Old cached topologies lack the new fields — loading keeps
        working and the schema defaults serialize as null."""
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.10", dst="192.168.1.2")
                / UDP(sport=51000, dport=51001)
            ]
        )
        build_topology(packets, "topo-49-legacy")
        # Rewind the cache file to the pre-#49 shape
        import json

        import src.config as config

        cache_path = config.settings.topology_dir / "topo-49-legacy.json"
        with open(cache_path, encoding="utf-8") as f:
            data = json.load(f)
        for node in data["elements"]["nodes"]:
            for field in (
                "vendor",
                "confidence",
                "hostname",
                "hostnameConfidence",
                "hostnameEvidence",
            ):
                node["data"].pop(field, None)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        legacy = load_topology("topo-49-legacy")
        node = legacy.elements.nodes[0].data
        assert node.vendor is None
        assert node.hostname is None
        assert node.hostnameEvidence is None

    def test_host_without_hostname_claim_carries_nulls(self):
        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.10", dst="192.168.1.2")
                / UDP(sport=51000, dport=51001)
            ]
        )
        topo = build_topology(packets, "topo-49-b")
        node = topo.elements.nodes[0].data
        assert node.hostname is None
        assert node.hostnameConfidence is None
        assert node.hostnameEvidence is None
        assert node.vendor is None
        assert node.confidence is not None  # ladder still runs


class TestMissionMergeParity:
    def test_live_merge_matches_session_build_with_evidence(self):
        """The live mission fold must serialize node extras exactly like
        a session build over the same packets (engine note: topology is
        always built by the scapy parse engine)."""
        from src.services.mission_live import (
            MissionGraphState,
            apply_packets,
            topology_elements,
        )

        packets = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.10", dst="192.168.1.1", ttl=128)
                / UDP(sport=68, dport=67)
                / BOOTP(
                    op=1,
                    ciaddr="192.168.1.10",
                    chaddr=b"\xaa\xbb\xcc\xdd\xee\xff" + b"\x00" * 10,
                    xid=1,
                    flags=0,
                )
                / DHCP(
                    options=[
                        (12, b"laptop-01"),
                        (60, b"android-dhcp-13"),
                        "end",
                    ]
                ),
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.20", dst="224.0.0.251")
                / UDP(sport=5353, dport=5353)
                / DNS(
                    qr=1,
                    rd=0,
                    an=DNSRR(rrname="chromecast.local", type="A",
                             rdata="192.168.1.20", ttl=120),
                ),
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src="192.168.1.10", dst="192.168.1.2", ttl=128)
                / UDP(sport=51000, dport=51001),
            ]
        )
        state = MissionGraphState(mission_id="parity-49")
        apply_packets(state, packets)

        session_topo = build_topology(packets, "parity-49-session")
        live_nodes = topology_elements(state)["nodes"]
        session_nodes = session_topo.elements.model_dump()["nodes"]
        assert live_nodes == session_nodes
        by_ip = {n["data"]["id"]: n["data"] for n in live_nodes}
        assert by_ip["192.168.1.10"]["hostname"] == "laptop-01"
        assert by_ip["192.168.1.10"]["vendor"] == "Android"
        assert by_ip["192.168.1.20"]["hostname"] == "chromecast.local"
        assert by_ip["192.168.1.20"]["hostnameConfidence"] == 0.85

    def test_delta_reports_nodes_whose_best_name_changed(self):
        """A packet whose hints upgrade a real node's best candidate must
        re-report that node in the SSE delta (touched set)."""
        from src.services.mission_live import (
            MissionGraphState,
            apply_packets,
        )

        state = MissionGraphState(mission_id="delta-49")
        _, _ = apply_packets(state, [])
        packets = _hints_packets()
        touch_1, _ = apply_packets(state, [packets[0]])
        touch_2, _ = apply_packets(state, [packets[1]])
        # The packets also touch their own endpoints (packet data); the
        # weak qname candidate then the self-reported hostname both land
        # on 192.168.1.10, so its node re-reports in both deltas.
        assert touch_1 == {"192.168.1.10", "192.168.1.1"}
        assert touch_2 == {"192.168.1.10", "192.168.1.1"}
        # ...and the best candidate upgraded from the weak qname to the
        # DHCP hostname:
        best = state.hostnames["192.168.1.10"].best()
        assert best is not None
        assert (best.name, best.source, best.confidence) == (
            "laptop-01",
            "dhcp",
            0.9,
        )

    def test_delta_reresends_node_on_trail_only_change(self):
        """A node whose serialized evidence trail changes but whose BEST
        candidate is untouched must still re-report in the SSE delta —
        the live graph's hostnameEvidence may never diverge from a
        from-scratch build. The hint target is NOT an endpoint of the
        hint packets here, so the touched set isolates the evidence
        change: a re-delivered identical claim (count bump only) must
        NOT re-report the node."""
        from src.services.mission_live import (
            MissionGraphState,
            apply_packets,
        )

        host = "192.168.1.55"
        server = "192.168.1.1"
        state = MissionGraphState(mission_id="delta-49-trail")
        # 0) the node exists (it sent its own traffic) with no evidence
        plain = _parse(
            [
                Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
                / IP(src=host, dst="192.168.1.2")
                / UDP(sport=51000, dport=51001)
            ]
        )
        touch_0, _ = apply_packets(state, plain)
        assert touch_0 == {host, "192.168.1.2"}
        # 1) a DHCP ACK broadcast names the leased address — the hint
        # target is no endpoint of the packet, yet the node re-reports
        # because its evidence went from nothing to the DHCP hostname.
        ack = _parse(
            [
                Ether(src="aa:bb:cc:00:00:02", dst="ff:ff:ff:ff:ff:ff")
                / IP(src=server, dst="255.255.255.255")
                / UDP(sport=67, dport=68)
                / BOOTP(
                    op=2,
                    ciaddr="0.0.0.0",
                    yiaddr=host,
                    siaddr=server,
                    chaddr=b"\xaa\xbb\xcc\xdd\xee\xff" + b"\x00" * 10,
                    xid=3,
                    flags=0x8000,
                )
                / DHCP(options=[(12, b"laptop-01"), "end"]),
            ]
        )
        touch_ack, _ = apply_packets(state, ack)
        assert host in touch_ack
        assert touch_ack == {host, server, "255.255.255.255"}
        # 2) a DNS PTR response adds a WEAKER candidate for the same
        # host — the best candidate (laptop-01, dhcp) is untouched, only
        # the trail grew: the node re-reports again.
        ptr = _parse(
            [
                Ether(src="aa:bb:cc:00:00:03", dst="ff:ff:ff:ff:ff:ff")
                / IP(src=server, dst="192.168.1.10")
                / UDP(sport=53, dport=51001)
                / DNS(
                    qr=1,
                    qd=DNSQR(qname="55.1.168.192.in-addr.arpa", qtype="PTR"),
                    an=DNSRR(
                        rrname="55.1.168.192.in-addr.arpa",
                        type="PTR",
                        rdata=b"printer.local.",
                        ttl=300,
                    ),
                ),
            ]
        )
        touch_ptr, _ = apply_packets(state, ptr)
        assert host in touch_ptr
        best = state.hostnames[host].best()
        assert best is not None
        assert (best.name, best.source) == ("laptop-01", "dhcp")
        trail = [(e.name, e.source) for e in state.hostnames[host].ranked()]
        assert trail == [("laptop-01", "dhcp"), ("printer.local", "dns_ptr")]
        # 3) the same ACK re-delivered: identical claim, count bump only
        # — the serialized evidence is unchanged, so the node must NOT
        # re-report (only the packet's own endpoints are touched).
        touch_repeat, _ = apply_packets(state, ack)
        assert touch_repeat == {server, "255.255.255.255"}

    def test_hint_target_without_a_node_is_not_in_the_delta(self):
        """A DHCP ACK broadcast to 255.255.255.255 names the LEASED
        address — evidence is folded, but the lease IP is no endpoint of
        the packet, has no node, and never enters the touched set."""
        from src.services.mission_live import (
            MissionGraphState,
            apply_packets,
        )

        state = MissionGraphState(mission_id="delta-49-ack")
        ack = _parse(
            [
                Ether(
                    src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff"
                )
                / IP(src="192.168.1.1", dst="255.255.255.255")
                / UDP(sport=67, dport=68)
                / BOOTP(
                    op=2,
                    ciaddr="0.0.0.0",
                    yiaddr="192.168.1.55",
                    siaddr="192.168.1.1",
                    chaddr=b"\xaa\xbb\xcc\xdd\xee\xff" + b"\x00" * 10,
                    xid=3,
                    flags=0x8000,
                )
                / DHCP(options=[(12, b"new-device"), "end"]),
            ]
        )
        touched, _ = apply_packets(state, ack)
        assert "192.168.1.55" not in touched
        entry = state.hostnames["192.168.1.55"]
        best = entry.best()
        assert best is not None
        assert best.name == "new-device"


def _hints_packets():
    """Two packets for the same host: a weak DNS query first, then the
    self-announcing DHCP hostname."""
    return _parse(
        [
            Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
            / IP(src="192.168.1.10", dst="192.168.1.1")
            / UDP(sport=51002, dport=53)
            / DNS(rd=1, qd=DNSQR(qname="example.com", qtype="A")),
            Ether(src="aa:bb:cc:00:00:01", dst="ff:ff:ff:ff:ff:ff")
            / IP(src="192.168.1.10", dst="192.168.1.1")
            / UDP(sport=68, dport=67)
            / BOOTP(
                op=1,
                ciaddr="192.168.1.10",
                chaddr=b"\xaa\xbb\xcc\xdd\xee\xff" + b"\x00" * 10,
                xid=1,
                flags=0,
            )
            / DHCP(options=[(12, b"laptop-01"), "end"]),
        ]
    )
