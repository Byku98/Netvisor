"""Packet-engine parity harness (issue #42): tshark vs scapy, one PCAP.

Runs BOTH packet engines over the SAME capture with the SAME filter params
through the production dispatcher (packet_source.filter_packets, which
re-reads NETVISOR_PACKET_SOURCE on every call) and asserts identical
results. The synthetic fixture below is a designed superset: ARP
request+reply, three TCP streams (SYN/SYN-ACK/ACK/PSH/FIN/RST across
multiple port pairs), a DNS query/response, a plain UDP probe, and TLS
ClientHello (SNI) + Application Data traffic carrying the known
``17 03 03 00 69`` record-header byte pattern. It is generated into the
pytest tmp dir at run time (never committed) and is byte-deterministic:
handcrafted TLS bytes (no scapy TLS randomness), explicit MACs, and exact
decimal timestamps, so every case's expected frame set is stable.

Row identity is compared on the stable keys packetIndex, timestamp, srcIp,
dstIp, srcPort, dstPort, length. Documented INTENTIONAL divergences —
excluded from the comparison, never an accident:
- protocol labels: the protocol column is not compared — scapy labels
  by well-known port (HTTPS for every TCP frame on 443), tshark shows its
  wire dissection (TLSv1.2). The protocol= FILTER, however, is label-based
  on BOTH engines (shared port table, issue #82: https = every TCP frame
  on port 443, handshake frames included) and IS pinned by the matrix
  (protocol_http / protocol_https / protocol_ssh / protocol_exclude_https).
- info text: scapy enriched info strings (SNI/DNS/HTTP/ARP summaries) vs
  tshark native info; TLS Application Data info text is tshark-only.
- filterApplied: tshark echoes the display-filter string, scapy stamps
  "scapy"; the dispatcher adds "source" on top.
- No checksum validation on either side.
- No conversation completeness; relative seq/ack only when the stream's
  SYN was captured (tshark detail view).
- `analysis=` filters (issue #43) are COMPUTED frame-set filters: one
  shared Python detector over the parsed packet list produces matching
  1-based frame numbers, and BOTH engines apply that exact set (tshark via
  an explicit frame.number clause, scapy via the precomputed set), so
  parity holds by construction. On the synthetic analysis fixture the
  detector's retransmission set equals tshark's own
  `tcp.analysis.retransmission` oracle for classic cases (exact and
  partial payload duplicates, SYN/SYN-ACK/FIN retransmissions) and
  excludes zero-length duplicate ACKs, out-of-order gap fills and
  keep-alive probes. Accepted deltas vs tshark's heuristics: only
  `retransmissions` is exposed (other tcp.analysis flags — duplicate ACK,
  zero window, lost segment, keep-alive — are oracle-only), and tshark's
  ACK-timing classifications (fast/spurious retransmission) plus its
  no-SYN wrap-around/reverse-direction quirks are not mirrored — our
  detector is purely sequence-range overlap per stream direction.
- `new_hosts_window_s=` (issue #91) uses the same computed frame-set
  machinery: one shared Python first-seen detector over the parsed packet
  list, applied identically by both engines (tshark frame.number clause,
  scapy precomputed set); computed filters AND together (intersection).
- No TCP window-scaling factor.
Anything NOT in this list must pass parity or fail loudly.

Stream numbering: scapy numbers canonical endpoint tuples by first
appearance, tshark uses tcp.stream. The stream=s parity cases rely on the
two schemes agreeing, which is verified up front by
test_stream_numbering_identical_across_engines (engine-local frame->stream
maps must be equal); if they ever diverge, that test and the stream cases
fail loudly instead of comparing misaligned ids.

Positive controls: every search/stream/port case carries the exact frame
set the fixture guarantees, so a both-empty result can never count as
parity. The bogus-input cases assert the api-contract rule the other way
round: bogus port / bogus IP must match NOTHING on BOTH engines (never
degrade to "no filter").
"""

from decimal import Decimal

import pytest
from scapy.all import ARP, IP, TCP, UDP, Ether, IPv6, wrpcap
from scapy.layers.dns import DNS, DNSQR

from src.services.packet_source import filter_packets, get_filter_endpoints
from src.services.parser import parse_pcap
from src.services.tshark import check_tshark_available
from src.services.tshark import filter_packets as tshark_filter
from tests.conftest import require_fixture_pcap

# Availability probed ONCE per module import (check_tshark_available spawns
# `tshark --version`, ~0.2s each) — same idiom as test_packet_search.py /
# test_tcp_flag_filters.py. The scapy-side contract test always runs; every
# tshark-dependent test skips via this flag (in CI the release gate now
# installs tshark, so the matrix runs for real there).
_TSHARK_AVAILABLE = check_tshark_available()

# ── synthetic parity PCAP (deterministic, built once per test module) ────

SNI_HOST = b"parity-host.example"
HTTP_HOST = b"http-host.example"

# TLS Application Data record: content type 23, version 3.3, length 0x0069
# = 105, followed by exactly 105 bytes. The filler never contains 0x00, so
# the 5-byte pattern occurs exactly once in the whole capture (frame 5).
_TLS_APP_RECORD = b"\x17\x03\x03\x00\x69" + bytes((i % 251) + 1 for i in range(105))


def _client_hello(host: bytes) -> bytes:
    """Handcrafted TLS 1.2 ClientHello with an SNI extension.

    Raw bytes instead of scapy TLS objects: scapy fills the handshake
    random/session-id with fresh randomness on every build, which would
    make the capture (and the hex-search expectations) nondeterministic.
    """
    entry = b"\x00" + len(host).to_bytes(2, "big") + host  # host_name entry
    name_list = len(entry).to_bytes(2, "big") + entry
    ext = b"\x00\x00" + len(name_list).to_bytes(2, "big") + name_list  # SNI ext
    body = (
        b"\x03\x03"             # client version TLS 1.2
        + bytes(32)             # random (zeros — deterministic)
        + b"\x00"               # session id length 0
        + b"\x00\x02\xc0\x2f"   # one cipher suite
        + b"\x01\x00"           # compression methods: null
        + len(ext).to_bytes(2, "big") + ext
    )
    hs = b"\x01" + len(body).to_bytes(3, "big") + body  # handshake: ClientHello
    return b"\x16\x03\x01" + len(hs).to_bytes(2, "big") + hs  # TLS record


_CLIENT_HELLO = _client_hello(SNI_HOST)


def _frame_time(k: int) -> float:
    """Timestamp of frame k (1-based): base + (k-1) * 0.1 s, exact decimal.

    Decimal arithmetic keeps microsecond precision exact through the
    wrpcap write; tshark and scapy both parse the same decimal string to
    the same double, so timestamp parity is exact equality.
    """
    return float(Decimal("1700000000.0") + Decimal("0.1") * (k - 1))


def _tcp(src, dst, sport, dport, flags, payload=b"", seq=1000, ack=1001):
    pkt = Ether() / IP(src=src, dst=dst) / TCP(
        sport=sport, dport=dport, flags=flags, seq=seq, ack=ack
    )
    if payload:
        pkt = pkt / payload
    return pkt


def _build_parity_packets() -> list:
    """The 20-frame parity capture (frame numbers are the list order).

    Frames 1-5   stream 0: 10.10.0.1:50000 <-> 10.10.0.2:443 (TLS)
    Frames 6-12  stream 1: 10.10.0.3:51000 <-> 172.16.5.4:8080 (HTTP,
                 one endpoint outside 10.10.0.0/24)
    Frames 13-15 stream 2: 10.10.0.5:52000 -> 172.16.5.6:22 (SYN refused
                 by RST / RST+ACK)
    Frames 16-17 DNS query/response, 18 plain UDP between external hosts,
    frames 19-20 ARP request/reply on the local subnet.
    """
    pkts = [
        _tcp("10.10.0.1", "10.10.0.2", 50000, 443, "S", seq=1000, ack=0),
        _tcp("10.10.0.2", "10.10.0.1", 443, 50000, "SA", seq=3000, ack=1001),
        _tcp("10.10.0.1", "10.10.0.2", 50000, 443, "A", seq=1001, ack=3001),
        _tcp("10.10.0.1", "10.10.0.2", 50000, 443, "PA",
             payload=_CLIENT_HELLO, seq=1001, ack=3001),
        _tcp("10.10.0.2", "10.10.0.1", 443, 50000, "PA",
             payload=_TLS_APP_RECORD, seq=3001, ack=1001 + len(_CLIENT_HELLO)),
        _tcp("10.10.0.3", "172.16.5.4", 51000, 8080, "S", seq=2000, ack=0),
        _tcp("172.16.5.4", "10.10.0.3", 8080, 51000, "SA", seq=4000, ack=2001),
        _tcp("10.10.0.3", "172.16.5.4", 51000, 8080, "PA",
             payload=b"GET /index.html HTTP/1.1\r\nHost: " + HTTP_HOST + b"\r\n\r\n",
             seq=2001, ack=4001),
        _tcp("172.16.5.4", "10.10.0.3", 8080, 51000, "A", seq=4001, ack=2054),
        _tcp("172.16.5.4", "10.10.0.3", 8080, 51000, "PA",
             payload=b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n",
             seq=4001, ack=2054),
        _tcp("10.10.0.3", "172.16.5.4", 51000, 8080, "FA", seq=2054, ack=4045),
        _tcp("172.16.5.4", "10.10.0.3", 8080, 51000, "FA", seq=4045, ack=2055),
        _tcp("10.10.0.5", "172.16.5.6", 52000, 22, "S", seq=5000, ack=0),
        _tcp("172.16.5.6", "10.10.0.5", 22, 52000, "R", seq=6000, ack=5001),
        _tcp("172.16.5.6", "10.10.0.5", 22, 52000, "RA", seq=6001, ack=5001),
        Ether() / IP(src="10.10.0.1", dst="172.16.5.7") / UDP(sport=40000, dport=53)
        / DNS(qr=0, qd=DNSQR(qname=b"parity.example", qtype=1)),
        Ether() / IP(src="172.16.5.7", dst="10.10.0.1") / UDP(sport=53, dport=40000)
        / DNS(qr=1, qd=DNSQR(qname=b"parity.example", qtype=1)),
        Ether() / IP(src="172.16.5.8", dst="172.16.5.9") / UDP(sport=9999, dport=9999)
        / b"netvisor-udp-probe",
        Ether(src="aa:bb:cc:dd:ee:01", dst="ff:ff:ff:ff:ff:ff")
        / ARP(op=1, psrc="10.10.0.1", pdst="10.10.0.9", hwsrc="aa:bb:cc:dd:ee:01"),
        Ether(src="aa:bb:cc:dd:ee:ff", dst="aa:bb:cc:dd:ee:01")
        / ARP(op=2, psrc="10.10.0.9", pdst="10.10.0.1",
              hwsrc="aa:bb:cc:dd:ee:ff", hwdst="aa:bb:cc:dd:ee:01"),
    ]
    for k, pkt in enumerate(pkts, start=1):
        pkt.time = _frame_time(k)
    return pkts


@pytest.fixture(scope="module")
def parity_pcap(tmp_path_factory):
    """Synthetic parity capture, generated into tmp (never committed)."""
    directory = tmp_path_factory.mktemp("parity")
    path = directory / "parity_matrix.pcap"
    wrpcap(str(path), _build_parity_packets())
    return path


# ── the parity matrix ────────────────────────────────────────────────────
# (case id, dispatcher filter params, exact expected frame set).
# Expected sets are the positive controls: they pin what the fixture
# guarantees so a both-empty (or accidentally-all) result cannot pass.

_ALL = frozenset(range(1, 21))

CASES: list[tuple[str, dict, frozenset[int]]] = [
    ("no_filter", {}, _ALL),
    ("protocol_tcp", {"protocol": "tcp"}, frozenset(range(1, 16))),
    ("protocol_udp", {"protocol": "udp"}, frozenset((16, 17, 18))),
    ("protocol_dns", {"protocol": "dns"}, frozenset((16, 17))),
    ("protocol_arp", {"protocol": "arp"}, frozenset((19, 20))),
    ("protocol_multi", {"protocol": "tcp,udp"}, frozenset(range(1, 19))),
    # Port-label filters (issue #82): both engines match the parser's port
    # table, NOT wire dissection — every TCP frame on the port counts
    # (SYN/ACK/ACK handshake frames included).
    ("protocol_https", {"protocol": "https"}, frozenset((1, 2, 3, 4, 5))),
    ("protocol_http", {"protocol": "http"}, frozenset(range(6, 13))),
    ("protocol_ssh", {"protocol": "ssh"}, frozenset((13, 14, 15))),
    ("protocol_exclude_tcp", {"protocol_exclude": "tcp"}, frozenset((16, 17, 18, 19, 20))),
    ("protocol_exclude_arp_udp", {"protocol_exclude": "arp,udp"}, frozenset(range(1, 16))),
    ("protocol_exclude_https", {"protocol_exclude": "https"}, frozenset(range(6, 21))),
    ("port_443", {"port": "443"}, frozenset((1, 2, 3, 4, 5))),
    ("port_53", {"port": "53"}, frozenset((16, 17))),
    ("port_multi", {"port": "443, 8080"}, frozenset(range(1, 13))),
    ("src_port_8080", {"src_port": "8080"}, frozenset((7, 9, 10, 12))),
    ("dst_port_8080", {"dst_port": "8080"}, frozenset((6, 8, 11))),
    ("src_ip_exact", {"src_ip": "10.10.0.1"}, frozenset((1, 3, 4, 16, 19))),
    ("dst_ip_exact", {"dst_ip": "10.10.0.1"}, frozenset((2, 5, 17, 20))),
    ("ip_prefix", {"ip": "172.16.5."}, frozenset(range(6, 19))),
    ("ip_octet", {"ip": "4"}, frozenset(range(6, 13))),
    ("ip_dir_src", {"ip": "10.10.0.1", "ip_direction": "src"}, frozenset((1, 3, 4, 16, 19))),
    ("ip_dir_dst", {"ip": "10.10.0.1", "ip_direction": "dst"}, frozenset((2, 5, 17, 20))),
    ("subnet_local", {"subnet": "10.10.0.0/24", "subnet_scope": "local"},
     frozenset(range(1, 18)) | frozenset((19, 20))),
    ("subnet_external", {"subnet": "10.10.0.0/24", "subnet_scope": "external"},
     frozenset(range(6, 19))),
    ("stream_0", {"stream": 0}, frozenset((1, 2, 3, 4, 5))),
    ("stream_1", {"stream": 1}, frozenset(range(6, 13))),
    ("stream_2", {"stream": 2}, frozenset((13, 14, 15))),
    ("syn_only", {"syn_only": True}, frozenset((1, 6, 13))),
    ("rst_only", {"rst_only": True}, frozenset((14, 15))),
    ("flags_ack", {"flags": "ack"}, frozenset((2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 15))),
    ("flags_syn_ack", {"flags": "syn,ack"}, frozenset((2, 7))),
    ("flags_fin_ack", {"flags": "fin,ack"}, frozenset((11, 12))),
    ("flags_rst_ack", {"flags": "rst,ack"}, frozenset((15,))),
    ("flags_psh", {"flags": "psh"}, frozenset((4, 5, 8, 10))),
    ("search_sni", {"search": "parity-host.example"}, frozenset((4,))),
    ("search_host", {"search": "http-host.example"}, frozenset((8,))),
    ("search_udp", {"search": "netvisor-udp-probe"}, frozenset((18,))),
    ("search_dns_qname", {"search": "parity.example"}, frozenset((16, 17))),
    ("search_port_text", {"search": "443"}, frozenset((1, 2, 3, 4, 5))),
    ("search_hex_colon", {"search": "17:03:03:00:69"}, frozenset((5,))),
    ("search_hex_0x", {"search": "0x1703030069"}, frozenset((5,))),
    ("time_window", {"time_from": _frame_time(7), "time_to": _frame_time(10)},
     frozenset((7, 8, 9, 10))),
    ("time_to_only", {"time_to": _frame_time(1)}, frozenset((1,))),
    ("time_from_only", {"time_from": _frame_time(11)}, frozenset(range(11, 21))),
    ("time_and_port", {"port": "443", "time_from": _frame_time(2),
                       "time_to": _frame_time(4)}, frozenset((2, 3, 4))),
    # Bogus-input contract: must match NOTHING on both engines (never
    # degrade to "no filter") — see api-contract.md bogus-input rules.
    ("bogus_port_range", {"port": "99999"}, frozenset()),
    ("bogus_port_text", {"port": "abc"}, frozenset()),
    ("bogus_src_ip", {"src_ip": "bogus"}, frozenset()),
    ("bogus_ip_octets", {"ip": "300.12.1.1"}, frozenset()),
    # Issue #82 review notes: a label the parser never assigns (tls) and a
    # label with no member frames in this fixture (other) must both match
    # NOTHING on both engines (no tshark filter error either).
    ("protocol_unknown_label", {"protocol": "tls"}, frozenset()),
    ("protocol_other_empty", {"protocol": "other"}, frozenset()),
    # Issue #43 negative control on the diverse baseline capture: it has no
    # retransmissions, so the analysis filter matches nothing on both engines.
    ("analysis_retransmissions_none", {"analysis": "retransmissions"}, frozenset()),
    ("analysis_empty_no_filter", {"analysis": ""}, _ALL),
]

_CASE_IDS = [case[0] for case in CASES]

# Stable row-identity keys (protocol/info/filterApplied/source are the
# documented intentional divergences — see module docstring).
_IDENTITY_KEYS = ("timestamp", "srcIp", "dstIp", "srcPort", "dstPort", "length")


def _row_identity(result: dict) -> dict[int, tuple]:
    """packetIndex -> stable identity tuple for one engine result."""
    return {
        row["packetIndex"]: tuple(row[key] for key in _IDENTITY_KEYS)
        for row in result["packets"]
    }


def _run_engine(pcap_path, params: dict, mode: str, monkeypatch) -> dict:
    """Run the production dispatcher with one engine pinned via env.

    packet_source.get_mode() re-reads NETVISOR_PACKET_SOURCE on every call,
    so this exercises the exact production dispatch path (env -> engine),
    including the dispatcher's own result stamping.
    """
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", mode)
    return filter_packets(pcap_path, page_size=1000, **params)


def _run_endpoints(pcap_path, params: dict, mode: str, monkeypatch) -> dict:
    """Same dispatcher pinning for /packets/endpoints."""
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", mode)
    return get_filter_endpoints(pcap_path, **params)


# ── scapy side: always runs (no tshark needed) ───────────────────────────

@pytest.mark.parametrize("case", CASES, ids=_CASE_IDS)
def test_scapy_contract_on_parity_pcap(case, parity_pcap, monkeypatch):
    """Fixture contract, scapy engine only: every matrix case must return
    exactly its designed frame set (positive controls + bogus-input
    emptiness). Fails loudly if the fixture degenerates even without
    tshark installed."""
    case_id, params, expected = case
    result = _run_engine(parity_pcap, params, "scapy", monkeypatch)
    indices = {row["packetIndex"] for row in result["packets"]}
    assert result["total"] == len(indices), f"total/rows mismatch for {case_id}"
    assert indices == expected, (
        f"scapy fixture contract broken for {case_id}: "
        f"got {sorted(indices)}, expected {sorted(expected)}"
    )


# ── both engines through the dispatcher (skipped without tshark) ─────────

@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
@pytest.mark.parametrize("case", CASES, ids=_CASE_IDS)
def test_engine_parity_matrix(case, parity_pcap, monkeypatch):
    """tshark and scapy must agree on total AND row identity for every
    matrix case, run through the production dispatcher with the same
    filter params. Row identity covers packetIndex, timestamp, srcIp,
    dstIp, srcPort, dstPort, length — the documented intentional
    divergences (protocol/info/filterApplied/source) are excluded."""
    case_id, params, expected = case
    tshark_result = _run_engine(parity_pcap, params, "tshark", monkeypatch)
    scapy_result = _run_engine(parity_pcap, params, "scapy", monkeypatch)

    assert tshark_result["total"] == scapy_result["total"] == len(expected), (
        f"total parity broken for {case_id}: "
        f"tshark={tshark_result['total']} scapy={scapy_result['total']} "
        f"expected={len(expected)}"
    )
    tshark_rows = _row_identity(tshark_result)
    scapy_rows = _row_identity(scapy_result)
    assert tshark_rows == scapy_rows, f"row identity diverges for {case_id}"


@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
def test_stream_numbering_identical_across_engines(parity_pcap, monkeypatch):
    """Validate the stream-parity precondition: scapy numbers canonical
    endpoint tuples by first appearance, tshark uses tcp.stream — the
    stream=s cases in the matrix compare engine results against each
    other, which is only meaningful when both numbering schemes produce
    the same frame->stream map. If they ever diverge, this test (and the
    stream cases) fail loudly instead of comparing misaligned ids."""
    tshark_map = _stream_map(_run_engine(parity_pcap, {}, "tshark", monkeypatch))
    scapy_map = _stream_map(_run_engine(parity_pcap, {}, "scapy", monkeypatch))
    assert tshark_map == scapy_map, (
        "tshark tcp.stream and scapy stream numbering diverge: "
        f"tshark={sorted(tshark_map.items())} scapy={sorted(scapy_map.items())}"
    )
    # The fixture design: exactly three TCP streams, 15 TCP frames mapped.
    assert set(tshark_map.values()) == {0, 1, 2}
    assert len(tshark_map) == 15


def _stream_map(result: dict) -> dict[int, int]:
    """frame number -> stream id for the rows that carry one."""
    return {
        row["packetIndex"]: row["stream"]
        for row in result["packets"]
        if row["stream"] is not None
    }


# ── analysis= filter fixture (issue #43): real retransmissions ───────────


def _build_analysis_packets() -> list:
    """21-frame capture with designed TCP retransmission cases.

    Frames 1-14  stream 0: 10.20.0.1:50000 <-> 10.20.0.2:80 — handshake,
                 payload, exact retransmission (5), partial overlap (7),
                 duplicate pure ACK (9, zero length), out-of-order gap fill
                 (10 ahead, 11 fills without overlap), keep-alive probe
                 (12, 1 byte at seq == highest end - 1), FIN (13) and FIN
                 retransmission (14).
    Frames 15-21 stream 1: 10.20.0.3:50001 <-> 10.20.0.4:9000 — SYN
                 retransmission (16), SYN-ACK retransmission (18), payload
                 retransmission (21).
    Retransmission frames: {5, 7, 14, 16, 18, 21}. Both streams include
    their SYN handshake so tshark's tcp.analysis.retransmission oracle
    agrees with the shared detector (pinned by the oracle test below).
    """
    pkts = [
        _tcp("10.20.0.1", "10.20.0.2", 50000, 80, "S", seq=1000, ack=0),
        _tcp("10.20.0.2", "10.20.0.1", 80, 50000, "SA", seq=5000, ack=1001),
        _tcp("10.20.0.1", "10.20.0.2", 50000, 80, "A", seq=1001, ack=5001),
        _tcp("10.20.0.1", "10.20.0.2", 50000, 80, "PA", payload=b"hello-world",
             seq=1001, ack=5001),
        _tcp("10.20.0.1", "10.20.0.2", 50000, 80, "PA", payload=b"hello-world",
             seq=1001, ack=5001),
        _tcp("10.20.0.2", "10.20.0.1", 80, 50000, "A", seq=5001, ack=1012),
        _tcp("10.20.0.1", "10.20.0.2", 50000, 80, "PA", payload=b"world-again",
             seq=1007, ack=5001),
        _tcp("10.20.0.2", "10.20.0.1", 80, 50000, "A", seq=5001, ack=1018),
        _tcp("10.20.0.2", "10.20.0.1", 80, 50000, "A", seq=5001, ack=1018),
        _tcp("10.20.0.1", "10.20.0.2", 50000, 80, "PA", payload=b"GAPFILL010",
             seq=1028, ack=5001),
        _tcp("10.20.0.1", "10.20.0.2", 50000, 80, "PA", payload=b"gapfill-10",
             seq=1018, ack=5001),
        _tcp("10.20.0.1", "10.20.0.2", 50000, 80, "A", payload=b"K",
             seq=1037, ack=5001),
        _tcp("10.20.0.1", "10.20.0.2", 50000, 80, "FA", seq=1038, ack=5011),
        _tcp("10.20.0.1", "10.20.0.2", 50000, 80, "FA", seq=1038, ack=5011),
        _tcp("10.20.0.3", "10.20.0.4", 50001, 9000, "S", seq=2000, ack=0),
        _tcp("10.20.0.3", "10.20.0.4", 50001, 9000, "S", seq=2000, ack=0),
        _tcp("10.20.0.4", "10.20.0.3", 9000, 50001, "SA", seq=6000, ack=2001),
        _tcp("10.20.0.4", "10.20.0.3", 9000, 50001, "SA", seq=6000, ack=2001),
        _tcp("10.20.0.3", "10.20.0.4", 50001, 9000, "A", seq=2001, ack=6001),
        _tcp("10.20.0.3", "10.20.0.4", 50001, 9000, "PA", payload=b"DATA",
             seq=2001, ack=6001),
        _tcp("10.20.0.3", "10.20.0.4", 50001, 9000, "PA", payload=b"DATA",
             seq=2001, ack=6001),
    ]
    for k, pkt in enumerate(pkts, start=1):
        pkt.time = _frame_time(k)
    return pkts


@pytest.fixture(scope="module")
def analysis_pcap(tmp_path_factory):
    """Synthetic capture with real retransmission cases (issue #43)."""
    directory = tmp_path_factory.mktemp("analysis")
    path = directory / "analysis_matrix.pcap"
    wrpcap(str(path), _build_analysis_packets())
    return path


_ALL_ANALYSIS = frozenset(range(1, 22))
_RETRANS_FRAMES = frozenset((5, 7, 14, 16, 18, 21))
ANALYSIS_CASES: list[tuple[str, dict, frozenset[int]]] = [
    ("analysis_retransmissions", {"analysis": "retransmissions"}, _RETRANS_FRAMES),
    ("analysis_retransmissions_case_ws", {
        "analysis": " RETRANSMISSIONS , retransmissions ",
    }, _RETRANS_FRAMES),
    ("analysis_empty_no_filter", {"analysis": ""}, _ALL_ANALYSIS),
    ("analysis_and_port_80", {"analysis": "retransmissions", "port": "80"},
     frozenset((5, 7, 14))),
    ("analysis_and_stream_1", {"analysis": "retransmissions", "stream": 1},
     frozenset((16, 18, 21))),
    ("analysis_and_flags_syn_ack",
     {"analysis": "retransmissions", "flags": "syn,ack"}, frozenset((18,))),
    # Issue #91: computed filters AND together (intersection). W=1.0 keeps
    # frames 1-11 (10.20.0.1/.2 first seen at t=0) and 15-21 (10.20.0.3/.4
    # first seen at t=1.4), so retransmissions ∩ window = {5,7,16,18,21}
    # (frame 14 at t=1.3 is outside the window).
    ("analysis_and_new_hosts_window_1",
     {"analysis": "retransmissions", "new_hosts_window_s": 1.0},
     frozenset((5, 7, 16, 18, 21))),
]

_ANALYSIS_CASE_IDS = [case[0] for case in ANALYSIS_CASES]


@pytest.mark.parametrize("case", ANALYSIS_CASES, ids=_ANALYSIS_CASE_IDS)
def test_scapy_contract_on_analysis_pcap(case, analysis_pcap, monkeypatch):
    """Fixture contract for the retransmission cases, scapy engine only."""
    case_id, params, expected = case
    result = _run_engine(analysis_pcap, params, "scapy", monkeypatch)
    indices = {row["packetIndex"] for row in result["packets"]}
    assert result["total"] == len(indices), f"total/rows mismatch for {case_id}"
    assert indices == expected, (
        f"scapy analysis contract broken for {case_id}: "
        f"got {sorted(indices)}, expected {sorted(expected)}"
    )


@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
@pytest.mark.parametrize("case", ANALYSIS_CASES, ids=_ANALYSIS_CASE_IDS)
def test_engine_parity_analysis_matrix(case, analysis_pcap, monkeypatch):
    """Both engines must agree on total and row identity for every
    analysis= case on the retransmission fixture."""
    case_id, params, expected = case
    tshark_result = _run_engine(analysis_pcap, params, "tshark", monkeypatch)
    scapy_result = _run_engine(analysis_pcap, params, "scapy", monkeypatch)
    assert tshark_result["total"] == scapy_result["total"] == len(expected), (
        f"total parity broken for {case_id}: "
        f"tshark={tshark_result['total']} scapy={scapy_result['total']} "
        f"expected={len(expected)}"
    )
    assert _row_identity(tshark_result) == _row_identity(scapy_result), (
        f"row identity diverges for {case_id}"
    )


@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
def test_tshark_analysis_oracle_matches_shared_detector(analysis_pcap, monkeypatch):
    """tshark's tcp.analysis.retransmission is the oracle for the shared
    detector on this well-formed fixture. tshark's heuristics for the two
    ambiguous edge cases differ across versions/platforms: the partial
    overlap (frame 7) and the out-of-order gap fill (frame 11) — some
    tshark builds flag 7 as retransmission and 11 as out-of-order, others
    flag 11 as retransmission instead. Everything else must agree exactly,
    and BOTH engines must return the shared detector set."""
    oracle = tshark_filter(
        analysis_pcap, display_filter="tcp.analysis.retransmission"
    )
    oracle_frames = {row["packetIndex"] for row in oracle["packets"]}
    # Unambiguous retransmissions always agree.
    assert frozenset((5, 14, 16, 18, 21)) <= oracle_frames
    # Only the version-dependent edge frames may differ from the shared set.
    assert oracle_frames ^ _RETRANS_FRAMES <= frozenset((7, 11))

    tshark_result = _run_engine(
        analysis_pcap, {"analysis": "retransmissions"}, "tshark", monkeypatch
    )
    scapy_result = _run_engine(
        analysis_pcap, {"analysis": "retransmissions"}, "scapy", monkeypatch
    )
    assert {row["packetIndex"] for row in tshark_result["packets"]} == _RETRANS_FRAMES
    assert {row["packetIndex"] for row in scapy_result["packets"]} == _RETRANS_FRAMES

    # The oracle classifies the excluded edge cases under OTHER flags,
    # proving the fixture exercises those branches and they are not
    # retransmissions: keep-alive probe (12), duplicate ACK (9), and the
    # out-of-order gap fill (11 — flagged as out_of_order or retransmission
    # depending on tshark version).
    keepalive = tshark_filter(analysis_pcap, display_filter="tcp.analysis.keep_alive")
    assert 12 not in oracle_frames
    assert 12 in {row["packetIndex"] for row in keepalive["packets"]}
    dup = tshark_filter(analysis_pcap, display_filter="tcp.analysis.duplicate_ack")
    assert 9 in {row["packetIndex"] for row in dup["packets"]}
    ooo = tshark_filter(analysis_pcap, display_filter="tcp.analysis.out_of_order")
    ooo_frames = {row["packetIndex"] for row in ooo["packets"]}
    assert 11 in (ooo_frames | oracle_frames)
    assert 11 not in _RETRANS_FRAMES


@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
def test_engine_parity_analysis_endpoints(analysis_pcap, monkeypatch):
    """/packets/endpoints must reflect the analysis-filtered frame set
    identically on both engines (count and endpoint IPs)."""
    tshark_result = _run_endpoints(
        analysis_pcap, {"analysis": "retransmissions"}, "tshark", monkeypatch
    )
    scapy_result = _run_endpoints(
        analysis_pcap, {"analysis": "retransmissions"}, "scapy", monkeypatch
    )
    assert tshark_result["packetCount"] == scapy_result["packetCount"] == 6
    assert tshark_result["ips"] == scapy_result["ips"] == [
        "10.20.0.1", "10.20.0.2", "10.20.0.3", "10.20.0.4"
    ]


# ── new-hosts window fixture (issue #91): late joiners + window cases ────


def _build_new_hosts_packets() -> list:
    """16-frame capture with designed new-hosts window cases.

    Times are exact binary fractions (base + whole/half seconds), so window
    boundaries compare exactly. Hosts and their first-seen timestamps:
      10.30.0.1 / 10.30.0.2  t=0.0   (frames 1-4, 8-10)
      10.30.0.3 / 10.30.0.4  t=3.0   (frames 5-7, late joiners)
      10.30.0.5              t=5.5   (frame 8: destination-only first)
      10.30.0.6 / 10.30.0.7  t=9.0   (frames 11-12: ARP protocol addrs)
      2001:db8::1/::2        t=13.0  (frames 13-14: IPv6)
      10.30.0.8 / 255.255.255.255 t=17.0 (frame 15: broadcast endpoint)
      10.30.0.9 / 239.0.0.1  t=20.0  (frame 16: multicast endpoint)
    W=2.0 matches frames {1,2,3,5,6,7,8,9,11,13,15,16}: frame 3 sits exactly
    on the W=2 boundary (delta 2.0, inclusive), frame 4 is past it; frame 10
    and 12 and 14 contain only hosts older than 2s.
    W=0.5 matches frames {1,5,8,9,11,13,15,16}: frame 9 sits exactly on the
    0.5s boundary; frame 2 (delta 1.0) is past it.
    """
    pkts = [
        _tcp("10.30.0.1", "10.30.0.2", 40000, 80, "S", seq=1000, ack=0),
        _tcp("10.30.0.2", "10.30.0.1", 80, 40000, "SA", seq=5000, ack=1001),
        _tcp("10.30.0.1", "10.30.0.2", 40000, 80, "PA", payload=b"hello",
             seq=1001, ack=5001),
        _tcp("10.30.0.1", "10.30.0.2", 40000, 80, "A", seq=1006, ack=5001),
        Ether() / IP(src="10.30.0.3", dst="10.30.0.4")
        / UDP(sport=5353, dport=53) / b"dns-probe",
        Ether() / IP(src="10.30.0.4", dst="10.30.0.3")
        / UDP(sport=53, dport=5353) / b"dns-resp",
        Ether() / IP(src="10.30.0.3", dst="10.30.0.4")
        / UDP(sport=5353, dport=53) / b"dns-probe-2",
        _tcp("10.30.0.1", "10.30.0.5", 40000, 80, "S", seq=10000, ack=0),
        _tcp("10.30.0.5", "10.30.0.1", 80, 40000, "SA", seq=3000, ack=10001),
        _tcp("10.30.0.5", "10.30.0.1", 80, 40000, "PA", payload=b"resp",
             seq=3001, ack=10001),
        Ether(src="aa:bb:cc:dd:ee:06", dst="ff:ff:ff:ff:ff:ff")
        / ARP(op=1, psrc="10.30.0.6", pdst="10.30.0.7",
              hwsrc="aa:bb:cc:dd:ee:06"),
        Ether(src="aa:bb:cc:dd:ee:07", dst="aa:bb:cc:dd:ee:06")
        / ARP(op=2, psrc="10.30.0.7", pdst="10.30.0.6",
              hwsrc="aa:bb:cc:dd:ee:07", hwdst="aa:bb:cc:dd:ee:06"),
        Ether() / IPv6(src="2001:db8::1", dst="2001:db8::2")
        / TCP(sport=50000, dport=9000, flags="S", seq=100, ack=0),
        Ether() / IPv6(src="2001:db8::2", dst="2001:db8::1")
        / TCP(sport=9000, dport=50000, flags="SA", seq=200, ack=101),
        Ether() / IP(src="10.30.0.8", dst="255.255.255.255")
        / UDP(sport=67, dport=68) / b"dhcp-like",
        Ether() / IP(src="10.30.0.9", dst="239.0.0.1")
        / UDP(sport=5353, dport=5353) / b"mdns-like",
    ]
    offsets = [0.0, 1.0, 2.0, 2.5, 3.0, 4.0, 5.0, 5.5,
               6.0, 8.0, 9.0, 12.5, 13.0, 16.0, 17.0, 20.0]
    for pkt, offset in zip(pkts, offsets, strict=True):
        pkt.time = float(Decimal("1700000000.0") + Decimal(str(offset)))
    return pkts


@pytest.fixture(scope="module")
def new_hosts_pcap(tmp_path_factory):
    """Synthetic capture with late joiners + window boundary cases (#91)."""
    directory = tmp_path_factory.mktemp("new_hosts")
    path = directory / "new_hosts_matrix.pcap"
    wrpcap(str(path), _build_new_hosts_packets())
    return path


_ALL_NEW_HOSTS = frozenset(range(1, 17))
_NEW_W2_FRAMES = frozenset((1, 2, 3, 5, 6, 7, 8, 9, 11, 13, 15, 16))
_NEW_W05_FRAMES = frozenset((1, 5, 8, 9, 11, 13, 15, 16))
NEW_HOSTS_CASES: list[tuple[str, dict, frozenset[int]]] = [
    ("new_hosts_window_2", {"new_hosts_window_s": 2.0}, _NEW_W2_FRAMES),
    ("new_hosts_window_half", {"new_hosts_window_s": 0.5}, _NEW_W05_FRAMES),
    ("new_hosts_window_empty_no_filter", {"new_hosts_window_s": ""}, _ALL_NEW_HOSTS),
    ("new_hosts_and_port_80", {"new_hosts_window_s": 2.0, "port": "80"},
     frozenset((1, 2, 3, 8, 9))),
    ("new_hosts_and_flags_syn_ack",
     {"new_hosts_window_s": 2.0, "flags": "syn,ack"}, frozenset((2, 9))),
    ("new_hosts_and_stream_0",
     {"new_hosts_window_s": 2.0, "stream": 0}, frozenset((1, 2, 3))),
    ("new_hosts_and_stream_1",
     {"new_hosts_window_s": 2.0, "stream": 1}, frozenset((8, 9))),
    ("new_hosts_and_arp_ip",
     {"new_hosts_window_s": 2.0, "ip": "10.30.0.6"}, frozenset((11,))),
]

_NEW_HOSTS_CASE_IDS = [case[0] for case in NEW_HOSTS_CASES]


@pytest.mark.parametrize("case", NEW_HOSTS_CASES, ids=_NEW_HOSTS_CASE_IDS)
def test_scapy_contract_on_new_hosts_pcap(case, new_hosts_pcap, monkeypatch):
    """Fixture contract for the new-hosts window cases, scapy engine only."""
    case_id, params, expected = case
    result = _run_engine(new_hosts_pcap, params, "scapy", monkeypatch)
    indices = {row["packetIndex"] for row in result["packets"]}
    assert result["total"] == len(indices), f"total/rows mismatch for {case_id}"
    assert indices == expected, (
        f"scapy new-hosts contract broken for {case_id}: "
        f"got {sorted(indices)}, expected {sorted(expected)}"
    )


@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
@pytest.mark.parametrize("case", NEW_HOSTS_CASES, ids=_NEW_HOSTS_CASE_IDS)
def test_engine_parity_new_hosts_matrix(case, new_hosts_pcap, monkeypatch):
    """Both engines must agree on total and row identity for every
    new_hosts_window_s case (including IPv6/ARP/broadcast frames)."""
    case_id, params, expected = case
    tshark_result = _run_engine(new_hosts_pcap, params, "tshark", monkeypatch)
    scapy_result = _run_engine(new_hosts_pcap, params, "scapy", monkeypatch)
    assert tshark_result["total"] == scapy_result["total"] == len(expected), (
        f"total parity broken for {case_id}: "
        f"tshark={tshark_result['total']} scapy={scapy_result['total']} "
        f"expected={len(expected)}"
    )
    assert _row_identity(tshark_result) == _row_identity(scapy_result), (
        f"row identity diverges for {case_id}"
    )


@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
def test_engine_parity_new_hosts_endpoints(new_hosts_pcap, monkeypatch):
    """/packets/endpoints must reflect the window-filtered frame set
    identically on both engines (count and endpoint IPs, IPv6 included)."""
    tshark_result = _run_endpoints(
        new_hosts_pcap, {"new_hosts_window_s": 2.0}, "tshark", monkeypatch
    )
    scapy_result = _run_endpoints(
        new_hosts_pcap, {"new_hosts_window_s": 2.0}, "scapy", monkeypatch
    )
    expected_ips = sorted([
        "10.30.0.1", "10.30.0.2", "10.30.0.3", "10.30.0.4", "10.30.0.5",
        "10.30.0.6", "10.30.0.7", "10.30.0.8", "10.30.0.9",
        "239.0.0.1", "255.255.255.255",
        "2001:db8::1", "2001:db8::2",
    ])
    assert tshark_result["packetCount"] == scapy_result["packetCount"] == 12
    assert tshark_result["ips"] == scapy_result["ips"] == expected_ips

    tshark_combo = _run_endpoints(
        new_hosts_pcap, {"new_hosts_window_s": 2.0, "port": "80"},
        "tshark", monkeypatch,
    )
    scapy_combo = _run_endpoints(
        new_hosts_pcap, {"new_hosts_window_s": 2.0, "port": "80"},
        "scapy", monkeypatch,
    )
    assert tshark_combo["packetCount"] == scapy_combo["packetCount"] == 5
    assert tshark_combo["ips"] == scapy_combo["ips"] == [
        "10.30.0.1", "10.30.0.2", "10.30.0.5"
    ]


# ── real-fixture extras (fixture-dependent: skip in CI, value on dev) ────

@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
def test_engine_parity_on_real_fixture(monkeypatch):
    """Dispatcher parity on the REAL capture (test_drop.pcapng) for params
    the synthetic matrix cannot exercise as richly (octet IP on real
    hosts, the capture's own TLS bytes, its real time window). Fixture-
    dependent: require_fixture_pcap skips in CI where fixtures are
    gitignored — the synthetic matrix above is the CI-covered core."""
    pcap = require_fixture_pcap()
    packets = parse_pcap(pcap)
    lo = min(p.timestamp for p in packets)
    hi = max(p.timestamp for p in packets)
    quarter = (hi - lo) * 0.25
    must_hit_cases = [
        {"port": "8009"},
        {"src_ip": "192.168.1."},
        {"ip": "107"},
        {"subnet": "192.168.1.0/24", "subnet_scope": "local"},
        {"flags": "fin"},
        {"time_from": lo + quarter, "time_to": hi - quarter},
        {"search": "17:03:03:00:69"},  # the fixture's TLS app-data bytes
        {"new_hosts_window_s": 1.0},  # first frame always matches
    ]
    bogus_cases = [
        {"port": "99999"},
        {"src_ip": "bogus"},
    ]
    for params in must_hit_cases:
        tshark_result = _run_engine(pcap, params, "tshark", monkeypatch)
        scapy_result = _run_engine(pcap, params, "scapy", monkeypatch)
        assert tshark_result["total"] == scapy_result["total"], params
        assert tshark_result["total"] > 0, f"positive control failed for {params}"
        assert _row_identity(tshark_result) == _row_identity(scapy_result), params
    for params in bogus_cases:
        tshark_result = _run_engine(pcap, params, "tshark", monkeypatch)
        scapy_result = _run_engine(pcap, params, "scapy", monkeypatch)
        assert tshark_result["total"] == 0, f"bogus input must match nothing: {params}"
        assert scapy_result["total"] == 0, f"bogus input must match nothing: {params}"
