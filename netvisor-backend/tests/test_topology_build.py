"""Unit tests for topology graph construction (build_topology) over
SYNTHETIC packets — no PCAP fixtures required (CI-safe).

build_topology is otherwise only exercised through integration paths
(upload needs a real capture file; the finalize tests compare
build_topology output against build_topology output). These tests pin
the aggregation semantics directly: node/edge aggregation, edge
direction normalization, the self-traffic edge skip, protocol stats,
duration and the JSON cache round-trip.
"""

import uuid

from src.services.parser import RawPacket
from src.services.topology import build_topology, load_topology

# 1764800000 epoch seconds = 2025-12-03T22:13:20+00:00 (pinned literal).
_T0 = 1764800000.0
_T0_ISO = "2025-12-03T22:13:20+00:00"


def _pkt(
    index: int,
    src: str,
    dst: str,
    protocol: str = "TCP",
    length: int = 100,
    timestamp: float = _T0,
) -> RawPacket:
    return RawPacket(
        index=index,
        timestamp=timestamp,
        src_ip=src,
        dst_ip=dst,
        protocol=protocol,
        length=length,
    )


def _nodes(topology):
    return {node.data.id: node.data for node in topology.elements.nodes}


def _edges(topology):
    return {edge.data.id: edge.data for edge in topology.elements.edges}


class TestBuildTopology:
    def test_empty_packets_zero_stats_and_json_cache_written(self):
        session_id = f"topo-empty-{uuid.uuid4().hex[:8]}"
        topo = build_topology([], session_id, filename="empty.pcap")
        assert topo.elements.nodes == []
        assert topo.elements.edges == []
        assert topo.stats.totalPackets == 0
        assert topo.stats.uniqueHosts == 0
        assert topo.stats.duration == 0.0
        assert topo.sessionId == session_id
        assert topo.filename == "empty.pcap"
        # The JSON cache file is written even for the empty capture.
        cached = load_topology(session_id)
        assert cached.filename == "empty.pcap"
        assert cached.elements.nodes == []

    def test_edge_direction_normalized_and_self_traffic_skipped(self):
        session_id = f"topo-edges-{uuid.uuid4().hex[:8]}"
        packets = [
            _pkt(0, "10.0.0.2", "10.0.0.1", length=120),
            _pkt(1, "10.0.0.1", "10.0.0.2", length=80),
            _pkt(2, "10.0.0.1", "10.0.0.1", length=60),  # self-traffic
        ]
        topo = build_topology(packets, session_id)
        nodes = _nodes(topo)
        assert set(nodes) == {"10.0.0.1", "10.0.0.2"}
        # Self-traffic still counts toward the node's own counters — the
        # packet increments BOTH its src and dst endpoints, so the
        # self-traffic packet is counted twice for 10.0.0.1.
        assert nodes["10.0.0.1"].totalPackets == 4
        assert nodes["10.0.0.1"].totalBytes == 120 + 80 + 60 + 60
        assert nodes["10.0.0.2"].totalPackets == 2
        assert nodes["10.0.0.2"].totalBytes == 200
        # ...but produces no self-loop edge, and the A<->B pair is ONE
        # edge normalized smaller-IP-first.
        edges = _edges(topo)
        assert list(edges) == ["10.0.0.1-10.0.0.2"]
        edge = edges["10.0.0.1-10.0.0.2"]
        assert edge.source == "10.0.0.1"
        assert edge.target == "10.0.0.2"
        assert edge.totalPackets == 2
        assert edge.totalBytes == 200
        assert edge.protocols == ["TCP"]

    def test_stats_protocols_duration_and_host_count(self):
        session_id = f"topo-stats-{uuid.uuid4().hex[:8]}"
        packets = [
            _pkt(0, "10.0.0.1", "10.0.0.2", protocol="TCP", length=100),
            _pkt(
                1,
                "10.0.0.2",
                "10.0.0.3",
                protocol="UDP",
                length=200,
                timestamp=_T0 + 2.5,
            ),
            _pkt(
                2,
                "10.0.0.1",
                "10.0.0.3",
                protocol="TCP",
                length=50,
                timestamp=_T0 + 5.0,
            ),
        ]
        topo = build_topology(packets, session_id)
        stats = topo.stats
        assert stats.totalPackets == 3
        assert stats.totalBytes == 350
        assert stats.uniqueHosts == 3
        # Protocol counts sorted by descending packet count.
        assert list(stats.protocols.items()) == [("TCP", 2), ("UDP", 1)]
        assert stats.duration == 5.0
        assert stats.startTime == _T0_ISO
        assert stats.endTime == "2025-12-03T22:13:25+00:00"

    def test_node_protocols_merged_and_edge_ids_sorted_pair(self):
        """One host seen with several protocols carries the sorted protocol
        set (no duplicates), and both endpoints of every edge aggregate
        their per-direction packets into the single normalized edge."""
        session_id = f"topo-proto-{uuid.uuid4().hex[:8]}"
        packets = [
            _pkt(0, "10.0.0.1", "10.0.0.2", protocol="TCP", length=10),
            _pkt(1, "10.0.0.1", "10.0.0.2", protocol="UDP", length=10),
            _pkt(2, "10.0.0.1", "10.0.0.2", protocol="TCP", length=10),
            _pkt(3, "10.0.0.2", "10.0.0.1", protocol="ICMP", length=10),
        ]
        topo = build_topology(packets, session_id)
        node = _nodes(topo)["10.0.0.1"]
        assert node.protocols == ["ICMP", "TCP", "UDP"]  # sorted, unique
        assert node.totalPackets == 4
        edge = _edges(topo)["10.0.0.1-10.0.0.2"]
        assert edge.protocols == ["ICMP", "TCP", "UDP"]
        assert edge.weight == 4

    def test_json_cache_roundtrip_preserves_graph(self):
        session_id = f"topo-cache-{uuid.uuid4().hex[:8]}"
        packets = [
            _pkt(0, "192.168.1.10", "192.168.1.1", protocol="TCP", length=512),
            _pkt(1, "192.168.1.1", "192.168.1.10", protocol="TCP", length=128),
        ]
        build_topology(packets, session_id, filename="synthetic.pcap")
        cached = load_topology(session_id, filename="renamed.pcap")
        assert cached.filename == "renamed.pcap"  # caller override wins
        assert len(cached.elements.nodes) == 2
        assert len(cached.elements.edges) == 1
        edge = cached.elements.edges[0].data
        assert edge.source == "192.168.1.1"
        assert edge.target == "192.168.1.10"
        assert edge.totalPackets == 2
