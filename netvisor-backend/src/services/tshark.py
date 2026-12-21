"""tshark integration for packet filtering and drill-down.

Uses tshark CLI (part of Wireshark) to filter packets directly from PCAP files.
No packets stored in DB — lazy-loaded on demand.
"""

import re
import shutil
import subprocess
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from src.config import settings
from src.logging import get_logger
from src.services.parser import TCP_PORT_LABELS, UDP_PORT_LABELS
from src.services.search_terms import parse_hex_term, sanitize_search_term

log = get_logger("tshark")

# Common tshark installation paths on Windows
_WINDOWS_TSHARK_PATHS = [
    Path(r"C:\Program Files\Wireshark\tshark.exe"),
    Path(r"C:\Program Files (x86)\Wireshark\tshark.exe"),
]

_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Cached major version of the tshark binary (None = not checked yet).
_TSHARK_VERSION_MAJOR: int | None = None


def _find_tshark() -> str:
    """Find the tshark executable. Returns the path/command to use.

    Search order:
      1. NETVISOR_TSHARK_PATH (explicit deployment override)
      2. PATH (via shutil.which)
      3. Common Windows install locations
    """
    explicit = settings.tshark_path.strip()
    if explicit:
        return explicit

    # Try PATH first
    found = shutil.which("tshark")
    if found:
        return found

    # Try common Windows paths
    for p in _WINDOWS_TSHARK_PATHS:
        if p.exists():
            log.info("tshark found at non-PATH location: %s", p)
            return str(p)

    return "tshark"  # fallback — will fail in check_tshark_available


def check_tshark_available() -> bool:
    """Check if tshark is installed and accessible."""
    tshark = _find_tshark()
    try:
        result = subprocess.run(
            [tshark, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=_no_window,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def get_tshark_major_version() -> int:
    """Major version of the tshark binary; 0 when unknown/unavailable.

    Cached for the process lifetime. The display-filter syntax differs
    between Wireshark 3.x (no string()/lower(), capitalized _ws.col.Info)
    and 4.x — the search clause builder picks per version.
    """
    global _TSHARK_VERSION_MAJOR
    if _TSHARK_VERSION_MAJOR is not None:
        return _TSHARK_VERSION_MAJOR
    _TSHARK_VERSION_MAJOR = 0
    tshark = _find_tshark()
    try:
        result = subprocess.run(
            [tshark, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=_no_window,
        )
        m = re.search(r"TShark \(Wireshark\) (\d+)\.", result.stdout)
        if m:
            _TSHARK_VERSION_MAJOR = int(m.group(1))
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    return _TSHARK_VERSION_MAJOR


def _parse_ports(value: str) -> list[int]:
    """Parse a port list string: '443', '443, 8443', '443 or 8443', '443||8443'.

    OR-only semantics — AND between ports makes no sense for the
    (src, dst) port pair of a single packet.
    Out-of-range/non-numeric tokens are dropped; if the input was
    non-empty but nothing parses, the callers treat that as "no match"
    (an impossible filter) rather than "no filter" — silently showing
    ALL packets for a bogus port would be a lie.
    """
    import re as _re
    return [int(p) for p in _re.findall(r"\d+", value) if 0 < int(p) <= 65535]


def _append_port_filter(filters: list[str], raw: str, clauses: list[str]) -> None:
    """Append OR-joined port clauses; a non-empty input with no valid ports
    becomes an impossible filter (matches nothing) instead of being ignored."""
    if clauses:
        filters.append(clauses[0] if len(clauses) == 1 else "||".join(clauses))
    elif raw.strip():
        # Bogus input (e.g. "99999", "abc") — frame numbers start at 1,
        # so this matches nothing on purpose.
        filters.append("frame.number==0")


def normalize_ip(value: str) -> str | None:
    """Normalize an IP filter string to a CIDR network (IPv4 prefix match).

    Partial input is a prefix: '192.' or '192' → 192.0.0.0/8,
    '192.168.' → 192.168.0.0/16, '192.168.1.' → 192.168.1.0/24,
    '192.168.1.5' → exact /32. IPv6 (contains ':') is passed through
    as an exact literal.

    Returns None for garbage input — callers must treat that as "no
    match", never "no filter" (silently showing ALL packets for a
    bogus IP would be a lie). Shared with the scapy fallback.
    """
    clean = value.strip()
    if not clean:
        return None
    if ":" in clean:
        # IPv6 literal — no prefix magic, exact match only
        return clean
    if clean.endswith("."):
        clean = clean[:-1]
    parts = clean.split(".")
    if not parts or len(parts) > 4:
        return None
    if not all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return None
    if len(parts) == 4:
        return clean
    padded = ".".join(parts + ["0"] * (4 - len(parts)))
    return f"{padded}/{len(parts) * 8}"


# ── protocol= filter: label-based, shared with the scapy parser ──────────
# Issue #82: protocol= filters by the parser's protocol LABEL (the table's
# protocol column), never by tshark's wire dissection. Port-labelled
# protocols are built from the SAME port table the parser labels with
# (parser.TCP_PORT_LABELS / UDP_PORT_LABELS), so both engines return
# identical row sets.

def _port_label_clause(
    table: tuple[tuple[str, tuple[int, ...]], ...],
    label: str,
    field: str,
) -> str | None:
    """tshark clause for frames the parser labels `label` (uppercase).

    Mirrors the parser's first-match-wins port table: a later entry's
    clause also excludes the ports of every earlier entry, so a frame
    carrying two table ports (e.g. 443 and 80) is filtered exactly like
    the parser labels it.
    """
    earlier: list[int] = []
    for entry_label, ports in table:
        if entry_label == label:
            port_clause = "||".join(f"{field}=={p}" for p in ports)
            if earlier:
                excluded = "||".join(f"{field}=={p}" for p in earlier)
                return f"({port_clause})&&!({excluded})"
            return port_clause
        earlier.extend(ports)
    return None


def _protocol_filter_clause(name: str) -> str:
    """tshark clause matching exactly the rows the parser labels `name`.

    Parity contract (issue #82): `https` = every TCP frame on port 443
    (SYN/ACK/ACK included, not just dissected TLS), `http` = TCP 80/8080,
    `ssh` = TCP 22, `dns` = UDP 53; `tcp`/`udp` cover their whole
    transport family (all TCP / all UDP frames, labelled sub-protocols
    included); `arp`/`icmp`/`other` by layer presence. A label the parser
    never assigns matches NOTHING (bogus-input rule) instead of producing
    a tshark filter error or a dissection-based row set.
    """
    key = name.upper()
    if key == "TCP":
        return "tcp"
    if key == "UDP":
        return "udp"
    if key == "ARP":
        return "arp"
    if key == "ICMP":
        return "icmp"
    if key == "OTHER":
        # Parser: IP/IPv6 frames without a TCP, UDP or (v4) ICMP layer —
        # ICMPv6 is not scapy's ICMP layer, so it is OTHER too (tshark's
        # `icmp` matches only ICMPv4, so it stays in this clause).
        return "(ip||ipv6)&&!(tcp||udp||icmp)"
    clause = _port_label_clause(TCP_PORT_LABELS, key, "tcp.port")
    if clause is None:
        clause = _port_label_clause(UDP_PORT_LABELS, key, "udp.port")
    if clause is None:
        return "frame.number==0"
    return clause


def parse_ip_filter(value: str) -> tuple[str, str] | None:
    """Classify an IP filter input into a match kind + value (shared with scapy).

    ('cidr',  'a.b.c.d/m') — dotted input: prefix match, '192.' → 192.0.0.0/8,
                             '192.168.1.5' → exact /32
    ('octet', '117')       — bare number: ANY octet equals it, so '117' matches
                             both 117.x.x.x ('117*') and x.x.x.117 ('*117')
    ('exact', 'literal')   — IPv6 pass-through (no prefix magic)
    None                   — garbage input (callers must treat as no-match)
    """
    clean = value.strip()
    if not clean:
        return None
    if ":" in clean:
        return ("exact", clean)
    if "." in clean:
        cidr = normalize_ip(clean)
        return ("cidr", cidr) if cidr else None
    if clean.isdigit() and 0 <= int(clean) <= 255:
        return ("octet", clean)
    return None


# TCP flag filter: UI flag name → tshark boolean display-filter clause.
# Plain boolean fields, valid on tshark 3.x AND 4.x (no WSRE or other
# version-dependent syntax). NOTE: the RST field is spelled
# tcp.flags.reset — tcp.flags.rst is NOT a valid field (verified on
# 4.4.5); same spelling the rst_only preset already uses.
TCP_FLAG_CLAUSES: dict[str, str] = {
    "ack": "tcp.flags.ack==1",
    "fin": "tcp.flags.fin==1",
    "psh": "tcp.flags.push==1",
    "rst": "tcp.flags.reset==1",
    "syn": "tcp.flags.syn==1",
}


def parse_flag_filter(value: str | None) -> list[str]:
    """Parse a comma-separated TCP flag filter string (shared classifier).

    Names are case-insensitive, order-insensitive and deduplicated;
    None/empty/whitespace input means no flag filtering ([]). Unknown
    names raise ValueError listing the valid values — the routes turn
    that into a 400. Shared with the scapy fallback (parity rule), so
    parsing, validation and the valid-values list live in one spot.
    """
    if not value or not value.strip():
        return []
    flags: list[str] = []
    for token in value.split(","):
        name = token.strip().lower()
        if not name:
            continue
        if name not in TCP_FLAG_CLAUSES:
            raise ValueError(
                f"Unknown TCP flag: {name!r}. "
                f"Valid values: {', '.join(sorted(TCP_FLAG_CLAUSES))}"
            )
        if name not in flags:
            flags.append(name)
    return flags


def _ip_expr(field: str, parsed: tuple[str, str]) -> str:
    """tshark expression for a parsed IP filter (handles ARP protocol addrs)."""
    kind, v = parsed
    if kind == "octet":
        # "Any octet equals n" via byte indexing (address fields support [i]):
        # 117 matches 117.x.x.x, x.117.x.x, x.y.117.x, x.y.z.117 — but not 1175.
        # Byte-slicing also works on ARP protocol addresses.
        side = "src" if field.endswith("src") else "dst"
        clauses = [f"{field}[{i}]=={v}" for i in range(4)]
        arp_clauses = [f"arp.{side}.proto_ipv4[{i}]=={v}" for i in range(4)]
        return "(" + "||".join(clauses + arp_clauses) + ")"
    if kind == "exact":
        return f"{field}=={v}"
    # cidr — ARP protocol addresses support CIDR equality too
    side = "src" if field.endswith("src") else "dst"
    return f"({field}=={v}||arp.{side}.proto_ipv4=={v})"


# Protocol search: the scapy parser labels packets by well-known port,
# tshark labels them by dissection (and spells some differently, e.g.
# TLSv1.2 for scapy's HTTPS) — _ws.col.protocol can't be filtered with
# string()/contains at all, so each shared label maps to a tshark
# expression matching the SAME rows: layer presence OR the well-known
# port that drives the scapy label.
_PROTOCOL_SEARCH_EXPR: list[tuple[str, str]] = [
    ("TCP", "tcp"),
    ("UDP", "udp"),
    ("HTTP", "http||tcp.port==80||tcp.port==8080"),
    ("HTTPS", "tls||tcp.port==443"),
    ("TLS", "tls||tcp.port==443"),
    ("DNS", "dns||udp.port==53"),
    ("ARP", "arp"),
    ("ICMP", "icmp"),
    ("SSH", "ssh||tcp.port==22"),
    ("DHCP", "dhcp||udp.port==67||udp.port==68"),
    ("QUIC", "quic||udp.port==443"),
    ("FTP", "ftp||tcp.port==21"),
    ("SMTP", "smtp||tcp.port==25"),
    ("TELNET", "telnet||tcp.port==23"),
]


# Regex metacharacters — escaped for Wireshark's regex engine (WSRE)
_REGEX_META = set(r"\.^$|()[]*+?{}")


def _wsre_escape(text: str) -> str:
    """Escape a literal search term for a tshark `matches` pattern.

    WSRE (Wireshark 4.x regex) REJECTS backslash escapes in patterns
    ('\\.' → "not a valid character escape sequence"), so each regex
    metacharacter is wrapped in a character class instead: '.' → '[.]'.
    Character classes are valid PCRE too, so the same escaping works for
    the tshark 3.x fallback clause.

    '^' never reaches this function: it is SANITIZED OUT of the term
    beforehand (_build_search_clause), because WSRE cannot express a
    literal caret at all (verified live on 4.4.5: '\\^' is rejected as
    an invalid escape, '[^]' is an unterminated negated class, and
    '[]^]' compiles but MISPARSES — it matches unrelated text instead
    of a literal caret; a bare '^' is an anchor matching everything).
    The scapy engine strips the same characters, so both engines stay
    in parity.
    """
    return "".join(f"[{c}]" if c in _REGEX_META else c for c in text)


def _build_search_clause(search: str, major_version: int | None = None) -> str:
    """Display-filter clause for the free-text `search` term.

    Case-insensitive substring across: Info column, src/dst IP (incl. ARP
    protocol addresses), src/dst ports (TCP + UDP), protocol, and the
    raw frame bytes (payload search) — OR semantics (the term matches a
    packet if ANY field contains it).

    tshark 4.x recipe (verified against 4.4.5):
      - string fields:  _ws.col.info matches "(?i)<regex>"
      - address/integer fields: string(<field>) matches "(?i)<regex>"
        (bare `matches` does NOT work on address/integer fields, and
        `contains` is case-sensitive)
      - protocol: presence/port expressions from _PROTOCOL_SEARCH_EXPR
      - payload text: frame matches "(?i)<regex>" — `matches` DOES work
        on the frame byte field and honors (?i) (verified live: exact-case
        `frame contains "NetVisorProbe"` matched only exact-case frames,
        while `frame matches "(?i)netvisorprobe"` matched all case
        variants), keeping scapy's bytes.lower() parity
      - hex-syntax term (parse_hex_term): frame contains xx:xx:… — a
        byte-string search ONLY (no text-field OR; scapy does the same).
        The 0x-prefix form is NOT valid tshark syntax here (parsed as an
        unsigned integer — filter error), so the term is always emitted
        as a colon-separated byte string.
      - regex metacharacters are class-escaped (_wsre_escape) — WSRE
        rejects backslash escapes in patterns
    tshark 3.x: string()/lower() don't exist and the Info field is spelled
    _ws.col.Info — degrade to a case-insensitive Info-only search (never
    a 500; the widened fields, payload text and hex bytes are 4.x
    capabilities, see /api/config searchFields).
    """
    safe = sanitize_search_term(search)
    if not safe:
        return ""
    if major_version is None:
        major_version = get_tshark_major_version()
    pattern = _wsre_escape(safe)
    # Version UNKNOWN (0) defaults to the 4.x shape — _ws.col.Info is
    # REJECTED by tshark 4.x outright, so a misdetection must not fall back
    # to it; the 3.x shape is only for a known version 3.
    if major_version == 3:
        return f'_ws.col.Info matches "(?i){pattern}"'
    hex_bytes = parse_hex_term(safe)
    if hex_bytes is not None:
        # Hex byte-sequence search — byte-string ONLY, mirroring the
        # scapy engine (hex term ⇒ no text-field OR on either side).
        return "frame contains " + ":".join(f"{b:02x}" for b in hex_bytes)
    clauses = [
        f'_ws.col.info matches "(?i){pattern}"',
        f'string(ip.src) matches "(?i){pattern}"',
        f'string(ip.dst) matches "(?i){pattern}"',
        f'string(arp.src.proto_ipv4) matches "(?i){pattern}"',
        f'string(arp.dst.proto_ipv4) matches "(?i){pattern}"',
        f'string(tcp.srcport) matches "(?i){pattern}"',
        f'string(tcp.dstport) matches "(?i){pattern}"',
        f'string(udp.srcport) matches "(?i){pattern}"',
        f'string(udp.dstport) matches "(?i){pattern}"',
        # Payload text over the raw frame bytes (what the hex dump /
        # payload endpoint shows) — case-insensitive, same domain as
        # scapy's RawPacket.payload.
        f'frame matches "(?i){pattern}"',
    ]
    term = safe.lower()
    clauses.extend(
        expr for label, expr in _PROTOCOL_SEARCH_EXPR if term in label.lower()
    )
    return "||".join(clauses)


def build_display_filter(
    protocol: str | None = None,
    protocol_exclude: str | None = None,
    port: str | None = None,
    src_port: str | None = None,
    dst_port: str | None = None,
    src_ip: str | None = None,
    dst_ip: str | None = None,
    stream: int | None = None,
    ip: str | None = None,
    ip_direction: str = "any",
    subnet: str | None = None,
    subnet_scope: str = "all",
    search: str | None = None,
    syn_only: bool = False,
    rst_only: bool = False,
    flags: str | None = None,
    time_from: float | None = None,
    time_to: float | None = None,
    frame_numbers: Iterable[int] | None = None,
) -> str:
    """Build a tshark display filter from simple UI params.

    Same-type filters OR together (e.g. multiple protocols or ports),
    cross-type filters AND together — matching Wireshark conventions.

    Examples:
        protocol="tcp" → "tcp"
        protocol="tcp,udp" → "(tcp||udp)"
        protocol="https" → "tcp.port==443" (port label, not TLS dissection)
        protocol="http" → "tcp.port==80||tcp.port==8080"
        port="443", → "tcp.port==443||udp.port==443"
        port="443,8443" (also accepts "443 or 8443", "443||8443")
          → "(tcp.port==443||udp.port==443)||(tcp.port==8443||udp.port==8443)"
        src_port="443,8443" →
          "(tcp.srcport==443||udp.srcport==443)||(tcp.srcport==8443||udp.srcport==8443)"
        dst_port="53" → "tcp.dstport==53||udp.dstport==53"
        src_ip="10.0.0.1" → "ip.src==10.0.0.1"
        src_ip="192.168." → "ip.src==192.168.0.0/16"  (octet prefix match)
        stream=7 → "tcp.stream==7"
        ip="10.0.0.1", ip_direction="any" → "ip.src==10.0.0.1||ip.dst==10.0.0.1"
        subnet="192.168.1.0/24", subnet_scope="local" → "(ip.src==...||ip.dst==...||arp)"
        subnet_scope="external" → "ip&&!(!ip.src==...||!ip.dst==...)"
        search="google" → case-insensitive OR across info, IPs, ports,
          protocol, payload bytes (see _build_search_clause);
        search="0xdeadbeef" → raw byte-sequence search (frame contains)
        syn_only=True → "tcp.flags.syn==1&&tcp.flags.ack==0"
        flags="syn,ack" → "tcp.flags.syn==1&&tcp.flags.ack==1"
          (AND semantics — every requested flag must be set; the
          tcp.flags.* fields only exist on TCP packets, so non-TCP
          traffic is excluded implicitly)
        time_from=100.5 → "frame.time_epoch >= 100.5"
        time_from=100.5, time_to=200.0 →
          "(frame.time_epoch >= 100.5)&&(frame.time_epoch <= 200.0)"
        frame_numbers={3, 7} → "frame.number==3||frame.number==7"
          (computed frame-number set, e.g. the analysis= filter — issue #43);
          an EMPTY set → "frame.number==0" (matches nothing, bogus-input rule)
    """
    filters: list[str] = []

    if stream is not None:
        filters.append(f"tcp.stream=={stream}")

    if syn_only:
        filters.append("tcp.flags.syn==1&&tcp.flags.ack==0")

    if rst_only:
        # Any TCP reset — refusals, firewall rejects, aborted connections.
        # RST+ACK counts too (the common server-rejection shape).
        filters.append("tcp.flags.reset==1")

    if flags:
        # Comma-separated TCP flags, ALL required (AND). parse_flag_filter
        # is the shared classifier — already validated by the routes, so a
        # ValueError here only reaches direct service callers.
        flag_names = parse_flag_filter(flags)
        if flag_names:
            filters.append("&&".join(TCP_FLAG_CLAUSES[f] for f in flag_names))

    # Capture-time window (epoch seconds, inclusive bounds) — each side
    # independently omissible. Parity with scapy p.timestamp comparisons.
    if time_from is not None:
        filters.append(f"frame.time_epoch >= {time_from}")

    if time_to is not None:
        filters.append(f"frame.time_epoch <= {time_to}")

    if protocol and protocol.lower() != "all":
        # Support comma-separated protocol lists, e.g. "tcp,udp" → (tcp||udp).
        # Clauses are label-based (shared port table, issue #82).
        protos = [p.strip() for p in protocol.split(",") if p.strip()]
        clauses = [_protocol_filter_clause(p) for p in protos]
        if len(clauses) == 1:
            filters.append(clauses[0])
        elif clauses:
            filters.append("||".join(clauses))

    if protocol_exclude and protocol_exclude.lower() != "all":
        # Excluded protocols: NOT (a||b) — packets in ANY excluded label drop out
        protos = [p.strip() for p in protocol_exclude.split(",") if p.strip()]
        clauses = [_protocol_filter_clause(p) for p in protos]
        if len(clauses) == 1:
            filters.append(f"!({clauses[0]})")
        elif clauses:
            filters.append(f"!({'||'.join(clauses)})")

    if port:
        # Multi-port OR: either side of the connection matches any listed port
        port_filters = [f"tcp.port=={p}||udp.port=={p}" for p in _parse_ports(port)]
        _append_port_filter(filters, port, port_filters)

    if src_port:
        # Source-port-only filter (TCP or UDP)
        port_filters = [f"tcp.srcport=={p}||udp.srcport=={p}" for p in _parse_ports(src_port)]
        _append_port_filter(filters, src_port, port_filters)

    if dst_port:
        # Destination-port-only filter (TCP or UDP)
        port_filters = [f"tcp.dstport=={p}||udp.dstport=={p}" for p in _parse_ports(dst_port)]
        _append_port_filter(filters, dst_port, port_filters)

    if src_ip:
        parsed = parse_ip_filter(src_ip)
        # ARP packets carry protocol addresses (arp.src/dst.proto_ipv4) —
        # ghost nodes like "Who has X?" must stay filterable.
        filters.append(_ip_expr("ip.src", parsed) if parsed else "frame.number==0")

    if dst_ip:
        parsed = parse_ip_filter(dst_ip)
        filters.append(_ip_expr("ip.dst", parsed) if parsed else "frame.number==0")

    # Generic IP filter with direction (ip.addr semantics: src OR dst)
    if ip:
        parsed = parse_ip_filter(ip)
        if parsed:
            if ip_direction == "src":
                filters.append(_ip_expr("ip.src", parsed))
            elif ip_direction == "dst":
                filters.append(_ip_expr("ip.dst", parsed))
            else:
                filters.append(f"{_ip_expr('ip.src', parsed)}||{_ip_expr('ip.dst', parsed)}")
        else:
            filters.append("frame.number==0")

    # Subnet scope (Local / External). IPv4 only.
    if subnet and subnet_scope in ("local", "external"):
        safe_subnet = subnet.replace('"', "").replace("\\", "").strip()
        if subnet_scope == "local":
            # ARP has no IP layer but is inherently local — include it
            filters.append(f"ip.src=={safe_subnet}||ip.dst=={safe_subnet}||arp")
        else:
            # "External" = at least one endpoint outside the subnet.
            # ("ip" guard excludes ARP; every local-capture packet has one
            # endpoint inside, so plain negation would always be empty.)
            # NOTE: explicit parens required — bare "!ip.src==S" is a
            # Wireshark precedence trap (silently matched local packets!).
            filters.append(f"ip&&(!(ip.src=={safe_subnet})||!(ip.dst=={safe_subnet}))")

    # Free-text search: case-insensitive substring across info, IPs,
    # ports, protocol and payload bytes (OR semantics); a hex-syntax
    # term becomes a raw byte-sequence search — see _build_search_clause
    # for the per-version syntax (4.x widened, 3.x Info-only fallback).
    if search:
        clause = _build_search_clause(search)
        if clause:
            filters.append(clause)

    if frame_numbers is not None:
        # Computed frame-number set (analysis= filters, issue #43): an
        # explicit OR-joined frame.number clause. An EMPTY set matches
        # NOTHING (frame.number==0, same convention as bogus port/IP input)
        # instead of degrading to "no filter".
        numbers = sorted(set(frame_numbers))
        if numbers:
            filters.append("||".join(f"frame.number=={n}" for n in numbers))
        else:
            filters.append("frame.number==0")

    if not filters:
        return ""

    return "&&".join(f"({f})" for f in filters)


def filter_packets(
    pcap_path: Path,
    display_filter: str = "",
    page: int = 1,
    page_size: int = 50,
) -> dict:
    """Run tshark with filter, return paginated packet headers.

    Args:
        pcap_path: Path to the PCAP file.
        display_filter: tshark display filter string.
        page: Page number (1-indexed).
        page_size: Number of packets per page.

    Returns:
        Dict with packets, total count, pagination info, and filter used.
    """
    if not pcap_path.exists():
        raise FileNotFoundError(f"PCAP file not found: {pcap_path}")

    tshark = _find_tshark()
    _create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    # ── Count total matching packets ────────────────────────────────
    count_cmd = [
        tshark, "-r", str(pcap_path),
        "-T", "fields", "-e", "frame.number",
    ]
    if display_filter:
        count_cmd.extend(["-Y", display_filter])

    try:
        count_result = subprocess.run(
            count_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            creationflags=_create_no_window,
        )
        lines_raw = count_result.stdout.strip()
        total = len(lines_raw.split("\n")) if lines_raw else 0
    except subprocess.TimeoutExpired:
        log.warning("tshark timed out counting packets for %s", pcap_path.name)
        raise TimeoutError("tshark timed out counting packets") from None

    # ── Fetch the requested page ────────────────────────────────────
    offset = (page - 1) * page_size

    fields = [
        "frame.number",
        "frame.time_epoch",
        "ip.src",
        "ip.dst",
        "arp.src.proto_ipv4",
        "arp.dst.proto_ipv4",
        "tcp.srcport",
        "tcp.dstport",
        "udp.srcport",
        "udp.dstport",
        "_ws.col.Protocol",
        "frame.len",
        "_ws.col.Info",
        "tcp.stream",
        "ipv6.src",
        "ipv6.dst",
    ]

    cmd = [tshark, "-r", str(pcap_path), "-T", "fields"]
    for fld in fields:
        cmd.extend(["-e", fld])
    cmd.extend(["-E", "separator=|", "-E", "quote=n"])

    if display_filter:
        cmd.extend(["-Y", display_filter])

    # Read up to offset + page_size packets, then slice
    cmd.extend(["-c", str(offset + page_size)])

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            creationflags=_create_no_window,
        )
    except subprocess.TimeoutExpired:
        log.warning("tshark timed out filtering packets for %s", pcap_path.name)
        raise TimeoutError("tshark timed out filtering packets") from None

    if result.returncode != 0:
        stderr = result.stderr.strip()
        log.error("tshark error: %s", stderr)
        raise RuntimeError(f"tshark error: {stderr}")

    # ── Parse output ────────────────────────────────────────────────
    packets: list[dict] = []
    out_lines = result.stdout.strip().split("\n") if result.stdout.strip() else []

    for i, line in enumerate(out_lines):
        if i < offset:
            continue
        if len(packets) >= page_size:
            break

        parts = line.split("|")
        if len(parts) < 14:
            continue

        try:
            frame_num = int(parts[0].strip('"')) if parts[0] else 0
            epoch_str = parts[1].strip('"') if parts[1] else "0"
            src_ip = parts[2].strip('"') if parts[2] else ""
            dst_ip = parts[3].strip('"') if parts[3] else ""
            # ARP has no IP layer — fall back to its protocol addresses
            # (sender/target), matching what the scapy parser provides
            arp_src = parts[4].strip('"') if parts[4] else ""
            arp_dst = parts[5].strip('"') if parts[5] else ""
            # IPv6 has no IPv4 layer — fall back to the IPv6 addresses
            # (matching what the scapy parser provides)
            ipv6_src = parts[14].strip('"') if len(parts) > 14 else ""
            ipv6_dst = parts[15].strip('"') if len(parts) > 15 else ""
            if not src_ip:
                src_ip = arp_src or ipv6_src
            if not dst_ip:
                dst_ip = arp_dst or ipv6_dst
            tcp_src = parts[6].strip('"') if parts[6] else ""
            tcp_dst = parts[7].strip('"') if parts[7] else ""
            udp_src = parts[8].strip('"') if parts[8] else ""
            udp_dst = parts[9].strip('"') if parts[9] else ""
            protocol = parts[10].strip('"') if parts[10] else "OTHER"
            length = int(parts[11].strip('"')) if parts[11] else 0
            info = parts[12].strip('"') if parts[12] else ""
            stream_str = parts[13].strip('"') if parts[13] else ""

            src_port = int(tcp_src) if tcp_src else (int(udp_src) if udp_src else None)
            dst_port = int(tcp_dst) if tcp_dst else (int(udp_dst) if udp_dst else None)

            stream = int(stream_str) if stream_str else None

            timestamp = float(epoch_str) if epoch_str else 0.0
            ts_dt = datetime.fromtimestamp(timestamp, tz=UTC)
            ts_formatted = ts_dt.strftime("%H:%M:%S.%f")[:-3]  # HH:MM:SS.mmm

            packets.append({
                "packetIndex": frame_num,
                "timestamp": timestamp,
                "timestampFormatted": ts_formatted,
                "srcIp": src_ip,
                "dstIp": dst_ip,
                "srcPort": src_port,
                "dstPort": dst_port,
                "protocol": protocol,
                "length": length,
                "info": info,
                "stream": stream,
            })
        except (ValueError, IndexError):
            continue

    return {
        "packets": packets,
        "total": total,
        "page": page,
        "pageSize": page_size,
        "filterApplied": display_filter or None,
    }


def get_packet_detail(
    pcap_path: Path,
    packet_index: int,
) -> dict:
    """Get full protocol dissection for a single packet using tshark -V.

    Returns the raw hex dump plus a parsed dissection tree with all protocol
    layers (Frame, Ethernet, IP, TCP/UDP, Application, etc.).
    """
    if not pcap_path.exists():
        raise FileNotFoundError(f"PCAP file not found: {pcap_path}")

    tshark = _find_tshark()

    # ── Get verbose dissection (tshark -V) ────────────────────────
    # -V gives full protocol tree, -c 1 limits to one packet,
    # -Y filters to the specific frame number.
    cmd = [
        tshark, "-r", str(pcap_path),
        "-V",
        "-Y", f"frame.number=={packet_index}",
    ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=_no_window,
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError("tshark timed out dissecting packet") from None

    if result.returncode != 0:
        stderr = result.stderr.strip()
        log.error("tshark detail error: %s", stderr)
        raise RuntimeError(f"tshark error: {stderr}")

    dissection_text = result.stdout.strip()
    if not dissection_text:
        raise FileNotFoundError(f"Packet {packet_index} not found in capture")

    # ── Parse dissection into structured layers ───────────────────
    layers = _parse_dissection(dissection_text)

    # ── Get raw hex dump + arrival timestamp (scapy — reliable) ──
    # The per-packet PCAP timestamp header is the same value tshark's
    # frame.time_epoch reports, so float(pkt.time) keeps the detail
    # response's `timestamp` identical to the packet-list rows and to the
    # scapy engine (engine parity).
    hex_dump = ""
    timestamp = None
    try:
        from scapy.all import PcapReader
        with PcapReader(str(pcap_path)) as reader:
            for i, pkt in enumerate(reader):
                if i == packet_index - 1:  # tshark frame numbers are 1-indexed
                    hex_dump = bytes(pkt).hex()
                    timestamp = float(pkt.time)
                    break
    except Exception:
        pass  # hex dump is nice-to-have, not critical

    return {
        "packetIndex": packet_index,
        "timestamp": timestamp,
        "layers": layers,
        "raw": hex_dump,
        "rawDissection": dissection_text,
    }


def get_stream_endpoints(
    pcap_path: Path,
    stream: int,
) -> dict:
    """Get the unique endpoint IPs (and packet count) of a TCP stream.

    Used by the frontend to filter the graph to just the nodes involved
    in a followed stream.
    """
    if not pcap_path.exists():
        raise FileNotFoundError(f"PCAP file not found: {pcap_path}")

    tshark = _find_tshark()

    cmd = [
        tshark, "-r", str(pcap_path),
        "-T", "fields",
        "-e", "ip.src", "-e", "ip.dst",
        "-Y", f"tcp.stream=={stream}",
        "-E", "separator=|", "-E", "quote=n",
    ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            creationflags=_no_window,
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError("tshark timed out getting stream endpoints") from None

    if result.returncode != 0:
        stderr = result.stderr.strip()
        log.error("tshark stream endpoints error: %s", stderr)
        raise RuntimeError(f"tshark error: {stderr}")

    ips: set[str] = set()
    packet_count = 0
    for line in result.stdout.strip().split("\n"):
        if not line.strip():
            continue
        packet_count += 1
        parts = line.split("|")
        if len(parts) >= 2:
            for ip in parts[:2]:
                if ip.strip():
                    ips.add(ip.strip())

    return {
        "stream": stream,
        "ips": sorted(ips),
        "packetCount": packet_count,
    }


def get_filter_endpoints(
    pcap_path: Path,
    display_filter: str = "",
) -> dict:
    """Get unique endpoint IPs (and packet count) matching a display filter.

    Used by the frontend to prune the graph to nodes that actually appear
    in the filtered packet set.
    """
    if not pcap_path.exists():
        raise FileNotFoundError(f"PCAP file not found: {pcap_path}")

    tshark = _find_tshark()

    cmd = [
        tshark, "-r", str(pcap_path),
        "-T", "fields",
        "-e", "ip.src", "-e", "ip.dst",
        "-e", "arp.src.proto_ipv4", "-e", "arp.dst.proto_ipv4",
        "-e", "ipv6.src", "-e", "ipv6.dst",
    ]
    if display_filter:
        cmd.extend(["-Y", display_filter])
    cmd.extend(["-E", "separator=|", "-E", "quote=n"])

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            creationflags=_no_window,
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError("tshark timed out getting filtered endpoints") from None

    if result.returncode != 0:
        stderr = result.stderr.strip()
        log.error("tshark filtered endpoints error: %s", stderr)
        raise RuntimeError(f"tshark error: {stderr}")

    ips: set[str] = set()
    packet_count = 0
    for line in result.stdout.strip().split("\n"):
        if not line.strip():
            continue
        packet_count += 1
        parts = line.split("|")
        if len(parts) >= 6:
            # ARP has no IP layer — use its protocol addresses (sender/target);
            # IPv6 has no IPv4 layer — use its IPv6 addresses
            src = parts[0].strip() or parts[2].strip() or parts[4].strip()
            dst = parts[1].strip() or parts[3].strip() or parts[5].strip()
            for ip in (src, dst):
                if ip:
                    ips.add(ip)

    return {
        "ips": sorted(ips),
        "packetCount": packet_count,
        "filterApplied": display_filter or None,
    }


def _parse_dissection(text: str) -> list[dict]:
    """Parse tshark -V output into structured protocol layers.

    Input format (indented text):
        Frame 6: 164 bytes on wire...
        Ethernet II, Src: ..., Dst: ...
            Destination: ...
            Source: ...
            Type: IPv4 (0x0800)
        Internet Protocol Version 4, Src: 192.168.1.107, Dst: 192.168.1.105
            0100 .... = Version: 4
            .... 0101 = Header Length: 20 bytes
            ...
        Transmission Control Protocol, Src Port: 61699, Dst Port: 8009
            Source Port: 61699
            Destination Port: 8009
            ...

    Returns list of layers, each with name, summary line, and parsed fields.
    """
    layers: list[dict] = []
    current_layer: dict | None = None

    for line in text.split("\n"):
        if not line.strip():
            continue

        # Top-level lines (no leading whitespace) are layer headers
        if line and not line[0].isspace():
            if current_layer:
                layers.append(current_layer)
            current_layer = {
                "name": line.strip().split(",")[0].strip(),  # "Frame 6" → "Frame 6"
                "summary": line.strip(),
                "fields": [],
            }
        elif current_layer is not None:
            # Indented lines are fields within the current layer
            stripped = line.strip()
            if ":" in stripped:
                # Split on first colon to get key: value
                key, _, value = stripped.partition(":")
                key = key.strip()
                value = value.strip()
                # Skip binary representation lines (e.g. "0100 .... = Version: 4")
                if "= " in key:
                    key = key.split("=")[-1].strip()
                current_layer["fields"].append({
                    "key": key,
                    "value": value,
                })
            else:
                # Continuation or info line without colon
                current_layer["fields"].append({
                    "key": "",
                    "value": stripped,
                })

    if current_layer:
        layers.append(current_layer)

    return layers