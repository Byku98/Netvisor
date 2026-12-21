"""New-hosts window filter tests (issue #91): `new_hosts_window_s`.

Covers the shared parse_new_hosts_window validator, the first-seen map and
window matching semantics (late joiners mid-capture, inclusive `<= W`
boundary, destination-only hosts, ARP protocol addresses, broadcast and
multicast endpoints, IPv6, captures starting mid-conversation, repeated
packets from the same new host, packets whose endpoints are all older than
the window), dispatcher behavior (absent/empty = no filter, AND
composition), both routes (filtering, endpoints, invalid values -> 400),
and live two-engine parity on crafted captures. The parity matrix cases
for the new-hosts fixture live in tests/test_packet_parity.py.
"""

import uuid
from pathlib import Path

import pytest
from scapy.all import ARP, IP, TCP, UDP, Ether, IPv6, wrpcap

from src.config import settings
from src.db.models import Session as SessionModel
from src.services.new_hosts import (
    compute_first_seen,
    match_new_host_frames,
    parse_new_hosts_window,
)
from src.services.packet_source import filter_packets, get_filter_endpoints
from src.services.parser import parse_pcap
from src.services.tshark import check_tshark_available
from tests.conftest import require_fixture_pcap

_TSHARK_AVAILABLE = check_tshark_available()
_BASE = 1700000000.0


@pytest.fixture(autouse=True)
def scapy_mode(monkeypatch):
    """Pin the packet source to scapy for deterministic engine coverage."""
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", "scapy")


def _tcp(src, dst, sport, dport, flags, seq=1000, ack=0, payload=b"", v6=False):
    ip = IPv6(src=src, dst=dst) if v6 else IP(src=src, dst=dst)
    pkt = Ether() / ip / TCP(sport=sport, dport=dport, flags=flags, seq=seq, ack=ack)
    if payload:
        pkt = pkt / payload
    return pkt


def _udp(src, dst, sport, dport, payload=b"x"):
    return Ether() / IP(src=src, dst=dst) / UDP(sport=sport, dport=dport) / payload


def _write(tmp_path, name, frames) -> Path:
    """Write [(offset_seconds, packet), ...] with exact base+offset times."""
    pkts = []
    for offset, pkt in frames:
        pkt.time = _BASE + offset
        pkts.append(pkt)
    path = tmp_path / name
    wrpcap(str(path), pkts)
    return path


def _matched(path: Path, window: float) -> set[int]:
    return match_new_host_frames(parse_pcap(path), window)


def _idx(result: dict) -> set[int]:
    return {row["packetIndex"] for row in result["packets"]}


# ── shared validator ─────────────────────────────────────────────────────


class TestParseNewHostsWindow:
    def test_valid_values(self):
        assert parse_new_hosts_window("30") == 30.0
        assert parse_new_hosts_window(" 2.5 ") == 2.5
        assert parse_new_hosts_window("0.25") == 0.25
        assert parse_new_hosts_window(30) == 30.0
        assert parse_new_hosts_window(1.5) == 1.5

    def test_absent_or_empty_means_no_filter(self):
        assert parse_new_hosts_window(None) is None
        assert parse_new_hosts_window("") is None
        assert parse_new_hosts_window("   ") is None

    @pytest.mark.parametrize(
        "value",
        ["0", "0.0", "-1", "-0.5", "abc", "nan", "inf", "-inf", "1e999",
         float("nan"), float("inf"), -5.0, 0],
    )
    def test_invalid_values_raise(self, value):
        with pytest.raises(ValueError) as exc:
            parse_new_hosts_window(value)
        assert "new_hosts_window_s" in str(exc.value)

    def test_bool_rejected(self):
        with pytest.raises(ValueError):
            parse_new_hosts_window(True)


# ── first-seen map + detector semantics ──────────────────────────────────


class TestNewHostsDetector:
    def test_first_seen_map_is_minimum_timestamp_per_endpoint(self, tmp_path):
        path = _write(tmp_path, "fs.pcap", [
            (0.0, _udp("10.0.1.1", "10.0.1.2", 1000, 2000)),
            (1.0, _udp("10.0.1.2", "10.0.1.3", 2000, 3000)),
            (2.0, _udp("10.0.1.1", "10.0.1.3", 1000, 3000)),
        ])
        first = compute_first_seen(parse_pcap(path))
        assert first["10.0.1.1"] == _BASE
        assert first["10.0.1.2"] == _BASE
        assert first["10.0.1.3"] == _BASE + 1.0

    def test_late_joiner_mid_capture(self, tmp_path):
        path = _write(tmp_path, "late.pcap", [
            (0.0, _udp("10.0.2.1", "10.0.2.2", 1000, 2000)),
            (1.0, _udp("10.0.2.2", "10.0.2.1", 2000, 1000)),
            (50.0, _udp("10.0.2.3", "10.0.2.4", 1000, 2000)),
            (51.0, _udp("10.0.2.4", "10.0.2.3", 2000, 1000)),
            (60.0, _udp("10.0.2.4", "10.0.2.3", 2000, 1000)),
        ])
        assert _matched(path, 5.0) == {1, 2, 3, 4}

    def test_window_boundary_inclusive(self, tmp_path):
        path = _write(tmp_path, "boundary.pcap", [
            (0.0, _udp("10.0.3.1", "10.0.3.2", 1000, 2000)),
            (5.0, _udp("10.0.3.1", "10.0.3.2", 1000, 2000)),
            (5.5, _udp("10.0.3.1", "10.0.3.2", 1000, 2000)),
        ])
        assert _matched(path, 5.0) == {1, 2}  # delta == W is included
        assert _matched(path, 5.5) == {1, 2, 3}
        assert _matched(path, 4.9) == {1}

    def test_host_appearing_only_as_destination(self, tmp_path):
        path = _write(tmp_path, "dst_only.pcap", [
            (0.0, _udp("10.0.4.1", "10.0.4.2", 1000, 2000)),
            (10.0, _udp("10.0.4.2", "10.0.4.9", 2000, 3000)),
            (11.5, _udp("10.0.4.2", "10.0.4.9", 2000, 3000)),
            (12.0, _udp("10.0.4.9", "10.0.4.2", 3000, 2000)),
        ])
        first = compute_first_seen(parse_pcap(path))
        assert first["10.0.4.9"] == _BASE + 10.0
        # Frame 2 matches because the destination-only host 10.0.4.9 is new.
        assert _matched(path, 1.0) == {1, 2}

    def test_arp_protocol_addresses_are_endpoints(self, tmp_path):
        path = _write(tmp_path, "arp.pcap", [
            (0.0, Ether(src="aa:bb:cc:dd:ee:01", dst="ff:ff:ff:ff:ff:ff")
             / ARP(op=1, psrc="10.0.5.5", pdst="10.0.5.7",
                   hwsrc="aa:bb:cc:dd:ee:01")),
            (3.0, _udp("10.0.5.5", "10.0.5.7", 1000, 2000)),
            (10.0, Ether(src="aa:bb:cc:dd:ee:07", dst="aa:bb:cc:dd:ee:01")
             / ARP(op=2, psrc="10.0.5.7", pdst="10.0.5.5",
                   hwsrc="aa:bb:cc:dd:ee:07", hwdst="aa:bb:cc:dd:ee:01")),
        ])
        first = compute_first_seen(parse_pcap(path))
        assert first["10.0.5.5"] == _BASE
        assert first["10.0.5.7"] == _BASE
        # Frame 2's hosts were first seen in the ARP frame at t=0.
        assert _matched(path, 2.0) == {1}
        assert _matched(path, 4.0) == {1, 2}

    def test_broadcast_and_multicast_endpoints_are_plain_hosts(self, tmp_path):
        path = _write(tmp_path, "bcast.pcap", [
            (0.0, _udp("10.0.6.1", "255.255.255.255", 67, 68)),
            (3.0, _udp("10.0.6.1", "255.255.255.255", 67, 68)),
            (10.0, _udp("10.0.6.2", "239.0.0.1", 5353, 5353)),
            (12.0, _udp("10.0.6.2", "239.0.0.1", 5353, 5353)),
        ])
        first = compute_first_seen(parse_pcap(path))
        assert first["255.255.255.255"] == _BASE
        assert first["239.0.0.1"] == _BASE + 10.0
        assert _matched(path, 1.0) == {1, 3}

    def test_ipv6_hosts(self, tmp_path):
        path = _write(tmp_path, "v6.pcap", [
            (0.0, _tcp("2001:db8::1", "2001:db8::2", 50000, 9000, "S", v6=True)),
            (1.0, _tcp("2001:db8::2", "2001:db8::1", 9000, 50000, "SA",
                       seq=200, ack=101, v6=True)),
            (5.0, _tcp("2001:db8::2", "2001:db8::1", 9000, 50000, "PA",
                       seq=201, ack=101, payload=b"data", v6=True)),
        ])
        first = compute_first_seen(parse_pcap(path))
        assert first["2001:db8::1"] == _BASE
        assert first["2001:db8::2"] == _BASE
        assert _matched(path, 2.0) == {1, 2}

    def test_capture_starting_mid_conversation(self, tmp_path):
        path = _write(tmp_path, "mid.pcap", [
            (0.0, _udp("10.0.7.1", "10.0.7.2", 1000, 2000)),
            (1.0, _udp("10.0.7.2", "10.0.7.1", 2000, 1000)),
            (2.0, _udp("10.0.7.1", "10.0.7.2", 1000, 2000)),
            (2.5, _udp("10.0.7.2", "10.0.7.1", 2000, 1000)),
        ])
        # Mid-conversation capture: every host is first-seen at its first
        # captured packet (t0 here), so the window counts from t0.
        first = compute_first_seen(parse_pcap(path))
        assert first["10.0.7.1"] == _BASE
        assert first["10.0.7.2"] == _BASE
        assert _matched(path, 2.0) == {1, 2, 3}

    def test_multiple_packets_from_same_new_host(self, tmp_path):
        path = _write(tmp_path, "multi.pcap", [
            (0.0, _udp("10.0.8.1", "10.0.8.2", 1000, 2000)),
            (0.5, _udp("10.0.8.1", "10.0.8.2", 1000, 2000)),
            (1.0, _udp("10.0.8.1", "10.0.8.2", 1000, 2000)),
            (4.0, _udp("10.0.8.1", "10.0.8.2", 1000, 2000)),
            (4.5, _udp("10.0.8.1", "10.0.8.2", 1000, 2000)),
        ])
        assert _matched(path, 2.0) == {1, 2, 3}

    def test_packets_of_old_hosts_excluded(self, tmp_path):
        path = _write(tmp_path, "old.pcap", [
            (0.0, _udp("10.0.9.1", "10.0.9.2", 1000, 2000)),
            (1.0, _udp("10.0.9.3", "10.0.9.4", 1000, 2000)),
            (3.0, _udp("10.0.9.1", "10.0.9.2", 1000, 2000)),
            (3.0, _udp("10.0.9.3", "10.0.9.4", 1000, 2000)),
        ])
        # Frame 3: both hosts 3.0s old (excluded); frame 4: hosts 2.0s old
        # (inclusive boundary, included).
        assert _matched(path, 2.0) == {1, 2, 4}

    def test_empty_packet_list(self):
        assert compute_first_seen([]) == {}
        assert match_new_host_frames([], 5.0) == set()


# ── dispatcher integration (scapy) ───────────────────────────────────────


@pytest.fixture()
def window_pcap(tmp_path) -> Path:
    """5-frame capture: A/B at t=0, late C/D at t=10, old A/B at t=20.

    A/B talk on TCP port 80 (stream 0), C/D on TCP port 443 (stream 1).
    """
    return _write(tmp_path, "window_probe.pcap", [
        (0.0, _tcp("10.0.10.1", "10.0.10.2", 40000, 80, "S", seq=1000, ack=0)),
        (1.0, _tcp("10.0.10.2", "10.0.10.1", 80, 40000, "SA", seq=5000, ack=1001)),
        (10.0, _tcp("10.0.10.3", "10.0.10.4", 50000, 443, "S", seq=2000, ack=0)),
        (11.0, _tcp("10.0.10.4", "10.0.10.3", 443, 50000, "SA", seq=6000, ack=2001)),
        (20.0, _tcp("10.0.10.1", "10.0.10.2", 40000, 80, "A", seq=1001, ack=5001)),
    ])


def test_dispatcher_absent_window_no_filter(window_pcap):
    result = filter_packets(window_pcap)
    assert result["total"] == 5
    assert _idx(result) == {1, 2, 3, 4, 5}


def test_dispatcher_empty_window_no_filter(window_pcap):
    result = filter_packets(window_pcap, new_hosts_window_s="")
    assert result["total"] == 5


def test_dispatcher_window_filters_late_joiners(window_pcap):
    result = filter_packets(window_pcap, new_hosts_window_s=2.0)
    assert result["total"] == 4
    assert _idx(result) == {1, 2, 3, 4}


def test_dispatcher_accepts_numeric_string(window_pcap):
    result = filter_packets(window_pcap, new_hosts_window_s="2")
    assert _idx(result) == {1, 2, 3, 4}


def test_dispatcher_window_ands_with_other_filters(window_pcap):
    assert _idx(filter_packets(
        window_pcap, new_hosts_window_s=2.0, port="80"
    )) == {1, 2}
    assert _idx(filter_packets(
        window_pcap, new_hosts_window_s=2.0, port="443"
    )) == {3, 4}
    # port 80 alone also includes the old frame 5 (no window filter)
    assert _idx(filter_packets(window_pcap, port="80")) == {1, 2, 5}
    assert _idx(filter_packets(
        window_pcap, new_hosts_window_s=2.0, stream=1
    )) == {3, 4}
    assert _idx(filter_packets(window_pcap, new_hosts_window_s=1.0)) == {
        1, 2, 3, 4
    }


@pytest.mark.parametrize("bad", [0, -1, "abc", float("nan")])
def test_dispatcher_invalid_window_raises(window_pcap, bad):
    with pytest.raises(ValueError):
        filter_packets(window_pcap, new_hosts_window_s=bad)


# ── routes: /packets and /packets/endpoints ──────────────────────────────


@pytest.fixture()
def new_hosts_session(db, user, window_pcap):
    """Session row + crafted new-hosts window PCAP."""
    u, _ = user
    session_id = f"test-newhosts-{uuid.uuid4().hex[:8]}"
    stored = Path(settings.pcap_dir) / f"{session_id}.pcap"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(window_pcap.read_bytes())
    s = SessionModel(
        id=session_id,
        user_id=u.id,
        filename="window_probe.pcap",
        pcap_path=str(stored),
        topology_json_path="",
        total_packets=5,
        total_bytes=stored.stat().st_size,
        unique_hosts=4,
        duration_sec=20.0,
    )
    db.add(s)
    db.commit()
    return s


class TestRouteNewHostsParams:
    def test_packets_route_filters_window(self, client, new_hosts_session):
        resp = client.get(
            f"/api/sessions/{new_hosts_session.id}/packets"
            "?new_hosts_window_s=2"
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 4
        assert [r["packetIndex"] for r in data["packets"]] == [1, 2, 3, 4]

    def test_packets_route_absent_window_no_filter(self, client, new_hosts_session):
        resp = client.get(f"/api/sessions/{new_hosts_session.id}/packets")
        assert resp.status_code == 200
        assert resp.json()["total"] == 5

    def test_packets_route_window_ands_with_filters(self, client, new_hosts_session):
        resp = client.get(
            f"/api/sessions/{new_hosts_session.id}/packets"
            "?new_hosts_window_s=2&port=80"
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 2
        assert [r["packetIndex"] for r in data["packets"]] == [1, 2]
        # stream 1 has frames 3 (t=10, delta 0) and 4 (t=11, delta 1.0):
        # the 0.5s window keeps only frame 3.
        narrow = client.get(
            f"/api/sessions/{new_hosts_session.id}/packets"
            "?new_hosts_window_s=0.5&stream=1"
        )
        assert narrow.status_code == 200
        assert [r["packetIndex"] for r in narrow.json()["packets"]] == [3]

    @pytest.mark.parametrize("bad", ["0", "-1", "-0.5", "abc", "nan", "inf", "1e999"])
    def test_packets_route_invalid_window_400(self, client, new_hosts_session, bad):
        resp = client.get(
            f"/api/sessions/{new_hosts_session.id}/packets"
            f"?new_hosts_window_s={bad}"
        )
        assert resp.status_code == 400
        assert "new_hosts_window_s" in resp.json()["detail"]

    @pytest.mark.parametrize("bad", ["0", "abc", "inf"])
    def test_endpoints_route_invalid_window_400(self, client, new_hosts_session, bad):
        resp = client.get(
            f"/api/sessions/{new_hosts_session.id}/packets/endpoints"
            f"?new_hosts_window_s={bad}"
        )
        assert resp.status_code == 400
        assert "new_hosts_window_s" in resp.json()["detail"]

    def test_endpoints_route_honors_window(self, client, new_hosts_session):
        resp = client.get(
            f"/api/sessions/{new_hosts_session.id}/packets/endpoints"
            "?new_hosts_window_s=2&port=80"
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["packetCount"] == 2
        assert data["ips"] == ["10.0.10.1", "10.0.10.2"]

    def test_fixture_pcap_window_returns_first_packet(self):
        """Sanity on the shared real fixture: the first frame's hosts are
        first-seen at their own timestamp, so a positive window matches."""
        pcap = require_fixture_pcap()
        result = filter_packets(pcap, new_hosts_window_s=0.5)
        assert result["total"] >= 1
        assert 1 in _idx(result)


# ── analysis= + new_hosts_window_s= composition ──────────────────────────


@pytest.fixture()
def combo_pcap(tmp_path) -> Path:
    """11-frame capture: stream 0 (A/B) with retransmission at frame 5,
    stream 1 (C/D, late joiners at t=10) with retransmission at frame 10,
    and frame 11 from the old A/B hosts at t=20 (not a retransmission)."""
    return _write(tmp_path, "combo_probe.pcap", [
        (0.0, _tcp("10.0.11.1", "10.0.11.2", 40000, 80, "S", seq=1000, ack=0)),
        (0.25, _tcp("10.0.11.2", "10.0.11.1", 80, 40000, "SA", seq=5000, ack=1001)),
        (0.5, _tcp("10.0.11.1", "10.0.11.2", 40000, 80, "A", seq=1001, ack=5001)),
        (0.75, _tcp("10.0.11.1", "10.0.11.2", 40000, 80, "PA",
                    seq=1001, ack=5001, payload=b"data")),
        (1.0, _tcp("10.0.11.1", "10.0.11.2", 40000, 80, "PA",
                   seq=1001, ack=5001, payload=b"data")),
        (10.0, _tcp("10.0.11.3", "10.0.11.4", 50000, 443, "S", seq=2000, ack=0)),
        (10.25, _tcp("10.0.11.4", "10.0.11.3", 443, 50000, "SA", seq=6000, ack=2001)),
        (10.5, _tcp("10.0.11.3", "10.0.11.4", 50000, 443, "A", seq=2001, ack=6001)),
        # payload > 1 byte: a 1-byte segment at highest-end - 1 would be a
        # keep-alive probe, not a retransmission (issue #43 rule)
        (10.75, _tcp("10.0.11.3", "10.0.11.4", 50000, 443, "PA",
                     seq=2001, ack=6001, payload=b"xy")),
        (11.0, _tcp("10.0.11.3", "10.0.11.4", 50000, 443, "PA",
                    seq=2001, ack=6001, payload=b"xy")),
        (20.0, _tcp("10.0.11.1", "10.0.11.2", 40000, 80, "PA",
                    seq=1010, ack=5001, payload=b"later")),
    ])


def test_combo_window_and_analysis_intersect(combo_pcap):
    assert _idx(filter_packets(combo_pcap, new_hosts_window_s=2.0)) == set(
        range(1, 11)
    )
    assert _idx(filter_packets(combo_pcap, analysis="retransmissions")) == {5, 10}
    assert _idx(filter_packets(
        combo_pcap, analysis="retransmissions", new_hosts_window_s=2.0
    )) == {5, 10}
    assert _idx(filter_packets(
        combo_pcap, new_hosts_window_s=0.5, stream=0
    )) == {1, 2, 3}


def test_combo_window_and_analysis_route(client, db, user, combo_pcap):
    u, _ = user
    session_id = f"test-combo-{uuid.uuid4().hex[:8]}"
    stored = Path(settings.pcap_dir) / f"{session_id}.pcap"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(combo_pcap.read_bytes())
    db.add(SessionModel(
        id=session_id,
        user_id=u.id,
        filename="combo_probe.pcap",
        pcap_path=str(stored),
        topology_json_path="",
        total_packets=11,
        total_bytes=stored.stat().st_size,
        unique_hosts=4,
        duration_sec=20.0,
    ))
    db.commit()

    resp = client.get(
        f"/api/sessions/{session_id}/packets"
        "?new_hosts_window_s=2&analysis=retransmissions"
    )
    assert resp.status_code == 200
    assert [r["packetIndex"] for r in resp.json()["packets"]] == [5, 10]
    eps = client.get(
        f"/api/sessions/{session_id}/packets/endpoints"
        "?new_hosts_window_s=2&analysis=retransmissions"
    )
    assert eps.status_code == 200
    assert eps.json()["packetCount"] == 2
    assert eps.json()["ips"] == [
        "10.0.11.1", "10.0.11.2", "10.0.11.3", "10.0.11.4"
    ]


# ── live two-engine parity on the crafted captures (skipped without tshark) ──


@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
@pytest.mark.parametrize("params", [
    {"new_hosts_window_s": 2.0},
    {"new_hosts_window_s": 1.0},
    {"new_hosts_window_s": 2.0, "port": "443"},
])
def test_engine_parity_new_hosts_filter(window_pcap, monkeypatch, params):
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", "scapy")
    s_rows = filter_packets(window_pcap, **params)
    s_eps = get_filter_endpoints(window_pcap, **params)
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", "tshark")
    t_rows = filter_packets(window_pcap, **params)
    t_eps = get_filter_endpoints(window_pcap, **params)
    assert t_rows["total"] == s_rows["total"] > 0
    assert _idx(t_rows) == _idx(s_rows)
    assert t_eps["packetCount"] == s_eps["packetCount"]
    assert t_eps["ips"] == s_eps["ips"]


@pytest.mark.skipif(not _TSHARK_AVAILABLE, reason="tshark not installed")
def test_engine_parity_new_hosts_and_analysis(combo_pcap, monkeypatch):
    params = {"new_hosts_window_s": 2.0, "analysis": "retransmissions"}
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", "scapy")
    s_rows = filter_packets(combo_pcap, **params)
    s_eps = get_filter_endpoints(combo_pcap, **params)
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", "tshark")
    t_rows = filter_packets(combo_pcap, **params)
    t_eps = get_filter_endpoints(combo_pcap, **params)
    assert t_rows["total"] == s_rows["total"] == 2
    assert _idx(t_rows) == _idx(s_rows) == {5, 10}
    assert t_eps["packetCount"] == s_eps["packetCount"] == 2
    assert t_eps["ips"] == s_eps["ips"] == [
        "10.0.11.1", "10.0.11.2", "10.0.11.3", "10.0.11.4"
    ]
