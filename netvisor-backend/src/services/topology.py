"""Build topology (nodes, edges, stats) from parsed packet data.

Saves topology as JSON file alongside the PCAP for fast loading.
"""

import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from src.config import settings
from src.schemas.topology import (
    CytoscapeEdge,
    CytoscapeElements,
    CytoscapeNode,
    HostnameEvidence,
    NetworkEdgeData,
    NetworkNodeData,
    SessionStats,
    TopologyResponse,
)
from src.services.device_classifier import profile_all
from src.services.hostnames import collect_hostnames
from src.services.parser import RawPacket


def node_extra_fields(
    ip: str, profiles: dict, hostnames: dict
) -> dict:
    """The M1/M2 node fields (vendor, confidence, hostname evidence) for
    one IP — shared by build_topology and the live mission merge so both
    engines serialize node extras identically."""
    profile = profiles.get(ip)
    extra: dict = {}
    extra["vendor"] = profile.vendor if profile else None
    extra["confidence"] = profile.confidence if profile else None
    entry = hostnames.get(ip)
    best = entry.best() if entry else None
    if best is not None:
        extra["hostname"] = best.name
        extra["hostnameConfidence"] = best.confidence
        extra["hostnameEvidence"] = [
            HostnameEvidence(
                name=e.name, source=e.source, confidence=e.confidence
            )
            for e in entry.ranked()
        ]
    else:
        extra["hostname"] = None
        extra["hostnameConfidence"] = None
        extra["hostnameEvidence"] = None
    return extra


def build_topology(
    packets: list[RawPacket], session_id: str, filename: str = ""
) -> TopologyResponse:
    """Aggregate raw packets into nodes, edges, and stats.

    Also saves the topology JSON to data/topology/{session_id}.json.

    Args:
        packets: Parsed packet headers from the PCAP.
        session_id: UUID of the session.
        filename: Original uploaded file's name (stored in the response/JSON).

    Returns:
        Full TopologyResponse matching frontend types.
    """
    if not packets:
        topology = TopologyResponse(
            sessionId=session_id,
            filename=filename,
            elements=CytoscapeElements(nodes=[], edges=[]),
            stats=SessionStats(
                totalPackets=0,
                totalBytes=0,
                uniqueHosts=0,
                protocols={},
                duration=0.0,
                startTime="",
                endTime="",
            ),
        )
        save_topology_json(topology, session_id)
        return topology

    # --- Aggregate per-node ---
    node_packets: dict[str, int] = defaultdict(int)
    node_bytes: dict[str, int] = defaultdict(int)
    node_protocols: dict[str, set[str]] = defaultdict(set)

    # --- Aggregate per-edge ---
    edge_data: dict[tuple[str, str], dict] = {}

    # --- Protocol stats ---
    protocol_counts: dict[str, int] = defaultdict(int)

    for pkt in packets:
        src = pkt.src_ip
        dst = pkt.dst_ip

        # Node stats
        node_packets[src] += 1
        node_bytes[src] += pkt.length
        node_protocols[src].add(pkt.protocol)

        node_packets[dst] += 1
        node_bytes[dst] += pkt.length
        node_protocols[dst].add(pkt.protocol)

        # Edge stats (normalize direction: smaller IP first)
        # Skip self-traffic (loopback / host talking to itself) — a self-loop
        # arrow renders terribly; the node's packet counts already show it.
        if src == dst:
            continue
        edge_tuple = (min(src, dst), max(src, dst))
        if edge_tuple not in edge_data:
            edge_data[edge_tuple] = {
                "packets": 0,
                "bytes": 0,
                "protocols": set(),
            }
        edge_data[edge_tuple]["packets"] += 1
        edge_data[edge_tuple]["bytes"] += pkt.length
        edge_data[edge_tuple]["protocols"].add(pkt.protocol)

        # Protocol counts
        protocol_counts[pkt.protocol] += 1

    # --- Classify devices using MAC OUI + header analysis (cached, one-pass) ---
    # Full-detail profiles (type + confidence + vendor) over the hostname
    # evidence collected from the same packets (issue #49 M1/M2).
    hostnames = collect_hostnames(packets)
    profiles = profile_all(packets, hostnames)

    # --- Build nodes ---
    all_ips = set(node_packets.keys())
    nodes: list[CytoscapeNode] = []
    for ip in sorted(all_ips):
        profile = profiles.get(ip)
        host_type = profile.device_type if profile else "unknown"
        nodes.append(
            CytoscapeNode(
                data=NetworkNodeData(
                    id=ip,
                    label=ip,
                    type=host_type,
                    totalPackets=node_packets[ip],
                    totalBytes=node_bytes[ip],
                    protocols=sorted(node_protocols[ip]),
                    **node_extra_fields(ip, profiles, hostnames),
                )
            )
        )

    # --- Build edges ---
    edges: list[CytoscapeEdge] = []
    for (src_ip, dst_ip), edata in edge_data.items():
        edge_id = f"{src_ip}-{dst_ip}"
        edges.append(
            CytoscapeEdge(
                data=NetworkEdgeData(
                    id=edge_id,
                    source=src_ip,
                    target=dst_ip,
                    weight=edata["packets"],
                    protocols=sorted(edata["protocols"]),
                    totalBytes=edata["bytes"],
                    totalPackets=edata["packets"],
                )
            )
        )

    # --- Build stats ---
    timestamps = [pkt.timestamp for pkt in packets]
    duration = max(timestamps) - min(timestamps) if len(timestamps) > 1 else 0.0
    start_dt = datetime.fromtimestamp(min(timestamps), tz=UTC)
    end_dt = datetime.fromtimestamp(max(timestamps), tz=UTC)

    stats = SessionStats(
        totalPackets=len(packets),
        totalBytes=sum(p.length for p in packets),
        uniqueHosts=len(all_ips),
        protocols=dict(sorted(protocol_counts.items(), key=lambda x: -x[1])),
        duration=round(duration, 3),
        startTime=start_dt.isoformat(),
        endTime=end_dt.isoformat(),
    )

    topology = TopologyResponse(
        sessionId=session_id,
        filename=filename,
        elements=CytoscapeElements(nodes=nodes, edges=edges),
        stats=stats,
    )

    save_topology_json(topology, session_id)
    return topology


def save_topology_json(topology: TopologyResponse, session_id: str) -> Path:
    """Save topology as JSON file to disk. Returns the file path.

    Public so non-upload pipelines that already hold a built TopologyResponse
    (the mission finalize streaming path, capture_lifecycle) persist the
    exact same cache file format build_topology writes."""
    topo_path = settings.topology_dir / f"{session_id}.json"
    with open(topo_path, "w", encoding="utf-8") as f:
        json.dump(topology.model_dump(), f, indent=2)
    return topo_path


def load_topology(session_id: str, filename: str | None = None) -> TopologyResponse:
    """Load topology from saved JSON file.

    Args:
        session_id: UUID of the session.
        filename: Optional override for the original uploaded file's name.
            Callers with DB access pass the `sessions` row's filename here;
            legacy JSON files without a stored filename fall back to "".

    Returns:
        TopologyResponse loaded from the JSON file.

    Raises:
        FileNotFoundError: If the topology JSON file doesn't exist.
    """
    topo_path = settings.topology_dir / f"{session_id}.json"
    if not topo_path.exists():
        raise FileNotFoundError(f"Topology file not found: {topo_path}")

    with open(topo_path, encoding="utf-8") as f:
        data = json.load(f)

    if filename is not None:
        data["filename"] = filename

    # Strip self-edges from older cached topologies (pre-fix sessions) so
    # loopback/self-traffic never renders as an ugly loop arrow.
    edges = data.get("elements", {}).get("edges", [])
    data["elements"]["edges"] = [
        e for e in edges if e["data"]["source"] != e["data"]["target"]
    ]

    return TopologyResponse(**data)


def update_topology_filename(session_id: str, filename: str) -> bool:
    """Rename a session in its cached topology JSON (best effort).

    Cache hygiene: the JSON's embedded filename is patched so no reader
    of the cached file sees a stale name (the DB row is the source of
    truth — GET /sessions/{id} and the sessions list always override
    from it). A missing, corrupt, or non-object JSON is not an error:
    returns False, the rename in the DB still stands. Returns True if
    patched.
    """
    topo_path = settings.topology_dir / f"{session_id}.json"
    if not topo_path.exists():
        return False

    try:
        with open(topo_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return False

    if not isinstance(data, dict):
        return False

    if data.get("filename") == filename:
        return True

    data["filename"] = filename
    try:
        with open(topo_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        return False
    return True