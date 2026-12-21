"""TCP analysis filter tests (issue #43 slice A): `analysis=retransmissions`.

Covers: the shared parse_analysis_filter classifier (case-insensitive,
order-insensitive, deduplicated, unknown name -> 400), the shared
detector semantics (exact/partial retransmissions, SYN/SYN-ACK/FIN,
zero-length duplicate ACKs, keep-alive probes, out-of-order gap fills,
32-bit wrap-around, reverse direction, capture without SYN, IPv6),
tshark display-filter frame-number composition, both routes accepting
the param, endpoints honoring it, invalid-name 400s, and live two-engine
parity on a crafted capture. The main parity matrix + tshark oracle live
in tests/test_packet_parity.py.
"""

import uuid
from pathlib import Path

import pytest
from scapy.all import IP, TCP, UDP, Ether, IPv6, wrpcap

from src.config import settings
from src.db.models import Session as SessionModel
from src.services.packet_source import filter_packets, get_filter_endpoints
from src.services.parser import parse_pcap
from src.services.tcp_analysis import (
    detect_retransmission_frames,
    match_analysis_frames,
    parse_analysis_filter,
)
from src.services.tshark import build_display_filter, check_tshark_available
from src.services.tshark import filter_packets as tshark_filter
from src.services.tshark import get_filter_endpoints as tshark_endpoints
from tests.conftest import require_fixture_pcap

_TSHARK_AVAILABLE = check_tshark_available()


@pytest.fixture(autouse=True)
def scapy_mode(monkeypatch):
    """Pin the packet source to scapy for deterministic engine coverage."""
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", "scapy")


def _tcp(src, dst, sport, dport, flags, seq, ack, payload=b"", v6=False):
    ip = IPv6(src=src, dst=dst) if v6 else IP(src=src, dst=dst)
    pkt = Ether() / ip / TCP(sport=sport, dport=dport, flags=flags, seq=seq, ack=ack)
    if payload:
        pkt = pkt / payload
    return pkt


def _write(tmp_path, name, pkts) -> Path:
    path = tmp_path / name
    wrpcap(str(path), pkts)
    return path


def _detect(path: Path) -> set[int]:
    return detect_retransmission_frames(parse_pcap(path))


def _idx(result: dict) -> set[int]:
    return {row["packetIndex"] for row in result["packets"]}


# ── shared classifier ────────────────────────────────────────────────────


class TestParseAnalysisFilter:
    def test_valid_value(self):
        assert parse_analysis_filter("retransmissions") == ["retransmissions"]

    def test_case_order_whitespace_dedup(self):
        assert parse_analysis_filter(" RETRANSMISSIONS , retransmissions ") == [
            "retransmissions"
        ]

    def test_empty_means_no_filter(self):
        assert parse_analysis_filter(None) == []
        assert parse_analysis_filter("") == []
        assert parse_analysis_filter("   ") == []

    def test_unknown_raises_with_valid_values(self):
        with pytest.raises(ValueError) as exc:
            parse_analysis_filter("bogus")
        message = str(exc.value)
        assert "bogus" in message
        assert "retransmissions" in message

    def test_match_analysis_frames_empty_inputs(self):
        # Empty name list (no filter) and empty packet list both yield no frames.
        assert match_analysis_frames([], []) == set()
        assert match_analysis_frames([], ["retransmissions"]) == set()


# ── detector semantics ───────────────────────────────────────────────────


class TestDetector:
    def test_clean_stream_has_no_retransmissions(self, tmp_path):
        path = _write(tmp_path, "clean.pcap", [
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "S", 1000, 0),
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "SA", 5000, 1001),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "A", 1001, 5001),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1001, 5001, b"hello"),
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "A", 5001, 1006),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1006, 5001, b"world"),
        ])
        assert _detect(path) == set()

    def test_exact_payload_retransmission(self, tmp_path):
        path = _write(tmp_path, "exact.pcap", [
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "S", 1000, 0),
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "SA", 5000, 1001),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1001, 5001, b"DATA"),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1001, 5001, b"DATA"),
        ])
        assert _detect(path) == {4}

    def test_partial_overlap_is_retransmission(self, tmp_path):
        path = _write(tmp_path, "partial.pcap", [
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "S", 1000, 0),
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "SA", 5000, 1001),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1001, 5001, b"A" * 20),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1011, 5001, b"B" * 20),
        ])
        assert _detect(path) == {4}

    def test_syn_and_synack_retransmissions(self, tmp_path):
        path = _write(tmp_path, "syns.pcap", [
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "S", 1000, 0),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "S", 1000, 0),
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "SA", 5000, 1001),
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "SA", 5000, 1001),
        ])
        assert _detect(path) == {2, 4}

    def test_fin_retransmission(self, tmp_path):
        path = _write(tmp_path, "fin.pcap", [
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "S", 1000, 0),
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "SA", 5000, 1001),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1001, 5001, b"x"),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "FA", 1002, 5001),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "FA", 1002, 5001),
        ])
        assert _detect(path) == {5}

    def test_zero_length_segments_not_retransmissions(self, tmp_path):
        path = _write(tmp_path, "acks.pcap", [
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "S", 1000, 0),
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "SA", 5000, 1001),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "A", 1001, 5001),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "A", 1001, 5001),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "R", 1001, 5001),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "R", 1001, 5001),
        ])
        assert _detect(path) == set()

    def test_keepalive_probe_excluded(self, tmp_path):
        path = _write(tmp_path, "keepalive.pcap", [
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "S", 500, 0),
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "SA", 900, 501),
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 501, 901, b"abcdefghij"),
            # 1-byte keep-alive probe at seq == highest end - 1 (511 - 1 = 510)
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "A", 510, 901, b"j"),
        ])
        assert _detect(path) == set()

    def test_out_of_order_gap_fill_not_retransmission(self, tmp_path):
        path = _write(tmp_path, "ooo.pcap", [
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1001, 1, b"a" * 10),
            # ahead of a gap (unseen range, no overlap)
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1031, 1, b"b" * 10),
            # fills the gap without overlapping seen data
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1011, 1, b"c" * 10),
            # second copy of the gap-filler IS a retransmission
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 1011, 1, b"c" * 10),
        ])
        assert _detect(path) == {4}

    def test_wraparound_sequence_space(self, tmp_path):
        path = _write(tmp_path, "wrap.pcap", [
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 0xFFFFFFF0, 1,
                 b"0123456789ABCDEF"),
            # exact duplicate spanning the 32-bit wrap
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 0xFFFFFFF0, 1,
                 b"0123456789ABCDEF"),
            # seq 0xFFFFFFF8 wraps across the 32-bit boundary and overlaps
            # the previously seen tail
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 0xFFFFFFF8, 1,
                 b"0123456789ABCDEF"),
        ])
        assert _detect(path) == {2, 3}

    def test_directions_and_conversations_independent(self, tmp_path):
        path = _write(tmp_path, "dirs.pcap", [
            _tcp("10.0.1.1", "10.0.1.2", 40000, 80, "PA", 500, 1, b"abcdefghij"),
            # reverse direction with the same seq range — independent
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "PA", 500, 510, b"abcdefghij"),
            # different conversation (different IPs) with the same seq range
            _tcp("10.0.1.3", "10.0.1.4", 40000, 80, "PA", 500, 1, b"abcdefghij"),
            # duplicate only in the reverse direction
            _tcp("10.0.1.2", "10.0.1.1", 80, 40000, "PA", 500, 510, b"abcdefghij"),
        ])
        assert _detect(path) == {4}

    def test_capture_without_syn(self, tmp_path):
        path = _write(tmp_path, "nosyn.pcap", [
            _tcp("10.0.5.1", "10.0.5.2", 41000, 9000, "PA", 777777, 888888, b"midstream"),
            _tcp("10.0.5.1", "10.0.5.2", 41000, 9000, "PA", 777777, 888888, b"midstream"),
        ])
        assert _detect(path) == {2}

    def test_ipv6_stream(self, tmp_path):
        path = _write(tmp_path, "v6.pcap", [
            _tcp("2001:db8::1", "2001:db8::2", 50000, 9000, "S", 100, 0, v6=True),
            _tcp("2001:db8::2", "2001:db8::1", 9000, 50000, "SA", 200, 101, v6=True),
            _tcp("2001:db8::1", "2001:db8::2", 50000, 9000, "PA", 101, 201, b"hello", v6=True),
            _tcp("2001:db8::1", "2001:db8::2", 50000, 9000, "PA", 101, 201, b"hello", v6=True),
        ])
        assert _detect(path) == {4}

    def test_non_tcp_packets_ignored(self, tmp_path):
        path = _write(tmp_path, "nontcp.pcap", [
            Ether() / IP(src="10.0.9.1", dst="10.0.9.2") / UDP(sport=53, dport=53) / b"x",
            Ether() / IP(src="10.0.9.1", dst="10.0.9.2") / UDP(sport=53, dport=53) / b"x",
        ])
        assert _detect(path) == set()


# ── dispatcher / engine integration ──────────────────────────────────────


@pytest.fixture()
def retrans_pcap(tmp_path) -> Path:
    pkts = [
        _tcp("10.0.2.1", "10.0.2.2", 42000, 80, "S", 1000, 0),
        _tcp("10.0.2.2", "10.0.2.1", 80, 42000, "SA", 5000, 1001),
        _tcp("10.0.2.1", "10.0.2.2", 42000, 80, "A", 1001, 5001),
        _tcp("10.0.2.1", "10.0.2.2", 42000, 80, "PA", 1001, 5001, b"payload-data"),
        _tcp("10.0.2.1", "10.0.2.2", 42000, 80, "PA", 1001, 5001, b"payload-data"),
    ]
    return _write(tmp_path, "retrans_probe.pcap", pkts)


def test_scapy_dispatcher_filters_retransmissions(retrans_pcap):
    result = filter_packets(retrans_pcap, analysis="retransmissions")
    assert _idx(result) == {5}
    assert result["total"] == 1


def test_scapy_dispatcher_empty_analysis_no_filter(retrans_pcap):
    assert _idx(filter_packets(retrans_pcap, analysis="")) == {1, 2, 3, 4, 5}


def test_scapy_dispatcher_analysis_ands_with_other_filters(retrans_pcap):
    # matching port + analysis -> the retransmission remains
    assert _idx(filter_packets(retrans_pcap, analysis="retransmissions", port="80")) == {5}
    # non-matching port drops the retransmission too (AND, not OR)
    assert _idx(filter_packets(retrans_pcap, analysis="retransmissions", port="443")) == set()


def test_tshark_clause_frame_numbers():
    assert build_display_filter(frame_numbers={7, 3}) == (
        "(frame.number==3||frame.number==7)"
    )
    assert build_display_filter(frame_numbers=set()) == "(frame.number==0)"
    assert build_display_filter(frame_numbers={1}, port="443") == (
        "(tcp.port==443||udp.port==443)&&(frame.number==1)"
    )
    # None (analysis filter not requested) adds no clause
    assert build_display_filter(frame_numbers=None) == ""


# ── routes accept the analysis param ─────────────────────────────────────


@pytest.fixture()
def analysis_session(db, user, retrans_pcap):
    """Session row + crafted retransmission PCAP."""
    u, _ = user
    session_id = f"test-analysis-{uuid.uuid4().hex[:8]}"
    stored = Path(settings.pcap_dir) / f"{session_id}.pcap"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(retrans_pcap.read_bytes())
    s = SessionModel(
        id=session_id,
        user_id=u.id,
        filename="retrans_probe.pcap",
        pcap_path=str(stored),
        topology_json_path="",
        total_packets=5,
        total_bytes=stored.stat().st_size,
        unique_hosts=2,
        duration_sec=0.0,
    )
    db.add(s)
    db.commit()
    return s


class TestRouteAnalysisParams:
    def test_packets_route_filters_retransmissions(self, client, analysis_session):
        resp = client.get(
            f"/api/sessions/{analysis_session.id}/packets?analysis=retransmissions"
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert [r["packetIndex"] for r in data["packets"]] == [5]

    def test_packets_route_empty_analysis_no_filter(self, client, analysis_session):
        resp = client.get(f"/api/sessions/{analysis_session.id}/packets?analysis=")
        assert resp.status_code == 200
        assert resp.json()["total"] == 5

    def test_packets_route_invalid_analysis_400(self, client, analysis_session):
        resp = client.get(f"/api/sessions/{analysis_session.id}/packets?analysis=bogus")
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert "bogus" in detail
        assert "retransmissions" in detail

    def test_packets_route_analysis_ands_with_filters(self, client, analysis_session):
        ok = client.get(
            f"/api/sessions/{analysis_session.id}/packets"
            "?analysis=retransmissions&port=80"
        )
        assert ok.status_code == 200
        assert ok.json()["total"] == 1
        none = client.get(
            f"/api/sessions/{analysis_session.id}/packets"
            "?analysis=retransmissions&port=443"
        )
        assert none.status_code == 200
        assert none.json()["total"] == 0

    def test_endpoints_route_honors_analysis(self, client, analysis_session):
        resp = client.get(
            f"/api/sessions/{analysis_session.id}/packets/endpoints"
            "?analysis=retransmissions"
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["packetCount"] == 1
        assert data["ips"] == ["10.0.2.1", "10.0.2.2"]

    def test_endpoints_route_invalid_analysis_400(self, client, analysis_session):
        resp = client.get(
            f"/api/sessions/{analysis_session.id}/packets/endpoints?analysis=bogus"
        )
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert "bogus" in detail
        assert "Valid values" in detail

    def test_fixture_pcap_has_no_retransmissions(self):
        """Sanity: the shared real fixture is clean for this detector."""
        pcap = require_fixture_pcap()
        result = filter_packets(pcap, analysis="retransmissions")
        assert result["total"] == 0


# ── live two-engine parity on the crafted capture (skipped without tshark) ──


@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
def test_engine_parity_analysis_filter(retrans_pcap, monkeypatch):
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", "scapy")
    t = filter_packets(retrans_pcap, analysis="retransmissions")
    t_eps = get_filter_endpoints(retrans_pcap, analysis="retransmissions")
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", "tshark")
    th = filter_packets(retrans_pcap, analysis="retransmissions")
    th_eps = get_filter_endpoints(retrans_pcap, analysis="retransmissions")
    assert th["total"] == t["total"] == 1
    assert _idx(th) == _idx(t) == {5}
    assert th_eps["packetCount"] == t_eps["packetCount"] == 1
    assert th_eps["ips"] == t_eps["ips"] == ["10.0.2.1", "10.0.2.2"]
    # Direct tshark service receives the computed frame-number clause.
    df = build_display_filter(frame_numbers={5})
    assert _idx(tshark_filter(retrans_pcap, display_filter=df)) == {5}
    assert tshark_endpoints(retrans_pcap, df)["ips"] == ["10.0.2.1", "10.0.2.2"]
