"""PCAP parser using scapy — extracts packet headers from capture files."""

import io
import ipaddress
import socket
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from scapy.all import PcapReader
from scapy.layers.dns import dnsqtypes
from scapy.packet import Packet as ScapyPacket

# Register the HTTP/TLS port bindings (scapy.all does NOT load these
# layers by default) so PcapReader dissects port-80/8080/443 payloads —
# needed for the enriched Info column (HTTP request line, TLS SNI).
# Guarded: a scapy build without these layers must not break parsing.
try:
    import scapy.layers.http  # noqa: F401
except Exception:  # pragma: no cover
    pass
try:
    import scapy.layers.tls.record  # noqa: F401
except Exception:  # pragma: no cover
    pass

# Port-based protocol labels (issue #82): the ONLY definition of which
# ports map to which application protocol label. The scapy parser assigns
# labels from this table and the tshark filter builder derives its
# protocol= clauses from the SAME table, so protocol filtering returns
# identical row sets on both engines: https = TCP port 443 (every frame,
# handshake included), http = TCP 80/8080, ssh = TCP 22, dns = UDP 53.
# Order matters: the first matching entry wins (HTTP before HTTPS before
# SSH), and the tshark clauses exclude earlier entries' ports accordingly.
TCP_PORT_LABELS: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("HTTP", (80, 8080)),
    ("HTTPS", (443,)),
    ("SSH", (22,)),
)
UDP_PORT_LABELS: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("DNS", (53,)),
)


# ICMP type int → human-readable text (Wireshark-style wording)
_ICMP_TYPE_NAMES = {
    0: "Echo (ping) reply",
    3: "Destination unreachable",
    5: "Redirect",
    8: "Echo (ping) request",
    9: "Router advertisement",
    10: "Router solicitation",
    11: "Time-to-live exceeded",
    12: "Parameter problem",
    13: "Timestamp request",
    14: "Timestamp reply",
    17: "Address mask request",
    18: "Address mask reply",
}


@dataclass
class RawPacket:
    """Parsed header data for a single packet."""

    index: int
    timestamp: float
    src_ip: str
    dst_ip: str
    src_mac: str = ""
    dst_mac: str = ""
    src_port: int | None = None
    dst_port: int | None = None
    protocol: str = "OTHER"
    length: int = 0
    info: str = ""
    ttl: int = 0
    tcp_flags: str = ""
    headers: dict = field(default_factory=dict)
    # Full frame bytes as captured (exactly what the hex dump / payload
    # endpoint shows) — the search domain for payload-text and hex-byte
    # search, kept identical to tshark's `frame` field for engine parity.
    payload: bytes = b""
    # Hostname evidence hints, one tuple per observation:
    # (source, name, target_ip, confidence) — see services/hostnames.py
    # (the evidence folder) for the tuple contract and the full source
    # vocabulary. Empty unless the packet carries DHCP/mDNS/NBNS/DNS
    # hostname evidence; folding is order-independent.
    name_hints: list[tuple[str, str, str, float]] = field(default_factory=list)


def _safe_str(value: object) -> str:
    """Convert to string safely."""
    return str(value) if value is not None else ""


def _extract_mac_layer(pkt: ScapyPacket) -> tuple[str, str]:
    """Extract src/dst MAC from Ethernet layer. Returns ('', '') if not available."""
    src_mac = ""
    dst_mac = ""
    if pkt.haslayer("Ether"):
        ether = pkt["Ether"]
        src_mac = _safe_str(ether.src).lower()
        dst_mac = _safe_str(ether.dst).lower()
    return src_mac, dst_mac


def _extract_ip_layer(pkt: ScapyPacket) -> tuple[str, str] | None:
    """Extract src/dst IP from IP or IPv6 layer."""
    if pkt.haslayer("IP"):
        ip = pkt["IP"]
        return _safe_str(ip.src), _safe_str(ip.dst)
    if pkt.haslayer("IPv6"):
        ip6 = pkt["IPv6"]
        return _safe_str(ip6.src), _safe_str(ip6.dst)
    return None


def _port_label(
    table: tuple[tuple[str, tuple[int, ...]], ...],
    src_port: int | None,
    dst_port: int | None,
    default: str,
) -> str:
    """First-match-wins port-table label (shared with the tshark filter)."""
    for label, ports in table:
        if src_port in ports or dst_port in ports:
            return label
    return default


def _extract_transport(pkt: ScapyPacket) -> tuple[int | None, int | None, str, dict]:
    """Extract transport layer info (ports, protocol, headers)."""
    src_port = None
    dst_port = None
    protocol = "OTHER"
    extra_headers: dict = {}

    if pkt.haslayer("TCP"):
        tcp = pkt["TCP"]
        src_port = int(tcp.sport)
        dst_port = int(tcp.dport)
        protocol = _port_label(TCP_PORT_LABELS, src_port, dst_port, "TCP")
        extra_headers = {
            "flags": _safe_str(tcp.flags),
            "window": int(tcp.window),
            "seq": int(tcp.seq),
            "ack": int(tcp.ack),
            # Detail-panel extras: header size in bytes, payload bytes on the wire
            "hdr_len": int(tcp.dataofs) * 4 if tcp.dataofs else 20,
            "payload_len": len(bytes(tcp.payload)),
        }

    elif pkt.haslayer("UDP"):
        udp = pkt["UDP"]
        src_port = int(udp.sport)
        dst_port = int(udp.dport)
        protocol = _port_label(UDP_PORT_LABELS, src_port, dst_port, "UDP")

    elif pkt.haslayer("ICMP"):
        icmp = pkt["ICMP"]
        protocol = "ICMP"
        extra_headers = {
            "type": int(icmp.type),
            "code": int(icmp.code),
        }

    return src_port, dst_port, protocol, extra_headers


def _extract_ip_headers(pkt: ScapyPacket) -> dict:
    """Extract IP-layer header fields."""
    if pkt.haslayer("IP"):
        ip = pkt["IP"]
        return {
            "version": int(ip.version),
            "ttl": int(ip.ttl),
            "tos": int(ip.tos),
            "id": int(ip.id),
            # "ip_flags" (not "flags") — the merged headers dict also carries
            # TCP flags from the transport layer; keep the two namespaced
            "ip_flags": _safe_str(ip.flags),
            "len": int(ip.len),
        }
    if pkt.haslayer("IPv6"):
        ip6 = pkt["IPv6"]
        return {
            "version": 6,
            "nh": int(ip6.nh),
            "hlim": int(ip6.hlim),
        }
    return {}


# TCP flag letter → human-readable name (scapy letter order preserved)
_TCP_FLAG_NAMES = {
    "F": "FIN",
    "S": "SYN",
    "P": "PUSH",
    "A": "ACK",
    "U": "URGENT",
    "R": "RESET",
    "E": "ECE",
    "C": "CWR",
}


def format_tcp_flags(flags: str) -> str:
    """'PA' → 'PUSH, ACK' — full flag names, not single letters.

    Used by the packet table Info column and the packet detail panel.
    """
    return ", ".join(
        _TCP_FLAG_NAMES.get(f, f) for f in (flags or "").upper() if f
    )


def _decode(value: object) -> str:
    """scapy DNS/HTTP fields are bytes — decode safely for display."""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return _safe_str(value)


def _dns_info(pkt: ScapyPacket) -> str:
    """'DNS query A google.com' / 'DNS response A google.com' — query name
    + type so hostname searches actually match (Wireshark shows the same
    tokens in its Info column)."""
    try:
        if not pkt.haslayer("DNS"):
            return ""
        dns = pkt["DNS"]
        qd = dns.qd
        if qd is None:
            return ""
        if isinstance(qd, list):  # multiple questions — use the first
            qd = qd[0] if qd else None
        if qd is None:
            return ""
        qname = _decode(qd.qname).rstrip(".")
        if not qname:
            return ""
        qtype = dnsqtypes.get(int(qd.qtype), str(int(qd.qtype)))
        side = "response" if int(dns.qr) == 1 else "query"
        return f"DNS {side} {qtype} {qname}"
    except Exception:  # malformed DNS — never break parsing
        return ""


def _tls_sni(pkt: ScapyPacket) -> str:
    """SNI hostname from a TLS ClientHello ('' when absent/encrypted).

    scapy keeps the record's handshake messages in TLS.msg; the SNI lives
    in a TLS_Ext_ServerName extension of the ClientHello.
    """
    try:
        if not pkt.haslayer("TLS"):
            return ""
        msg = getattr(pkt["TLS"], "msg", None)
        if not isinstance(msg, list):
            return ""
        for m in msg:
            for ext in (getattr(m, "ext", None) or []):
                for entry in (getattr(ext, "servernames", None) or []):
                    name = getattr(entry, "servername", None)
                    if name:
                        return _decode(name).rstrip(".")
    except Exception:  # encrypted/garbled records — never break parsing
        return ""
    return ""


def _http_info(pkt: ScapyPacket) -> str:
    """'GET /path HTTP/1.1 Host: example.com' for requests,
    'HTTP/1.1 200 OK' for responses ('' when neither layer is present)."""
    try:
        if pkt.haslayer("HTTPRequest"):
            req = pkt["HTTPRequest"]
            method = _decode(req.Method).strip()
            path = _decode(req.Path).strip()
            version = _decode(req.Http_Version).strip()
            host = _decode(req.Host).strip() if hasattr(req, "Host") else ""
            parts = [p for p in (method, path, version) if p]
            if not parts:
                return ""
            line = " ".join(parts)
            if host:
                line += f" Host: {host}"
            return line
        if pkt.haslayer("HTTPResponse"):
            resp = pkt["HTTPResponse"]
            version = _decode(resp.Http_Version).strip()
            code = _decode(resp.Status_Code).strip()
            reason = _decode(resp.Reason_Phrase).strip()
            parts = [p for p in (version, code, reason) if p]
            return " ".join(parts)
    except Exception:  # malformed HTTP — never break parsing
        return ""
    return ""


def _icmp_info(pkt: ScapyPacket) -> str:
    """'ICMP Echo (ping) request' — type text instead of a bare number."""
    try:
        if not pkt.haslayer("ICMP"):
            return ""
        icmp = pkt["ICMP"]
        text = _ICMP_TYPE_NAMES.get(int(icmp.type))
        if not text:
            return ""
        return f"ICMP {text}"
    except Exception:
        return ""


# ── Hostname evidence (issue #49 M1) ──────────────────────────────────
# Each extractor returns a list of (source, name, target_ip, confidence)
# tuples — the services/hostnames.py folder interprets them (dedupes by
# name, ranks by confidence). target_ip is the IP the name belongs to,
# which is NOT always the packet's source (mDNS A records name the
# record's address, DHCP ACKs name the leased address).

# Every extractor is internally guarded: a malformed or truncated
# payload must never break parsing (same rule as _dns_info above).

# DHCP option code → scapy option names + evidence source for the fold
_DHCP_HOSTNAME_OPT = (12, "hostname")
_DHCP_VENDOR_CLASS_OPT = (60, "vendor_class_id")


def _is_evidence_ip(ip: str) -> bool:
    """Whether an IP can carry a hostname-candidate (excludes the
    special-purpose address families: loopback, unspecified, broadcast,
    multicast, reserved — both v4 and v6)."""
    if not ip:
        return False
    try:
        parsed = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(parsed, ipaddress.IPv4Address) and str(parsed) == "255.255.255.255":
        return False
    return not (
        parsed.is_loopback
        or parsed.is_multicast
        or parsed.is_unspecified
        or parsed.is_reserved
    )


def _dhcp_option(options: object, keys: tuple[int, str]) -> bytes:
    """The value of one DHCP option from a scapy options list (b'' if
    absent or not value-bearing). The list items are (code, value)
    tuples or bare strings ('end' etc.); scapy names well-known options
    after dissection ('hostname') and keeps numeric codes for unknown
    ones — both spellings are accepted."""
    for opt in options or []:
        if isinstance(opt, tuple) and opt and opt[0] in keys:
            value = opt[1]
            return value if isinstance(value, bytes) else b""
    return b""


def _dhcp_hints(pkt: ScapyPacket) -> list[tuple[str, str, str, float]]:
    """DHCP option 12 (hostname) + option 60 (vendor class) evidence.

    Attachment follows the exchange direction: a REQUEST (BOOTP op=1)
    names its sender (source address, falling back to ciaddr when the
    client has no address yet), a REPLY (op=2) names the LEASED
    address (BOOTP yiaddr) — the ACK echoes the client's hostname for
    the address being granted.
    """
    try:
        if not pkt.haslayer("UDP"):
            return []
        udp = pkt["UDP"]
        ports = (int(udp.sport), int(udp.dport))
        if 67 not in ports and 68 not in ports:
            return []
        if not pkt.haslayer("BOOTP"):
            return []
        bootp = pkt["BOOTP"]
        if pkt.haslayer("DHCP"):
            options = pkt["DHCP"].options
        else:
            options = ()  # BOOTP without the DHCP magic cookie: no parsed options
        hostname = _dhcp_option(options, _DHCP_HOSTNAME_OPT).decode(
            "latin-1", "replace"
        ).rstrip(" \x00\r\n")
        vendor_class = _dhcp_option(options, _DHCP_VENDOR_CLASS_OPT).decode(
            "latin-1", "replace"
        ).rstrip(" \x00\r\n")
        if not hostname and not vendor_class:
            return []
        ips = _extract_ip_layer(pkt)
        src_ip = ips[0] if ips else ""
        if int(bootp.op) == 1:  # BOOTREQUEST — the client introduces itself
            target = src_ip
            if not _is_evidence_ip(target):
                target = _safe_str(bootp.ciaddr)
        else:  # BOOTREPLY — the server names the granted lease
            target = _safe_str(bootp.yiaddr)
        if not _is_evidence_ip(target):
            return []
        hints: list[tuple[str, str, str, float]] = []
        if hostname:
            hints.append(("dhcp", hostname, target, 0.9))
        if vendor_class:
            hints.append(("dhcp_vendor", vendor_class, target, 0.9))
        return hints
    except Exception:
        return []


def _decode_name(value: object) -> str:
    """scapy DNS name fields arrive as bytes ('.'-terminated) — decode
    and strip the trailing root dot."""
    return _decode(value).rstrip(".")


def _rr_address(rr: object) -> str:
    """The A/AAAA address of a resource record ('' when unrecognized)."""
    rdata = getattr(rr, "rdata", None)
    if isinstance(rdata, str) and rdata:
        return rdata
    if isinstance(rdata, bytes):
        if len(rdata) == 4:
            return socket.inet_ntop(socket.AF_INET, rdata)
        if len(rdata) == 16:
            return socket.inet_ntop(socket.AF_INET6, rdata)
    return ""


def _in_addr_ip(name: str) -> str:
    """The IPv4 address encoded in an in-addr.arpa name ('' otherwise).
    IPv6 ip6.arpa reverse names are deliberately not decoded (rare on
    the LANs this feeds)."""
    labels = name.lower().rstrip(".").split(".")
    if len(labels) >= 6 and labels[-2:] == ["in-addr", "arpa"]:
        rev = labels[-6:-2]
        if all(p.isdigit() and 0 <= int(p) <= 255 for p in rev):
            return ".".join(reversed(rev))
    return ""


def _srv_target(rr: object) -> str:
    """The SRV target name ('' when unparseable)."""
    target = getattr(rr, "target", None)  # scapy's DNSRRSRV
    if target is not None:
        return _decode_name(target)
    rdata = getattr(rr, "rdata", None)
    if isinstance(rdata, bytes) and len(rdata) > 6:
        # Raw fallback: priority(2)+weight(2)+port(2) then the DNS name
        # (mDNS never compresses rdata names — RFC 6762 §18.14)
        labels = []
        pos = 6
        while pos < len(rdata):
            n = rdata[pos]
            if n == 0 or n & 0xC0:
                break
            labels.append(rdata[pos + 1 : pos + 1 + n].decode("latin-1", "replace"))
            pos += 1 + n
        return ".".join(labels)
    return ""


def _dns_hints(pkt: ScapyPacket) -> list[tuple[str, str, str, float]]:
    """DNS + mDNS hostname evidence (issue #49 M1).

    - mDNS (UDP 5353) ANSWERS: A/AAAA records map a name to the record
      address (self-announcement, strongest mDNS evidence); SRV/PTR
      records name the announcer (src) with modest confidence.
    - mDNS QUERIES: a host probing an A record of a .local name is
      probing its own identity (conflict check) — weak candidate.
    - Unicast DNS (UDP 53) ANSWERS: A/AAAA records are network name
      mappings; PTR responses' target names the reversed address.
    - Unicast DNS QUERIES: the qname is a weak candidate for the
      asking host (per issue #49 — qnames as evidence).
    """
    try:
        if not pkt.haslayer("UDP") or not pkt.haslayer("DNS"):
            return []
        udp = pkt["UDP"]
        sport, dport = int(udp.sport), int(udp.dport)
        mdns = 5353 in (sport, dport)
        if not mdns and 53 not in (sport, dport):
            return []
        dns = pkt["DNS"]
        src_ip = ""
        ips = _extract_ip_layer(pkt)
        if ips:
            src_ip = ips[0]
        is_query = int(dns.qr) == 0
        hints: list[tuple[str, str, str, float]] = []

        # Question sections: only a genuine QUERY can hint at its sender
        # (a response's question is an echo of the client's lookup — it
        # never describes the responder). scapy auto-fills qd from the
        # answer section on serialization, so guard explicitly.
        if is_query:
            qd = dns.qd
            for question in (qd if isinstance(qd, list) else [qd]):
                if question is None:
                    continue
                qname = _decode_name(question.qname)
                qtype = int(question.qtype)
                if qtype in (1, 28) and _is_evidence_ip(src_ip):
                    if mdns:
                        if qname.lower().endswith(".local"):
                            hints.append(("mdns_query", qname, src_ip, 0.4))
                    else:
                        # Unicast qnames are weak per-host evidence
                        # (issue #49 — a host querying a name becomes a
                        # candidate)
                        hints.append(("dns_query", qname, src_ip, 0.3))

        an = dns.an
        for rr in (an if isinstance(an, list) else [an]):
            if rr is None:
                continue
            rrname = _decode_name(rr.rrname)
            rtype = int(rr.type)
            if rtype in (1, 28):  # A / AAAA
                address = _rr_address(rr)
                if address and _is_evidence_ip(address):
                    if mdns:
                        source = "mdns_a" if rtype == 1 else "mdns_aaaa"
                        hints.append((source, rrname, address, 0.85))
                    else:
                        hints.append(("dns_answer", rrname, address, 0.6))
            elif rtype == 33:  # SRV — target is a real hostname
                target = _srv_target(rr)
                if target and mdns and _is_evidence_ip(src_ip):
                    hints.append(("mdns_srv", target, src_ip, 0.6))
            elif rtype == 12:  # PTR
                target = _decode_name(rr.rdata)
                if not target:
                    continue
                if mdns:
                    if _is_evidence_ip(src_ip):
                        hints.append(("mdns_ptr", target, src_ip, 0.5))
                else:
                    # A unicast PTR answer names the reversed address
                    address = _in_addr_ip(rrname)
                    if address and _is_evidence_ip(address):
                        hints.append(("dns_ptr", target, address, 0.6))
        return hints
    except Exception:
        return []


def _nbns_label(data: bytes, offset: int) -> tuple[str, int]:
    """One NetBIOS name field per RFC 1002 §4.1 — a 0x20 length byte +
    32 half-ASCII chars (the only self-describing label; scopes and
    pointers are followed for the trailing offset). Returns
    (name, offset past the field); raises ValueError when malformed.

    The 16th decoded byte is the NetBIOS type suffix (<00> workstation,
    <20> file server, ...) — dropped from the candidate name so the
    same host's different suffixes fold into one candidate."""
    name = ""
    pos = offset
    for _ in range(32):  # label-count guard
        if pos >= len(data):
            raise ValueError("name runs past the packet")
        n = data[pos]
        if n & 0xC0 == 0xC0:  # label pointer (RFC 883)
            if pos + 1 >= len(data):
                raise ValueError("truncated label pointer")
            target = ((n & 0x3F) << 8) | data[pos + 1]
            if not name:
                if target >= pos:  # pointers point backwards in NBNS use
                    raise ValueError("forward/self label pointer")
                name, _ = _nbns_label(data, target)
            return name, pos + 2
        if n == 0x00:  # root label terminates the name
            return name, pos + 1
        if n == 0x20 and not name:
            if pos + 33 > len(data):
                raise ValueError("truncated half-ASCII label")
            raw = bytearray()
            for i in range(pos + 1, pos + 33, 2):
                hi, lo = data[i] - 0x41, data[i + 1] - 0x41
                if not (0 <= hi <= 15 and 0 <= lo <= 15):
                    raise ValueError("invalid half-ASCII nibble")
                raw.append((hi << 4) | lo)
            name = (
                raw[:15].rstrip(b" \x00").decode("latin-1", "replace")
            )
            pos += 33
            continue
        pos += 1 + n  # scope labels — consumed, ignored
    raise ValueError("too many labels")


def _nbns_names(payload: bytes) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """Walk an RFC 1002 §4.2.1 Name Service packet (questions + resource
    records). Returns (question_names, [(rr_name, [addresses])]).
    Raises ValueError on any malformed structure — callers treat that
    as "no evidence"."""
    if len(payload) < 12:
        raise ValueError("truncated NBNS header")
    qd = int.from_bytes(payload[4:6], "big")
    rr_count = sum(
        int.from_bytes(payload[a : a + 2], "big") for a in (6, 8, 10)
    )
    qnames: list[str] = []
    rrs: list[tuple[str, list[str]]] = []
    offset = 12
    for _ in range(qd):
        name, offset = _nbns_label(payload, offset)
        if offset + 4 > len(payload):
            raise ValueError("malformed question section")
        qnames.append(name)
        offset += 4  # QUESTION_TYPE + QUESTION_CLASS
    for _ in range(rr_count):
        name, offset = _nbns_label(payload, offset)
        if offset + 10 > len(payload):
            raise ValueError("malformed resource record")
        rtype = int.from_bytes(payload[offset : offset + 2], "big")
        rdlength = int.from_bytes(payload[offset + 8 : offset + 10], "big")
        rdata = payload[offset + 10 : offset + 10 + rdlength]
        if len(rdata) != rdlength:
            raise ValueError("truncated rdata")
        addresses: list[str] = []
        if rtype == 0x20:  # NB: NB_FLAGS(2)+ADDRESS(4) per entry (§4.2.4)
            for i in range(0, len(rdata) - 5, 6):
                octets = rdata[i + 2 : i + 6]
                addresses.append(".".join(str(b) for b in octets))
        elif rtype == 1 and len(rdata) == 4:  # A (redirect response)
            addresses.append(".".join(str(b) for b in rdata))
        rrs.append((name, addresses))
        offset += 10 + rdlength
    return qnames, rrs


def _nbns_hints(pkt: ScapyPacket) -> list[tuple[str, str, str, float]]:
    """NBNS (UDP 137, RFC 1002) registration evidence — scapy has no
    NBNS layer, so the payload is parsed on the wire.

    - NAME REGISTRATION / REFRESH REQUESTS (opcode 5/8, R=0): the
      sender CLAIMS the question names → attached to the source IP.
    - Any NB-typed resource record (question + answer/additional
      sections): name → the address entries in its RDATA — covers
      positive registration/query responses (§4.2.5/§4.2.13).
    - Name queries and releases name no host and are ignored.
    """
    try:
        if not pkt.haslayer("UDP"):
            return []
        udp = pkt["UDP"]
        if 137 not in (int(udp.sport), int(udp.dport)):
            return []
        payload = bytes(udp.payload)
        if len(payload) < 12:
            return []
        flags = payload[2]
        response = bool(flags & 0x80)
        opcode = (flags & 0x78) >> 3
        qnames, rrs = _nbns_names(payload)
        hints: list[tuple[str, str, str, float]] = []
        if not response and opcode in (5, 8):
            src_ip = ""
            ips = _extract_ip_layer(pkt)
            if ips:
                src_ip = ips[0]
            if _is_evidence_ip(src_ip):
                for name in qnames:
                    if name:
                        hints.append(("nbns", name, src_ip, 0.75))
        for name, addresses in rrs:
            for address in addresses:
                if name and _is_evidence_ip(address):
                    hints.append(("nbns", name, address, 0.75))
        return hints
    except Exception:
        return []


def _build_info(
    protocol: str,
    src_port: int | None,
    dst_port: int | None,
    tcp_flags: str = "",
    pkt: ScapyPacket | None = None,
) -> str:
    """Build a Wireshark-style summary line.

    When the scapy packet is available, application-layer details are
    added first (DNS query name/type, TLS SNI, HTTP request line + Host,
    ICMP type text) — the plain ports summary is the fallback so the
    format never regresses below the old content.
    """
    if pkt is not None:
        enriched = _dns_info(pkt)
        if enriched:
            return enriched
        sni = _tls_sni(pkt)
        if sni:
            return f"Client Hello (SNI={sni})"
        enriched = _http_info(pkt)
        if enriched:
            return enriched
        enriched = _icmp_info(pkt)
        if enriched:
            return enriched

    flags_part = f" [{format_tcp_flags(tcp_flags)}]" if tcp_flags else ""
    if protocol in ("TCP", "HTTP", "HTTPS", "SSH") and src_port and dst_port:
        return f"{src_port} → {dst_port}{flags_part}"
    if protocol == "DNS":
        return f"DNS {src_port} → {dst_port}"
    if protocol == "UDP" and src_port and dst_port:
        return f"{src_port} → {dst_port}"
    if protocol == "ICMP":
        return protocol
    return protocol


def iter_pcap(pcap_path: Path) -> Iterator[RawPacket]:
    """Stream a PCAP file as RawPacket header data, one packet at a time.

    Same per-packet extraction as parse_pcap/parse_pcap_bytes (shared
    _iter_packets) — but the caller folds packets in as they arrive
    instead of holding every RawPacket (with its full frame bytes) in a
    list. Used by the mission finalize pipeline, where the merged capture
    can be far larger than any memory budget should allow (issue #17).
    PcapReader auto-detects classic pcap vs pcapng, so merged mergecap /
    PcapNgWriter output streams through the same path.
    """
    with PcapReader(str(pcap_path)) as reader:
        yield from _iter_packets(reader)


def parse_pcap(pcap_path: Path) -> list[RawPacket]:
    """Parse a PCAP file and return header data for every packet.

    Args:
        pcap_path: Path to .pcap or .pcapng file.

    Returns:
        List of RawPacket with headers only (no payload).
    """
    with PcapReader(str(pcap_path)) as reader:
        return list(_iter_packets(reader))


def parse_pcap_bytes(data: bytes) -> list[RawPacket]:
    """Parse PCAP contents from memory (multi-file upload validation).

    Parsing from bytes avoids writing temp files for files that may turn
    out to be corrupt — on Windows a failed PcapReader leaks its file
    handle, which would lock a temp file against deletion.
    """
    with PcapReader(io.BytesIO(data)) as reader:
        return list(_iter_packets(reader))


def _iter_packets(reader) -> Iterator[RawPacket]:
    """Yield RawPacket header data for every packet a PcapReader emits.

    The per-packet core shared by the list parsers (parse_pcap /
    parse_pcap_bytes) and the streaming iter_pcap — one implementation,
    so both paths always agree packet for packet."""
    for i, pkt in enumerate(reader):
        # ARP packets: extract sender/target bindings (no IP layer).
        # psrc = sender protocol addr, pdst = target protocol addr.
        if pkt.haslayer("ARP"):
            arp = pkt["ARP"]
            src_mac, dst_mac = _extract_mac_layer(pkt)
            if int(arp.op) == 1:
                arp_info = f"Who has {_safe_str(arp.pdst)}? Tell {_safe_str(arp.psrc)}"
            else:
                arp_info = f"{_safe_str(arp.psrc)} is at {src_mac or _safe_str(arp.hwsrc)}"
            yield RawPacket(
                index=i,
                timestamp=float(pkt.time),
                src_ip=_safe_str(arp.psrc),
                dst_ip=_safe_str(arp.pdst),
                src_mac=src_mac,
                dst_mac=dst_mac,
                protocol="ARP",
                length=len(pkt),
                info=arp_info,
                headers={"op": int(arp.op)},
                payload=pkt.original or bytes(pkt),
            )
            continue

        # Skip other non-IP packets
        ips = _extract_ip_layer(pkt)
        if ips is None:
            continue

        src_ip, dst_ip = ips
        src_mac, dst_mac = _extract_mac_layer(pkt)
        src_port, dst_port, protocol, transport_headers = _extract_transport(pkt)
        ip_headers = _extract_ip_headers(pkt)

        all_headers = {**ip_headers, **transport_headers}
        # Extract TTL and TCP flags for device classification
        ttl = ip_headers.get("ttl", 0)
        tcp_flags = transport_headers.get("flags", "")
        info = _build_info(protocol, src_port, dst_port, tcp_flags, pkt=pkt)
        name_hints = _dhcp_hints(pkt) + _dns_hints(pkt) + _nbns_hints(pkt)

        yield RawPacket(
            index=i,
            timestamp=float(pkt.time),
            src_ip=src_ip,
            dst_ip=dst_ip,
            src_mac=src_mac,
            dst_mac=dst_mac,
            src_port=src_port,
            dst_port=dst_port,
            protocol=protocol,
            length=len(pkt),
            info=info,
            ttl=ttl,
            tcp_flags=tcp_flags,
            headers=all_headers,
            payload=pkt.original or bytes(pkt),
            name_hints=name_hints,
        )
