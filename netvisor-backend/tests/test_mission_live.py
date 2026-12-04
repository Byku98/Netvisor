"""Mission live topology tests (slice 3 milestone B).

Covers the incremental apply loop over stored chunks (strict seq order
per PROTOCOL.md §4, idempotency via the applied marker), the ONE merged
growing graph in the session-topology shape, bundled_bytes (uncompressed
metric), the persisted-graph recovery paths, and the SSE stream contract
(auth, owner scoping, snapshot/delta/status events, keepalive, clean
terminal close). Chunk bodies are REAL classic pcaps built with scapy
proper IP/UDP frames — parsed by the same engine sessions use — and
NETVISOR_PACKET_SOURCE is forced to "scapy" like the other parser tests
(tshark may be absent in CI).
"""

import asyncio
import gzip
import io
import json
import uuid
from dataclasses import dataclass

import pytest
from scapy.all import IP, UDP, Ether, Raw  # noqa: F401  (scapy registries)
from scapy.utils import PcapWriter

from src.auth.jwt import create_access_token
from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import CaptureAudit, CaptureChunk, CaptureMission, User
from src.services import chunk_ingest, mission_live
from src.services.parser import parse_pcap_bytes
from src.services.topology import build_topology

# 00:0c:29 = VMware OUI → classified "server" by the device classifier.
_MAC_SERVER = "00:0c:29:00:00:09"
_MAC_GENERIC = "aa:bb:cc:00:00:01"
_BASE_TS = 1764800000.0


@dataclass(frozen=True)
class Flow:
    """One packet template: src/dst (ip, mac) pair + ports."""

    src_ip: str
    dst_ip: str
    src_mac: str = _MAC_GENERIC
    dst_mac: str = _MAC_GENERIC
    sport: int = 50000
    dport: int = 443


def _chunk_gz(flows: list[Flow], base_ts: float = _BASE_TS) -> bytes:
    """A gzipped classic pcap (PROTOCOL.md §7) carrying one REAL IP/UDP
    frame per flow — byte-deterministic (explicit timestamps, gzip
    mtime=0)."""
    buf = io.BytesIO()
    writer = PcapWriter(buf, linktype=1, sync=True)
    ts = base_ts
    for flow in flows:
        pkt = (
            Ether(src=flow.src_mac, dst=flow.dst_mac)
            / IP(src=flow.src_ip, dst=flow.dst_ip)
            / UDP(sport=flow.sport, dport=flow.dport)
            / Raw(b"payload")
        )
        pkt.time = ts
        writer.write(pkt)
        ts += 0.1
    writer.flush()
    return gzip.compress(buf.getvalue(), mtime=0)


# Host vocabulary: A↔B, B↔C, A↔C flows (overlapping hosts across chunks).
F_A_B = Flow("10.0.0.5", "10.0.0.9", dst_mac=_MAC_SERVER)
F_B_A = Flow("10.0.0.9", "10.0.0.5", src_mac=_MAC_SERVER)
F_B_C = Flow("10.0.0.9", "10.0.0.7", src_mac=_MAC_SERVER, dport=9090)
F_A_C = Flow("10.0.0.5", "10.0.0.7", dport=9090)


@pytest.fixture()
def live_env(tmp_path, monkeypatch, user):
    """Isolated chunk dir + cold mission-live state + one owned running
    mission. Forces the scapy engine like the other parser tests."""
    monkeypatch.setattr(settings, "capture_chunks_dir", tmp_path / "chunks")
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", "scapy")
    chunk_ingest.reset_stats()
    mission_live.reset_live_state()
    u, token = user
    with SessionLocal() as db:
        mission = CaptureMission(
            owner_user_id=u.id, reason="live merge test", state="running"
        )
        db.add(mission)
        db.commit()
        mission_id = mission.id
    yield _Env(mission_id=mission_id, token=token)
    chunk_ingest.reset_stats()
    mission_live.reset_live_state()


@dataclass
class _Env:
    mission_id: str
    token: str


def _frame_bytes() -> int:
    """Wire length of one constructed test frame (all flows are the same
    shape, so one probe defines them all) — len(pkt) as the parser sees it."""
    return parse_pcap_bytes(gzip.decompress(_chunk_gz([F_A_B])))[0].length


def _store(env: _Env, agent_cn: str, seq: int, gz: bytes) -> None:
    result = chunk_ingest.ingest_chunk(agent_cn, mission_id=env.mission_id, seq=seq, gzip_data=gz)
    assert result.outcome == "stored", result.outcome


def _applied_rows(mission_id: str) -> list[tuple[str, int, int]]:
    with SessionLocal() as db:
        rows = (
            db.query(CaptureChunk)
            .filter_by(mission_id=mission_id)
            .order_by(CaptureChunk.agent_cn.asc(), CaptureChunk.seq.asc())
            .all()
        )
        return [(row.agent_cn, row.seq, row.applied) for row in rows]


def _bundled_bytes(mission_id: str) -> int:
    with SessionLocal() as db:
        mission = db.get(CaptureMission, mission_id)
        return int(mission.bundled_bytes)


def _snapshot(mission_id: str) -> dict:
    return mission_live.mission_snapshot(mission_id)


def _node_ids(payload: dict) -> list[str]:
    """Sorted node ids of a snapshot payload ("topology" nested) or a
    delta payload ("elements" at top level)."""
    elements = (
        payload["topology"]["elements"]
        if "topology" in payload
        else payload["elements"]
    )
    return sorted(node["data"]["id"] for node in elements["nodes"])


def _edge_map(snapshot: dict) -> dict[str, dict]:
    return {
        edge["data"]["id"]: edge["data"]
        for edge in snapshot["topology"]["elements"]["edges"]
    }


def _assert_same_topology(left: dict, right: dict) -> None:
    """Deep equality of the graph parts (independent of where each side
    was derived from)."""
    assert left["topology"]["elements"] == right["topology"]["elements"]
    assert left["topology"]["stats"] == right["topology"]["stats"]


def _mission_packets(mission_id: str) -> list:
    """Every applied chunk's packets, folded in the deterministic
    (agent_cn, seq) rebuild order — the expected input of the session
    engine for the parity check."""
    packets = []
    for agent_cn, seq, applied in _applied_rows(mission_id):
        assert applied == 1
        path = chunk_ingest.chunk_file_path(mission_id, agent_cn, seq)
        packets.extend(parse_pcap_bytes(gzip.decompress(path.read_bytes())))
    return packets


# ── Ordering: strict seq application, gaps stall, fills resume ─────────


class TestOrdering:
    def test_out_of_order_arrival_applies_strictly_by_seq(self, live_env):
        """Chunks stored 2,0,1: seq 2 must NOT contribute until 0 and 1
        are applied (PROTOCOL.md §4: NV MUST order by seq per mission)."""
        env = live_env
        _store(env, "worker-a", 2, _chunk_gz([F_A_C] * 3))
        outcome = mission_live.apply_mission_chunks(env.mission_id)
        assert (outcome.applied, outcome.stalled) == (0, True)
        assert _node_ids(_snapshot(env.mission_id)) == []  # nothing applied

        _store(env, "worker-a", 0, _chunk_gz([F_A_B] * 2))
        outcome = mission_live.apply_mission_chunks(env.mission_id)
        assert (outcome.applied, outcome.stalled) == (1, True)
        # ONLY seq 0's hosts so far — seq 2's host C is still a gap away.
        assert _node_ids(_snapshot(env.mission_id)) == ["10.0.0.5", "10.0.0.9"]

        _store(env, "worker-a", 1, _chunk_gz([F_B_C] * 4))
        outcome = mission_live.apply_mission_chunks(env.mission_id)
        assert (outcome.applied, outcome.stalled) == (2, False)
        assert _node_ids(_snapshot(env.mission_id)) == [
            "10.0.0.5",
            "10.0.0.7",
            "10.0.0.9",
        ]
        assert _applied_rows(env.mission_id) == [
            ("worker-a", 0, 1),
            ("worker-a", 1, 1),
            ("worker-a", 2, 1),
        ]

    def test_gap_stalls_apply_and_filling_it_resumes(self, live_env):
        env = live_env
        _store(env, "worker-a", 0, _chunk_gz([F_A_B]))
        _store(env, "worker-b", 1, _chunk_gz([F_B_C]))  # b's seq 0 missing
        outcome = mission_live.apply_mission_chunks(env.mission_id)
        # a:0 applies; b is gap-stalled at seq 0.
        assert (outcome.applied, outcome.stalled) == (1, True)
        assert _applied_rows(env.mission_id) == [("worker-a", 0, 1), ("worker-b", 1, 0)]

        _store(env, "worker-b", 0, _chunk_gz([F_A_B] * 2))
        outcome = mission_live.apply_mission_chunks(env.mission_id)
        # The fill unblocks b:0 AND the already-stored b:1 in one scan.
        assert (outcome.applied, outcome.stalled) == (2, False)
        assert _applied_rows(env.mission_id) == [
            ("worker-a", 0, 1),
            ("worker-b", 0, 1),
            ("worker-b", 1, 1),
        ]
        snapshot = _snapshot(env.mission_id)
        assert _node_ids(snapshot) == ["10.0.0.5", "10.0.0.7", "10.0.0.9"]


# ── Idempotency: re-scan / restart never double-applies ────────────────


class TestIdempotency:
    def test_rescan_after_full_apply_is_a_noop(self, live_env):
        env = live_env
        for seq, flows in ((0, [F_A_B] * 2), (1, [F_B_C] * 3)):
            _store(env, "worker-a", seq, _chunk_gz(flows))
        mission_live.apply_mission_chunks(env.mission_id)
        first = _snapshot(env.mission_id)

        outcome = mission_live.apply_mission_chunks(env.mission_id)
        assert outcome == mission_live.ApplyOutcome(applied=0, stalled=False, parse_errors=0)
        _assert_same_topology(_snapshot(env.mission_id), first)

    def test_duplicate_redelivery_never_double_counts(self, live_env):
        env = live_env
        gz = _chunk_gz([F_A_B] * 2)
        _store(env, "worker-a", 0, gz)
        mission_live.apply_mission_chunks(env.mission_id)
        first = _snapshot(env.mission_id)

        # Agent reconnect re-delivers identical bytes (§4): a duplicate
        # row-wise, and the re-scan it triggers must not re-apply.
        assert chunk_ingest.ingest_chunk("worker-a", env.mission_id, 0, gz).outcome == "duplicate"
        outcome = mission_live.apply_mission_chunks(env.mission_id)
        assert outcome.applied == 0
        _assert_same_topology(_snapshot(env.mission_id), first)
        stats = first["topology"]["stats"]
        assert stats["totalPackets"] == 2  # exactly once

    def test_restart_mid_sequence_rebuilds_and_continues(self, live_env):
        """Crash/restart mid-capture: the in-memory aggregate is gone, the
        applied chunks re-derive it deterministically, and the prefix
        continues with the next chunk."""
        env = live_env
        _store(env, "worker-a", 0, _chunk_gz([F_A_B] * 2))
        _store(env, "worker-a", 1, _chunk_gz([F_B_C] * 3))
        mission_live.apply_mission_chunks(env.mission_id)
        before = _snapshot(env.mission_id)
        assert before["topology"]["stats"]["totalPackets"] == 5

        mission_live.reset_live_state()  # simulate the restart
        _store(env, "worker-a", 2, _chunk_gz([F_A_C] * 4))
        outcome = mission_live.apply_mission_chunks(env.mission_id)
        assert outcome.applied == 1

        after = _snapshot(env.mission_id)
        assert after["topology"]["stats"]["totalPackets"] == 9
        assert _node_ids(after) == ["10.0.0.5", "10.0.0.7", "10.0.0.9"]
        # The rebuilt prefix contributed exactly what it did before the
        # "restart" — nothing was double-counted into the new chunk's data.
        edges = _edge_map(after)
        assert edges["10.0.0.5-10.0.0.9"]["totalPackets"] == 2
        assert edges["10.0.0.7-10.0.0.9"]["totalPackets"] == 3
        assert edges["10.0.0.5-10.0.0.7"]["totalPackets"] == 4


# ── Merge correctness ──────────────────────────────────────────────────


class TestMerge:
    def test_overlapping_hosts_one_node_edge_counts_sum(self, live_env):
        """Two agents, overlapping hosts: ONE node per host, per-edge
        packet counts summed across chunks, stats totals correct."""
        env = live_env
        _store(env, "worker-a", 0, _chunk_gz([F_A_B] * 2))
        _store(env, "worker-b", 0, _chunk_gz([F_A_B] * 3 + [F_B_C]))
        outcome = mission_live.apply_mission_chunks(env.mission_id)
        assert (outcome.applied, outcome.stalled) == (2, False)

        snapshot = _snapshot(env.mission_id)
        assert _node_ids(snapshot) == ["10.0.0.5", "10.0.0.7", "10.0.0.9"]
        edges = _edge_map(snapshot)
        assert edges["10.0.0.5-10.0.0.9"]["totalPackets"] == 5  # 2 + 3 summed
        assert edges["10.0.0.5-10.0.0.9"]["totalBytes"] == 5 * _frame_bytes()
        assert edges["10.0.0.7-10.0.0.9"]["totalPackets"] == 1
        stats = snapshot["topology"]["stats"]
        assert stats["totalPackets"] == 6
        assert stats["uniqueHosts"] == 3
        assert stats["protocols"] == {"UDP": 6}
        # Per-node totals count both directions of each packet.
        node_totals = {
            node["data"]["id"]: node["data"]["totalPackets"]
            for node in snapshot["topology"]["elements"]["nodes"]
        }
        assert node_totals == {
            "10.0.0.5": 5,
            "10.0.0.9": 6,
            "10.0.0.7": 1,
        }

    def test_matches_session_topology_engine(self, live_env):
        """Engine parity: the merged mission graph equals what the SESSION
        pipeline (parse_pcap_bytes + build_topology over the same bytes)
        produces for the same packets."""
        env = live_env
        _store(env, "worker-a", 0, _chunk_gz([F_A_B] * 2))
        _store(env, "worker-a", 1, _chunk_gz([F_B_C] * 3))
        _store(env, "worker-b", 0, _chunk_gz([F_A_C]))
        mission_live.apply_mission_chunks(env.mission_id)
        mission_topology = _snapshot(env.mission_id)["topology"]

        expected = build_topology(_mission_packets(env.mission_id), "parity")
        expected_dict = expected.model_dump()
        # Same aggregation; compare order-insensitively on element ids.
        assert _node_ids({"topology": expected_dict}) == _node_ids(
            _snapshot(env.mission_id)
        )
        expected_edges = {
            e["data"]["id"]: e["data"] for e in expected_dict["elements"]["edges"]
        }
        assert expected_edges == _edge_map(_snapshot(env.mission_id))
        assert expected_dict["stats"] == mission_topology["stats"]
        expected_nodes = {
            n["data"]["id"]: n["data"] for n in expected_dict["elements"]["nodes"]
        }
        assert expected_nodes == {
            n["data"]["id"]: n["data"] for n in mission_topology["elements"]["nodes"]
        }

    def test_delta_reports_only_changed_elements(self, live_env):
        """The delta of a chunk carries exactly the elements that chunk's
        packets touched — not the whole graph."""
        env = live_env
        state = mission_live.MissionGraphState(mission_id=env.mission_id)
        touched_nodes, touched_edges = mission_live.apply_packets(
            state, parse_pcap_bytes(gzip.decompress(_chunk_gz([F_A_B] * 2)))
        )
        assert touched_nodes == {"10.0.0.5", "10.0.0.9"}
        assert touched_edges == {("10.0.0.5", "10.0.0.9")}

    def test_real_fixture_capture_through_live_merge(self, live_env):
        """Engine check on REAL capture data (test_drop.pcapng): the
        fixture re-encoded as two classic-pcap chunks (PROTOCOL.md §7)
        merges into exactly what the session pipeline would build from
        the same bytes."""
        from conftest import require_fixture_pcap
        from scapy.all import PcapReader

        env = live_env
        fixture = require_fixture_pcap()
        with PcapReader(str(fixture)) as reader:
            packets = list(reader)
        assert len(packets) >= 4  # a real capture, not a trivial one

        # Two chunks: even-indexed packets, then odd-indexed ones.
        chunks = [packets[0::2], packets[1::2]]
        gz_bodies = []
        for chunk_packets in chunks:
            buf = io.BytesIO()
            writer = PcapWriter(buf, linktype=1, sync=True)
            for pkt in chunk_packets:
                writer.write(pkt)
            writer.flush()
            gz_bodies.append(gzip.compress(buf.getvalue(), mtime=0))

        _store(env, "worker-a", 0, gz_bodies[0])
        _store(env, "worker-a", 1, gz_bodies[1])
        outcome = mission_live.apply_mission_chunks(env.mission_id)
        assert (outcome.applied, outcome.stalled) == (2, False)

        snapshot = _snapshot(env.mission_id)
        expected = build_topology(_mission_packets(env.mission_id), "parity")
        expected_dict = expected.model_dump()
        assert _node_ids({"topology": expected_dict}) == _node_ids(snapshot)
        assert expected_dict["stats"] == snapshot["topology"]["stats"]
        assert snapshot["topology"]["stats"]["totalPackets"] == len(packets)
        # Uncompressed bundled size == both chunks' pcap payloads together.
        assert _bundled_bytes(env.mission_id) == sum(
            len(gzip.decompress(body)) for body in gz_bodies
        )


# ── bundled_bytes (uncompressed protocol metric) ───────────────────────


class TestBundledBytes:
    def test_fills_with_uncompressed_bytes_as_chunks_apply(self, live_env):
        env = live_env
        gz0, gz1 = _chunk_gz([F_A_B] * 2), _chunk_gz([F_B_C] * 3)
        assert gz0 != gz1
        _store(env, "worker-a", 0, gz0)
        mission_live.apply_mission_chunks(env.mission_id)
        assert _bundled_bytes(env.mission_id) == len(gzip.decompress(gz0))

        _store(env, "worker-a", 1, gz1)
        mission_live.apply_mission_chunks(env.mission_id)
        assert _bundled_bytes(env.mission_id) == len(gzip.decompress(gz0)) + len(
            gzip.decompress(gz1)
        )

        # Idempotent: re-scan must not grow the metric.
        mission_live.apply_mission_chunks(env.mission_id)
        assert _bundled_bytes(env.mission_id) == len(gzip.decompress(gz0)) + len(
            gzip.decompress(gz1)
        )


# ── Recovery: persisted graph + deterministic re-derivation ────────────


class TestRecovery:
    def test_rebuild_from_stored_chunks_is_deterministic(self, live_env):
        env = live_env
        _store(env, "worker-a", 0, _chunk_gz([F_A_B] * 2))
        _store(env, "worker-b", 0, _chunk_gz([F_B_C] * 3))
        mission_live.apply_mission_chunks(env.mission_id)
        live = _snapshot(env.mission_id)

        # Delete the in-memory AND the persisted state: re-derive purely
        # from the stored chunk files.
        mission_live.reset_live_state()
        mission_live.mission_topology_path(env.mission_id).unlink()
        rebuilt = _snapshot(env.mission_id)
        _assert_same_topology(rebuilt, live)

    def test_persisted_file_serves_current_state_without_rebuild(self, live_env):
        env = live_env
        _store(env, "worker-a", 0, _chunk_gz([F_A_B] * 2))
        mission_live.apply_mission_chunks(env.mission_id)
        live = _snapshot(env.mission_id)
        path = mission_live.mission_topology_path(env.mission_id)
        assert path.exists()

        mission_live.reset_live_state()  # restart: no memory...
        # ...no need to re-parse either: the fingerprint-verified file
        # serves the state (a rebuild would produce the same graph, but
        # this asserts the cheap path is taken and correct).
        served = _snapshot(env.mission_id)
        _assert_same_topology(served, live)
        assert mission_live._states == {}  # file path built no state

    def test_stale_or_tampered_file_is_not_served(self, live_env):
        env = live_env
        _store(env, "worker-a", 0, _chunk_gz([F_A_B] * 2))
        mission_live.apply_mission_chunks(env.mission_id)
        truth = _snapshot(env.mission_id)

        path = mission_live.mission_topology_path(env.mission_id)
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["meta"]["applied_count"] = 99  # fingerprint no longer matches
        doc["topology"] = {"sessionId": "bogus"}
        path.write_text(json.dumps(doc), encoding="utf-8")

        mission_live.reset_live_state()
        served = _snapshot(env.mission_id)
        _assert_same_topology(served, truth)  # re-derived, file rejected

    def test_unparseable_chunk_is_applied_as_empty_and_stream_continues(
        self, live_env
    ):
        """An already-acked chunk that cannot be parsed must never wedge
        the seq prefix (later chunks would starve forever)."""
        env = live_env
        _store(env, "worker-a", 0, _chunk_gz([F_A_B] * 2))
        _store(env, "worker-a", 1, gzip.compress(b"definitely not a pcap", mtime=0))
        _store(env, "worker-a", 2, _chunk_gz([F_B_C] * 3))
        outcome = mission_live.apply_mission_chunks(env.mission_id)
        assert (outcome.applied, outcome.parse_errors) == (3, 1)

        snapshot = _snapshot(env.mission_id)
        assert _node_ids(snapshot) == ["10.0.0.5", "10.0.0.7", "10.0.0.9"]
        assert snapshot["topology"]["stats"]["totalPackets"] == 5
        with SessionLocal() as db:
            audits = (
                db.query(CaptureAudit)
                .filter_by(mission_id=env.mission_id, action="chunk_apply_failed")
                .all()
            )
        assert len(audits) == 1
        assert audits[0].agent_cn == "worker-a"
        assert audits[0].detail["seq"] == 1

        # The garbage chunk's uncompressed bytes still count (size-cap metric).
        assert _bundled_bytes(env.mission_id) == (
            len(gzip.decompress(_chunk_gz([F_A_B] * 2)))
            + len(b"definitely not a pcap")
            + len(gzip.decompress(_chunk_gz([F_B_C] * 3)))
        )


# ── SSE stream ─────────────────────────────────────────────────────────


def _parse_frames(body: str) -> list[dict]:
    """Parse SSE frames (a full response body or one yielded frame) into
    {"event": name, "data": decoded} dicts; keepalive comments become
    {"event": "keepalive"}."""
    events: list[dict] = []
    current: dict | None = None
    for line in body.splitlines():
        if line.startswith(":"):
            events.append({"event": "keepalive"})
            current = None
        elif line.startswith("event: "):
            current = {"event": line[len("event: "):].strip()}
        elif line.startswith("data: ") and current is not None:
            current["data"] = json.loads(line[len("data: "):])
        elif line == "":
            if current is not None:
                events.append(current)
                current = None
    if current is not None:
        events.append(current)
    return events


def _auth(token: str) -> dict:
    return {"access_token": token}


def _complete(mission_id: str) -> None:
    """Flip the mission to a terminal state and publish the transition
    (what the dialer does when an agent's terminal frame lands)."""
    with SessionLocal() as db:
        mission = db.get(CaptureMission, mission_id)
        mission.state = "completed"
        db.commit()
    mission_live.publish_status(mission_id, "completed")


class TestSseEndpoint:
    """Route surface via TestClient. NOTE: the installed starlette
    (1.3.1) TestClient BUFFERS whole response bodies — a request to a
    still-running mission's stream would block forever, so only requests
    whose stream terminates (errors, terminal missions) go through HTTP
    here; the live event contract is exercised at the generator boundary
    in TestSseEvents, driven exactly the way the route drives it."""

    def test_requires_auth(self, live_env, client):
        response = client.get(f"/api/capture/missions/{live_env.mission_id}/stream")
        assert response.status_code == 401

    def test_owner_scoped_foreign_mission_is_404(self, live_env, client):
        """Same pattern as the other mission endpoints: another user's
        mission is indistinguishable from a missing one."""
        suffix = uuid.uuid4().hex[:8]
        with SessionLocal() as db:
            other = User(
                username=f"other-{suffix}", email=f"other-{suffix}@example.com"
            )
            db.add(other)
            db.commit()
            other_token = create_access_token(other.id)
        response = client.get(
            f"/api/capture/missions/{live_env.mission_id}/stream",
            cookies=_auth(other_token),
        )
        assert response.status_code == 404

    def test_missing_mission_is_404(self, client, user):
        _, token = user
        response = client.get(
            "/api/capture/missions/00000000-0000-0000-0000-000000000000/stream",
            cookies=_auth(token),
        )
        assert response.status_code == 404

    def test_terminal_mission_streams_then_closes(self, live_env, client):
        """Terminal at connect: snapshot paints the current state, a
        status event follows, then the stream closes (buffered response
        because the generator terminates on its own)."""
        env = live_env
        gz = _chunk_gz([F_A_B] * 2)
        _store(env, "worker-a", 0, gz)
        mission_live.apply_mission_chunks(env.mission_id)
        with SessionLocal() as db:
            mission = db.get(CaptureMission, env.mission_id)
            mission.state = "stopped"
            db.commit()

        response = client.get(
            f"/api/capture/missions/{env.mission_id}/stream",
            cookies=_auth(env.token),
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        events = _parse_frames(response.text)
        assert [e["event"] for e in events] == ["snapshot", "status"]
        snapshot = events[0]["data"]
        assert snapshot["mission"]["id"] == env.mission_id
        assert snapshot["mission"]["state"] == "stopped"
        assert _node_ids(snapshot) == ["10.0.0.5", "10.0.0.9"]
        assert snapshot["counters"]["chunks_applied"] == 1
        assert events[1]["data"] == {"state": "stopped"}


class TestSseEvents:
    """The live event contract, driven at the generator boundary with
    test-side actions running BETWEEN reads (every event a test waits
    for is already queued/produced — no unbounded waits)."""

    def _drive(self, mission_id: str, actions: dict[int, object]) -> list[dict]:
        """Collect frames from mission_live.event_stream, running
        actions[n] after the n-th collected event, until EOF."""

        async def run() -> list[dict]:
            events: list[dict] = []
            iterator = mission_live.event_stream(mission_id).__aiter__()
            while True:
                try:
                    frame = await asyncio.wait_for(iterator.__anext__(), timeout=10)
                except (StopAsyncIteration, TimeoutError):
                    break
                events.append(_parse_frames(frame)[0])
                action = actions.get(len(events))
                if action is not None:
                    action()
                if len(events) >= 60:  # watchdog against event floods
                    await iterator.aclose()
                    break
            return events

        return asyncio.run(run())

    def test_snapshot_on_connect_carries_full_topology(self, live_env):
        env = live_env
        gz = _chunk_gz([F_A_B] * 2)
        _store(env, "worker-a", 0, gz)
        mission_live.apply_mission_chunks(env.mission_id)

        events = self._drive(env.mission_id, {1: lambda: _complete(env.mission_id)})
        assert events[0]["event"] == "snapshot"
        payload = events[0]["data"]
        assert payload["mission"]["id"] == env.mission_id
        assert payload["mission"]["state"] == "running"
        assert _node_ids(payload) == ["10.0.0.5", "10.0.0.9"]
        assert payload["counters"] == {
            "chunks_stored": 1,
            "chunks_applied": 1,
            "chunk_bytes": len(gz),
            "bundled_bytes": len(gzip.decompress(gz)),
        }
        # Terminal transition -> status + FINAL snapshot, then clean close.
        assert [e["event"] for e in events[1:]] == ["status", "snapshot"]
        assert events[1]["data"]["state"] == "completed"
        assert events[2]["data"]["mission"]["state"] == "completed"
        assert _node_ids(events[2]["data"]) == ["10.0.0.5", "10.0.0.9"]

    def test_delta_after_new_chunk(self, live_env):
        env = live_env

        def apply_one_chunk() -> None:
            _store(env, "worker-a", 0, _chunk_gz([F_A_B] * 2))
            outcome = mission_live.apply_mission_chunks(env.mission_id)
            assert outcome.applied == 1

        events = self._drive(
            env.mission_id, {1: apply_one_chunk, 2: lambda: _complete(env.mission_id)}
        )
        assert events[0]["event"] == "snapshot"
        assert _node_ids(events[0]["data"]) == []  # nothing applied yet
        assert events[1]["event"] == "delta"
        payload = events[1]["data"]
        assert payload["seq"] == 0
        assert payload["agent_cn"] == "worker-a"
        assert _node_ids(payload) == ["10.0.0.5", "10.0.0.9"]  # changed only
        assert payload["stats"]["totalPackets"] == 2
        assert payload["counters"]["chunks_applied"] == 1
        assert [e["event"] for e in events[2:]] == ["status", "snapshot"]

    def test_status_event_then_terminal_close(self, live_env):
        """A non-terminal transition reaches the stream as a status event
        and does NOT close it; a terminal one closes after the final
        snapshot."""
        env = live_env
        events = self._drive(
            env.mission_id,
            {
                1: lambda: mission_live.publish_status(env.mission_id, "running"),
                2: lambda: _complete(env.mission_id),
            },
        )
        assert [e["event"] for e in events] == [
            "snapshot",
            "status",
            "status",
            "snapshot",
        ]
        assert events[1]["data"] == {"state": "running"}
        assert events[2]["data"]["state"] == "completed"

    def test_keepalive_comment_when_idle(self, live_env, monkeypatch):
        """Idle running missions emit keepalive comments so proxies do
        not kill the stream."""
        monkeypatch.setattr(settings, "capture_sse_keepalive_sec", 0)
        env = live_env
        events = self._drive(
            env.mission_id, {2: lambda: _complete(env.mission_id)}
        )
        assert events[0]["event"] == "snapshot"
        assert events[1]["event"] == "keepalive"
        assert "status" in [e["event"] for e in events[2:]]
        assert "snapshot" in [e["event"] for e in events[2:]]
