"""Mission finalization, orphan sweep and retention tests (slice 4).

Covers the mission_complete -> standard-session finalization through the
EXISTING pipeline (multi-pcap merge + pcapstore + sessions row, design
decision #6), counter reconciliation against NV's own chunk state, the
idempotent finalize guard (a repeat mission_complete / sweep re-run can
never create a second session), graceful-stop finalization from the
flushed partial chunk, the orphan sweep (PROTOCOL.md section 5: stale
agent connection -> ORPHANED -> partial capture finalized), and the
capture-artifact retention sweep. Chunk bodies are REAL classic pcaps
carrying IP/UDP frames (same builder as test_mission_live) so the
finalized session is asserted against parsing the same packets directly.
NETVISOR_PACKET_SOURCE is forced to "scapy" like the other parser tests
(tshark may be absent in CI).
"""

import gzip
import io
import json
import logging
import struct
import tempfile
import tracemalloc
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from scapy.all import IP, UDP, Ether, PcapReader, Raw
from scapy.utils import PcapWriter

# Reuse the TLS loopback FakeAgent + helpers from the dialer suite (the
# same harness the real agent traffic runs through). The dialer_env
# fixture lives in tests/conftest.py (shared by both suites).
from test_capture_dialer import (  # noqa: E402
    FakeAgent,
    _auth_cookie,
    _make_dial_agent,
    _unique_cn,
    wait_task_state,
    wait_until,
)
from test_mission_live import (  # noqa: E402
    _BASE_TS,
    _MAC_GENERIC,
    Flow,
    _chunk_gz,
)

from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import (
    CaptureAgent,
    CaptureAudit,
    CaptureChunk,
    CaptureMission,
    CaptureMissionTask,
    User,
)
from src.db.models import (
    Session as SessionModel,
)
from src.services import (
    capture_lifecycle,
    chunk_ingest,
    mission_live,
    pcap_merge,
    pcap_store,
)
from src.services import (
    dialer as dialer_module,
)
from src.services.arm_registry import ARM_REGISTRY
from src.services.parser import parse_pcap, parse_pcap_bytes
from src.services.topology import build_topology

# Host vocabulary: A<->B then B<->C flows, strictly increasing timestamps
# across chunks so the chronological merge order is deterministic and the
# finalized topology must equal parsing the chunks in seq order directly.
F_A_B = Flow("10.0.0.5", "10.0.0.9", dport=443)
F_B_C = Flow("10.0.0.9", "10.0.0.7", dport=443)
F_A_C = Flow("10.0.0.5", "10.0.0.7", dport=443)


@pytest.fixture()
def finalize_env(tmp_path, monkeypatch):
    """Isolated chunk dir + cold live state + scapy engine (like the
    mission_live fixture); the background orphan sweeper stays disabled
    (conftest env) so tests drive the sweep deterministically."""
    monkeypatch.setattr(settings, "capture_chunks_dir", tmp_path / "chunks")
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", "scapy")
    chunk_ingest.reset_stats()
    mission_live.reset_live_state()
    capture_lifecycle._finalize_backoff.clear()
    yield tmp_path
    chunk_ingest.reset_stats()
    mission_live.reset_live_state()


def _db_read(query_fn):
    with SessionLocal() as session:
        return query_fn(session)


def _sessions_for_mission(mission_id: str) -> list[SessionModel]:
    """Every session row whose capture_meta names this mission."""

    def query(session):
        rows = session.query(SessionModel).all()
        return [
            row
            for row in rows
            if (row.capture_meta or {}).get("mission_id") == mission_id
        ]

    return _db_read(query)


def _audit_actions(mission_id: str) -> list[str]:
    def query(session):
        return [
            row.action
            for row in session.query(CaptureAudit)
            .filter_by(mission_id=mission_id)
            .order_by(CaptureAudit.id.asc())
            .all()
        ]

    return _db_read(query)


def _audit_rows(mission_id: str, action: str) -> list[CaptureAudit]:
    def query(session):
        return (
            session.query(CaptureAudit)
            .filter_by(mission_id=mission_id, action=action)
            .all()
        )

    return _db_read(query)


def _latest_mission(cn: str) -> CaptureMission | None:
    def query(session):
        task = (
            session.query(CaptureMissionTask)
            .filter_by(agent_cn=cn)
            .order_by(CaptureMissionTask.id.desc())
            .first()
        )
        return session.get(CaptureMission, task.mission_id) if task else None

    return _db_read(query)


def _latest_task(cn: str) -> CaptureMissionTask | None:
    def query(session):
        return (
            session.query(CaptureMissionTask)
            .filter_by(agent_cn=cn)
            .order_by(CaptureMissionTask.id.desc())
            .first()
        )

    return _db_read(query)


def _ensure_agent(cn: str, *, status: str = "unknown") -> None:
    with SessionLocal() as session:
        agent = session.get(CaptureAgent, cn)
        if agent is None:
            session.add(CaptureAgent(cn=cn, status=status))
        else:
            agent.status = status
        session.commit()


def _store_chunk(mission_id: str, agent_cn: str, seq: int, gz: bytes) -> None:
    result = chunk_ingest.ingest_chunk(
        agent_cn, mission_id=mission_id, seq=seq, gzip_data=gz
    )
    assert result.outcome == "stored", result.outcome


def _make_mission(
    owner_id: str,
    agent_cn: str,
    *,
    task_state: str = "completed",
    reason: str = "finalize test",
    started_at: datetime | None = None,
    requested_duration_sec: int | None = None,
    stop_requested_at: datetime | None = None,
) -> str:
    """A mission + one task in the given state, committed (direct-DB path
    for the deterministic finalize/sweep/retention tests).

    started_at/requested_duration_sec feed the sweep's
    capture_window_expired criterion; stop_requested_at backdates the
    mission_stop_requested audit row (the sweep's stop_unconfirmed
    timestamp source)."""
    with SessionLocal() as session:
        mission = CaptureMission(
            owner_user_id=owner_id,
            reason=reason,
            state=task_state,
            started_at=started_at,
            requested_duration_sec=requested_duration_sec,
        )
        session.add(mission)
        session.flush()
        session.add(
            CaptureMissionTask(
                mission_id=mission.id,
                agent_cn=agent_cn,
                filter_json={"proto": "tcp", "ports": [443], "capture_all": False},
                state=task_state,
            )
        )
        if stop_requested_at is not None:
            session.add(
                CaptureAudit(
                    ts=stop_requested_at,
                    action="mission_stop_requested",
                    mission_id=mission.id,
                    agent_cn=agent_cn,
                )
            )
        session.commit()
        return mission.id


def _make_mission_tasks(
    owner_id: str,
    *,
    mission_state: str,
    task_states: list[str],
    reason: str = "stranded heal test",
) -> str:
    """A mission with an ARBITRARY stored aggregate vs per-task states —
    the stranded/mixed shapes the sweep's stranded-aggregate heal must
    decide on (heal vs spare). Committed (direct-DB path)."""
    with SessionLocal() as session:
        mission = CaptureMission(
            owner_user_id=owner_id,
            reason=reason,
            state=mission_state,
        )
        session.add(mission)
        session.flush()
        for state in task_states:
            session.add(
                CaptureMissionTask(
                    mission_id=mission.id,
                    agent_cn=_unique_cn(),
                    filter_json={"proto": "tcp", "ports": [443], "capture_all": False},
                    state=state,
                )
            )
        session.commit()
        return mission.id


def _stranded(mission_id: str, state: str = "running") -> None:
    """Force the stranded shape on an existing mission: the stored
    aggregate disagrees with its (all-terminal) tasks — the state a
    pre-fix crash left behind (settle never ran)."""
    with SessionLocal() as session:
        mission = session.get(CaptureMission, mission_id)
        mission.state = state
        session.commit()


def _sorted_elements(elements: dict) -> dict:
    """Order-insensitive element comparison (merge order must not leak
    into the assertion)."""
    return {
        "nodes": sorted((n["data"]["id"], n["data"]) for n in elements["nodes"]),
        "edges": sorted((e["data"]["id"], e["data"]) for e in elements["edges"]),
    }


def _mission_body(cn: str, reason: str) -> dict:
    return {
        "reason": reason,
        "duration_sec": 300,
        "tasks": [{"agent_cn": cn, "filter": {"proto": "tcp", "ports": [443]}}],
    }


# ── Happy path end-to-end (TLS loopback FakeAgent) ──────────────────────


class TestHappyPathFinalization:
    def test_complete_finalizes_into_standard_session(
        self, dialer_env, db, user, client
    ):
        """mission -> chunks streamed -> mission_complete -> ONE session in
        pcapstore with the mission metadata, browsable with the standard
        topology/packets endpoints; counters reconciled; one audit row per
        transition."""
        _, token = user
        cn = _unique_cn()
        chunk_bodies = {
            0: _chunk_gz([F_A_B]),
            1: _chunk_gz([F_B_C, F_A_C], base_ts=_BASE_TS + 1.0),
        }
        expected_packets = []
        for seq in (0, 1):  # strict seq order per agent (PROTOCOL.md §4)
            expected_packets += parse_pcap_bytes(gzip.decompress(chunk_bodies[seq]))
        expected = build_topology(expected_packets, "expected")

        with FakeAgent(
            cn,
            auto_complete=True,
            chunk_plan=[0, 1],
            chunk_bodies=chunk_bodies,
            # closing counters that MATCH what NV stored (reconciliation
            # passes silently on the happy path)
            complete_stats={"packets": 3, "bytes": 360, "chunks_sent": 2},
        ) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions",
                json=_mission_body(cn, "investigate prometheus scrape path"),
                cookies=_auth_cookie(token),
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]

            wait_task_state(cn, "completed")
            # Finalization runs synchronously in the complete handler.
            wait_until(
                lambda: _latest_mission(cn).session_id is not None,
                message="mission was never finalized into a session",
            )
            mission = _latest_mission(cn)
            assert mission.state == "completed"
            assert mission.ended_at is not None
            session_id = mission.session_id

            # Exactly ONE session, linked on the mission row.
            sessions = _sessions_for_mission(mission_id)
            assert len(sessions) == 1
            session_row = sessions[0]
            assert session_row.id == session_id

            # Landed in the content-addressed pcapstore like any upload.
            assert pcap_store.is_blob_path(session_row.pcap_path)
            assert Path(session_row.pcap_path).exists()
            # The session never expires (logged-in owner, decision #14).
            assert session_row.user_id == user[0].id
            assert session_row.expires_at is None

            # Mission metadata on the session (queryable for the UI; the
            # FE branch decides what to surface).
            meta = session_row.capture_meta
            assert meta["mission_id"] == mission_id
            assert meta["reason"] == "investigate prometheus scrape path"
            assert meta["owner"] == user[0].username
            assert meta["agents"] == [cn]
            assert meta["filters"][cn]["ports"] == [443]
            assert meta["counters"][cn]["chunks_sent"] == 2
            assert meta["counters"][cn]["chunks_dropped"] == 0
            # source_files = per-chunk provenance in merge order.
            assert [f["name"] for f in session_row.source_files] == [
                f"{cn}/00000000.pcap.gz",
                f"{cn}/00000001.pcap.gz",
            ]

            # Browsable: standard topology endpoint == parsing the same
            # packets directly.
            topo = client.get(f"/api/sessions/{session_id}").json()
            assert _sorted_elements(topo["elements"]) == _sorted_elements(
                expected.model_dump()["elements"]
            )
            assert topo["stats"] == expected.model_dump()["stats"]
            # Packet-table tooling works on the finalized session too.
            packets = client.get(f"/api/sessions/{session_id}/packets").json()
            assert packets["total"] == expected.stats.totalPackets

            # Mission API exposes the linkage + per-host counters (FE
            # branch navigates with them).
            resp = client.get(
                f"/api/capture/missions/{mission_id}", cookies=_auth_cookie(token)
            )
            assert resp.status_code == 200
            assert resp.json()["session_id"] == session_id
            assert resp.json()["tasks"][0]["detail"]["chunks_sent"] == 2
            assert resp.json()["tasks"][0]["detail"]["packets"] == 3

            # ONE audit row per transition on the happy path: the accept
            # confirms the (already "starting") task, the release follows
            # the arm phase (issue #16), and the agent's post-release
            # status(running) frame is the REAL starting -> running
            # promotion — audited exactly once.
            assert _audit_actions(mission_id) == [
                "mission_created",
                "mission_offered",
                "mission_accepted",
                "mission_released",
                "mission_status",
                "mission_complete",
                "mission_finalized",
            ]
            finalized = _audit_rows(mission_id, "mission_finalized")
            assert len(finalized) == 1
            assert finalized[0].detail["session_id"] == session_id
            assert finalized[0].detail["chunks_merged"] == 2
            # bundled_bytes = UNCOMPRESSED pcap bytes (apply loop).
            assert mission.bundled_bytes > 0

    def test_duplicate_complete_never_creates_a_second_session(
        self, dialer_env, db, user, client
    ):
        """Idempotent finalize: a duplicate mission_complete is ignored
        (terminal task guard) and the session count stays at one."""
        _, token = user
        cn = _unique_cn()
        chunk_bodies = {0: _chunk_gz([F_A_B])}
        with FakeAgent(
            cn,
            auto_complete=True,
            chunk_plan=[0],
            chunk_bodies=chunk_bodies,
            complete_stats={"chunks_sent": 1},
        ) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions",
                json=_mission_body(cn, "dup complete test"),
                cookies=_auth_cookie(token),
            )
            mission_id = resp.json()["id"]
            wait_until(
                lambda: _latest_mission(cn).session_id is not None,
                message="mission was never finalized",
            )
            first_session = _latest_mission(cn).session_id

            # Duplicate mission_complete (reconnect race / agent retry):
            # ignored outright — no second audit row, no second finalize.
            dialer_module._handle_mission_complete(
                cn,
                mission_id,
                {
                    "type": "mission_complete",
                    "mission_id": mission_id,
                    "state": "completed",
                    "chunks_sent": 1,
                },
            )
            assert len(_audit_rows(mission_id, "mission_complete")) == 1

            # A re-run of the orphan sweep must not create a session either.
            capture_lifecycle.run_orphan_sweep()
            sessions = _sessions_for_mission(mission_id)
            assert len(sessions) == 1
            assert sessions[0].id == first_session


# ── Finalize internals (direct-DB, deterministic) ───────────────────────


class TestFinalizeIdempotency:
    def test_double_finalize_and_sweep_rerun_create_one_session(
        self, finalize_env, user
    ):
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn)
        _store_chunk(mission_id, cn, 0, _chunk_gz([F_A_B]))
        _store_chunk(mission_id, cn, 1, _chunk_gz([F_B_C], base_ts=_BASE_TS + 1.0))

        first = capture_lifecycle.finalize_mission(mission_id)
        assert first["status"] == "finalized"
        assert first["session_id"]
        second = capture_lifecycle.finalize_mission(mission_id)
        assert second["status"] == "already"
        assert second["session_id"] == first["session_id"]

        # The sweep's retry scan skips finalized missions.
        capture_lifecycle.run_orphan_sweep()
        sessions = _sessions_for_mission(mission_id)
        assert len(sessions) == 1
        assert len(_audit_rows(mission_id, "mission_finalized")) == 1

    def test_finalize_requires_all_tasks_terminal(self, finalize_env, user):
        """A finalize call for a still-live mission must not stamp a
        session mid-capture (defense-in-depth aggregate recompute)."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="running")
        _ensure_agent(cn, status="online")
        with SessionLocal() as session:
            agent = session.get(CaptureAgent, cn)
            agent.last_seen_at = datetime.now(UTC)  # fresh: never swept
            session.commit()
        _store_chunk(mission_id, cn, 0, _chunk_gz([F_A_B]))

        outcome = capture_lifecycle.finalize_mission(mission_id)
        assert outcome["status"] == "not_terminal"
        assert _sessions_for_mission(mission_id) == []
        assert len(_audit_rows(mission_id, "mission_finalized")) == 0

    def test_zero_chunk_mission_finalizes_without_session(self, finalize_env, user):
        """A terminal mission with NO stored chunks (everything dropped /
        never delivered) finalizes WITHOUT a session — stamped + audited,
        never retried into existence."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn)
        outcome = capture_lifecycle.finalize_mission(mission_id)
        assert outcome["status"] == "finalized"
        assert outcome["session_id"] is None
        rows = _audit_rows(mission_id, "mission_finalized")
        assert len(rows) == 1
        assert rows[0].detail["session_id"] is None
        assert _sessions_for_mission(mission_id) == []
        # Idempotent: a re-run stays sessionless and writes no new audit.
        again = capture_lifecycle.finalize_mission(mission_id)
        assert again["status"] == "already"
        assert len(_audit_rows(mission_id, "mission_finalized")) == 1


# ── Session filename same-name dedup ────────────────────────────────────


class TestSessionFilenameDedup:
    def test_same_owner_same_reason_gets_start_date(self, finalize_env, user, client):
        """Two missions of ONE owner with the same reason: the second
        session's name carries the mission's start date ("X (07.12.2026)",
        the date of the SECOND mission's started_at); when even that exact
        dated name exists, the full start timestamp is used instead. The
        names carry NO mission tag — the reason is the whole label."""
        u, token = user
        started = datetime(2026, 12, 7, 10, 30, tzinfo=UTC)
        cn_first = _unique_cn()
        first_id = _make_mission(
            u.id, cn_first, reason="dup name check", started_at=started
        )
        _store_chunk(first_id, cn_first, 0, _chunk_gz([F_A_B]))
        assert capture_lifecycle.finalize_mission(first_id)["status"] == "finalized"
        first_row = _sessions_for_mission(first_id)[0]
        assert first_row.filename == "dup name check"

        cn_second = _unique_cn()
        second_id = _make_mission(
            u.id, cn_second, reason="dup name check", started_at=started
        )
        _store_chunk(second_id, cn_second, 0, _chunk_gz([F_A_B]))
        assert capture_lifecycle.finalize_mission(second_id)["status"] == "finalized"
        second_row = _sessions_for_mission(second_id)[0]
        assert second_row.filename == f"dup name check ({started:%d.%m.%Y})"
        # MissionOut.session_filename serves the ACTUAL (dedupe-suffixed)
        # name — the UI shows the final name without an extra API call.
        detail = client.get(
            f"/api/capture/missions/{second_id}", cookies=_auth_cookie(token)
        ).json()
        assert detail["session_filename"] == second_row.filename

        # The dated name is taken too -> full start timestamp instead.
        cn_third = _unique_cn()
        third_id = _make_mission(
            u.id, cn_third, reason="dup name check", started_at=started
        )
        _store_chunk(third_id, cn_third, 0, _chunk_gz([F_A_B]))
        assert capture_lifecycle.finalize_mission(third_id)["status"] == "finalized"
        third_row = _sessions_for_mission(third_id)[0]
        assert third_row.filename == f"dup name check ({started:%d.%m.%Y %H:%M})"

    def test_different_owner_same_reason_gets_no_date(self, finalize_env, user):
        """The dedup is owner-scoped: another user's session with the same
        base name must NOT trigger the date suffix."""
        u, _ = user
        with SessionLocal() as session:
            other = User(
                username=f"tester-{uuid.uuid4().hex[:8]}",
                email=f"tester-{uuid.uuid4().hex[:8]}@example.com",
            )
            session.add(other)
            session.commit()
            other_id = other.id

        started = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
        cn_mine = _unique_cn()
        mine_id = _make_mission(
            u.id, cn_mine, reason="shared reason", started_at=started
        )
        _store_chunk(mine_id, cn_mine, 0, _chunk_gz([F_A_B]))
        capture_lifecycle.finalize_mission(mine_id)
        assert _sessions_for_mission(mine_id)[0].filename == "shared reason"

        cn_other = _unique_cn()
        other_mission_id = _make_mission(
            other_id, cn_other, reason="shared reason", started_at=started
        )
        _store_chunk(other_mission_id, cn_other, 0, _chunk_gz([F_A_B]))
        capture_lifecycle.finalize_mission(other_mission_id)
        other_row = _sessions_for_mission(other_mission_id)[0]
        assert other_row.filename == "shared reason"

    def test_old_tagged_stored_name_still_triggers_dedup(self, finalize_env, user):
        """Sessions finalized before the "[mission id8]" tag was dropped
        from new names keep it in their stored filename: the dedup peels
        the historical tag off the stored names, so a same-reason new
        mission still escalates — an old bare-tagged name forces the date
        suffix, and an old dated+tagged name whose date matches forces the
        full timestamp suffix."""
        u, _ = user
        started = datetime(2026, 12, 7, 10, 30, tzinfo=UTC)
        with SessionLocal() as session:
            session.add(
                SessionModel(
                    id=str(uuid.uuid4()),
                    user_id=u.id,
                    filename="legacy reason [mission deadbeef]",
                    pcap_path="pcapstore/unused",
                )
            )
            session.add(
                SessionModel(
                    id=str(uuid.uuid4()),
                    user_id=u.id,
                    filename="dated reason (07.12.2026) [mission deadbeef]",
                    pcap_path="pcapstore/unused",
                )
            )
            session.commit()

        cn_bare = _unique_cn()
        bare_id = _make_mission(
            u.id, cn_bare, reason="legacy reason", started_at=started
        )
        _store_chunk(bare_id, cn_bare, 0, _chunk_gz([F_A_B]))
        assert capture_lifecycle.finalize_mission(bare_id)["status"] == "finalized"
        assert _sessions_for_mission(bare_id)[0].filename == (
            f"legacy reason ({started:%d.%m.%Y})"
        )

        cn_dated = _unique_cn()
        dated_id = _make_mission(
            u.id, cn_dated, reason="dated reason", started_at=started
        )
        _store_chunk(dated_id, cn_dated, 0, _chunk_gz([F_A_B]))
        assert capture_lifecycle.finalize_mission(dated_id)["status"] == "finalized"
        assert _sessions_for_mission(dated_id)[0].filename == (
            f"dated reason ({started:%d.%m.%Y %H:%M})"
        )

    def test_reason_ending_in_date_tag_suffix_still_dedups(self, finalize_env, user):
        """Issue #37: a reason that itself ends in a date-tag-like suffix
        ("Report (07.12.2026)") must still collide with an existing session
        of that EXACT name — peeling the stored name to its base would lose
        the match and produce a duplicate bare filename. Same-day and
        cross-day starts still get distinct generated date suffixes."""
        u, _ = user
        reason = "Report (07.12.2026)"
        with SessionLocal() as session:
            session.add(
                SessionModel(
                    id=str(uuid.uuid4()),
                    user_id=u.id,
                    filename=reason,
                    pcap_path="pcapstore/unused",
                )
            )
            session.commit()

        same_day = datetime(2026, 12, 7, 10, 30, tzinfo=UTC)
        cn_same = _unique_cn()
        same_id = _make_mission(
            u.id, cn_same, reason=reason, started_at=same_day
        )
        _store_chunk(same_id, cn_same, 0, _chunk_gz([F_A_B]))
        assert capture_lifecycle.finalize_mission(same_id)["status"] == "finalized"
        same_name = _sessions_for_mission(same_id)[0].filename
        assert same_name == f"{reason} ({same_day:%d.%m.%Y})"
        assert same_name != reason

        other_day = datetime(2026, 12, 8, 10, 30, tzinfo=UTC)
        cn_other = _unique_cn()
        other_id = _make_mission(
            u.id, cn_other, reason=reason, started_at=other_day
        )
        _store_chunk(other_id, cn_other, 0, _chunk_gz([F_A_B]))
        assert capture_lifecycle.finalize_mission(other_id)["status"] == "finalized"
        other_name = _sessions_for_mission(other_id)[0].filename
        assert other_name == f"{reason} ({other_day:%d.%m.%Y})"
        assert other_name not in {reason, same_name}

    def test_date_tag_suffix_reason_date_collision_escalates(self, finalize_env, user):
        """Same-day and cross-day variants where the generated date suffix
        itself already exists for a reason ending in a date-tag-like
        suffix: the dedup ladder escalates to the full start timestamp."""
        u, _ = user
        reason = "Report (07.12.2026)"
        with SessionLocal() as session:
            for stored in (
                reason,
                f"{reason} (07.12.2026)",
                f"{reason} (09.12.2026)",
            ):
                session.add(
                    SessionModel(
                        id=str(uuid.uuid4()),
                        user_id=u.id,
                        filename=stored,
                        pcap_path="pcapstore/unused",
                    )
                )
            session.commit()

        same_day = datetime(2026, 12, 7, 10, 30, tzinfo=UTC)
        cn_same = _unique_cn()
        same_id = _make_mission(
            u.id, cn_same, reason=reason, started_at=same_day
        )
        _store_chunk(same_id, cn_same, 0, _chunk_gz([F_A_B]))
        assert capture_lifecycle.finalize_mission(same_id)["status"] == "finalized"
        assert _sessions_for_mission(same_id)[0].filename == (
            f"{reason} ({same_day:%d.%m.%Y %H:%M})"
        )

        other_day = datetime(2026, 12, 9, 11, 15, tzinfo=UTC)
        cn_other = _unique_cn()
        other_id = _make_mission(
            u.id, cn_other, reason=reason, started_at=other_day
        )
        _store_chunk(other_id, cn_other, 0, _chunk_gz([F_A_B]))
        assert capture_lifecycle.finalize_mission(other_id)["status"] == "finalized"
        assert _sessions_for_mission(other_id)[0].filename == (
            f"{reason} ({other_day:%d.%m.%Y %H:%M})"
        )

    def test_fourth_same_minute_mission_duplicates_timestamped_name(
        self, finalize_env, user
    ):
        """The documented ladder edge (issue #37): once the bare, dated AND
        timestamped names are all taken by same-reason missions started
        within the same minute, the fourth mission is allowed to duplicate
        the timestamped name instead of looping further."""
        u, _ = user
        started = datetime(2026, 12, 7, 10, 30, tzinfo=UTC)
        names = []
        for _ in range(4):
            cn = _unique_cn()
            mission_id = _make_mission(
                u.id, cn, reason="dup ladder edge", started_at=started
            )
            _store_chunk(mission_id, cn, 0, _chunk_gz([F_A_B]))
            assert (
                capture_lifecycle.finalize_mission(mission_id)["status"]
                == "finalized"
            )
            names.append(_sessions_for_mission(mission_id)[0].filename)
        assert names == [
            "dup ladder edge",
            f"dup ladder edge ({started:%d.%m.%Y})",
            f"dup ladder edge ({started:%d.%m.%Y %H:%M})",
            f"dup ladder edge ({started:%d.%m.%Y %H:%M})",
        ]


# ── Counter reconciliation ──────────────────────────────────────────────


class TestCounterReconciliation:
    def test_chunks_dropped_audited_and_finalize_not_blocked(
        self, dialer_env, db, user, client, caplog
    ):
        """chunks_dropped > 0 -> its own audit row with the count; a
        chunks_sent mismatch is logged (never blocks); the mission still
        finalizes from what NV has."""
        _, token = user
        cn = _unique_cn()
        chunk_bodies = {0: _chunk_gz([F_A_B])}
        with FakeAgent(
            cn,
            auto_complete=True,
            chunk_plan=[0],
            chunk_bodies=chunk_bodies,
            # agent claims 3 sent / 2 dropped while NV stored 1
            complete_stats={"chunks_sent": 3, "chunks_dropped": 2},
        ) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions",
                json=_mission_body(cn, "dropped chunks test"),
                cookies=_auth_cookie(token),
            )
            mission_id = resp.json()["id"]
            wait_until(
                lambda: _latest_mission(cn).session_id is not None,
                message="finalize was blocked by counter mismatch",
            )
            assert _latest_mission(cn).state == "completed"

            drops = _audit_rows(mission_id, "agent_chunks_dropped")
            assert len(drops) == 1
            assert drops[0].agent_cn == cn
            assert drops[0].detail["count"] == 2
            assert drops[0].detail["chunks_sent"] == 3
            assert drops[0].detail["nv_chunks_stored"] == 1

            # The shortfall is visible in the finalize audit detail.
            finalized = _audit_rows(mission_id, "mission_finalized")[0]
            assert finalized.detail["chunks_stored"] == 1
            assert finalized.detail["chunks_merged"] == 1

            # Mismatch logged, finalize not blocked.
            assert any("counter mismatch" in r.getMessage() for r in caplog.records)

    def test_dropped_note_detail_persisted_and_served(
        self, dialer_env, db, user, client
    ):
        """The agent's terminal detail suffix ("size_cap; dropped: N
        chunks") is persisted verbatim on the task and served by the
        mission API (issue #77)."""
        _, token = user
        cn = _unique_cn()
        chunk_bodies = {0: _chunk_gz([F_A_B])}
        with FakeAgent(
            cn,
            auto_complete=True,
            chunk_plan=[0],
            chunk_bodies=chunk_bodies,
            complete_stats={
                "detail": "size_cap; dropped: 34 chunks",
                "chunks_sent": 1,
                "chunks_dropped": 34,
            },
        ) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions",
                json=_mission_body(cn, "dropped note detail test"),
                cookies=_auth_cookie(token),
            )
            mission_id = resp.json()["id"]
            wait_until(
                lambda: _latest_mission(cn).session_id is not None,
                message="mission did not finalize",
            )
            task = _latest_task(cn)
            assert task.agent_stats["detail"] == "size_cap; dropped: 34 chunks"
            resp = client.get(
                f"/api/capture/missions/{mission_id}", cookies=_auth_cookie(token)
            )
            detail = resp.json()["tasks"][0]["detail"]
            assert detail["detail"] == "size_cap; dropped: 34 chunks"
            assert detail["chunks_dropped"] == 34

    def test_status_counters_persisted_on_the_task(
        self, dialer_env, db, user, client
    ):
        """Progress counters from mission_status frames persist on the
        task (agent_stats) and flow through the mission API detail."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn) as agent:  # holds the mission running
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions",
                json=_mission_body(cn, "counter persistence test"),
                cookies=_auth_cookie(token),
            )
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")
            # The accept -> status(running) flow carries no COUNTERS, so
            # only the agent's status detail has landed on the task (the
            # status(running) frame is the real starting -> running
            # transition and its detail is persisted); a status frame WITH
            # counters must merge into it.
            task = _latest_task(cn)
            assert task.agent_stats == {"detail": "capture started"}
            dialer_module._handle_mission_status(
                cn,
                mission_id,
                {
                    "type": "mission_status",
                    "mission_id": mission_id,
                    "state": "running",
                    "detail": "progress",
                    "packets": 1203,
                    "bytes": 98304,
                    "chunks_sent": 3,
                    "chunks_acked": 3,
                    "chunks_buffered": 0,
                    "chunks_dropped": 0,
                },
            )
            task = _latest_task(cn)
            assert task.agent_stats["chunks_sent"] == 3
            assert task.agent_stats["chunks_acked"] == 3
            assert task.agent_stats["packets"] == 1203

            resp = client.get(
                f"/api/capture/missions/{mission_id}", cookies=_auth_cookie(token)
            )
            detail = resp.json()["tasks"][0]["detail"]
            assert detail["chunks_acked"] == 3


# ── Graceful stop (flush partial chunk -> status stopped -> finalize) ──


class TestGracefulStopFinalization:
    def test_stop_finalizes_from_the_flushed_partial_chunk(
        self, dialer_env, db, user, client
    ):
        _, token = user
        cn = _unique_cn()
        chunk_bodies = {0: _chunk_gz([F_A_B])}
        with FakeAgent(cn, chunk_after_stop=True, chunk_bodies=chunk_bodies) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions",
                json=_mission_body(cn, "graceful stop test"),
                cookies=_auth_cookie(token),
            )
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")
            resp = client.post(
                f"/api/capture/missions/{mission_id}/stop",
                cookies=_auth_cookie(token),
            )
            assert resp.status_code == 200

            wait_task_state(cn, "stopped")
            wait_until(
                lambda: _latest_mission(cn).session_id is not None,
                message="graceful stop never finalized the partial capture",
            )
            mission = _latest_mission(cn)
            # A USER stop confirmed by the agent is a FINISHED capture:
            # the final aggregate is "completed", not "stopped".
            assert mission.state == "completed"
            session_row = _sessions_for_mission(mission_id)[0]

            # The mission API carries the finalized session's ACTUAL
            # filename (no extra API call needed by the UI).
            resp = client.get(
                f"/api/capture/missions/{mission_id}", cookies=_auth_cookie(token)
            )
            assert resp.status_code == 200
            assert resp.json()["session_id"] == session_row.id
            assert resp.json()["session_filename"] == session_row.filename

            # The session holds exactly the flushed partial chunk.
            expected = build_topology(
                parse_pcap_bytes(gzip.decompress(chunk_bodies[0])), "expected"
            )
            topo = client.get(f"/api/sessions/{session_row.id}").json()
            assert topo["stats"] == expected.model_dump()["stats"]

            # Audit: the release (arm phase, issue #16), the post-release
            # status(running) promotion, the stop request, AND its
            # confirmation (the status(stopped) frame is a REAL
            # transition: stopping -> stopped, recorded with the
            # user-stop provenance), then finalized.
            assert _audit_actions(mission_id) == [
                "mission_created",
                "mission_offered",
                "mission_accepted",
                "mission_released",
                "mission_status",
                "mission_stop_requested",
                "mission_status",
                "mission_finalized",
            ]
            confirmations = _audit_rows(mission_id, "mission_status")
            confirmed = confirmations[-1].detail
            assert confirmed["state"] == "stopped"
            assert confirmed["agent_status"] == "stopped"
            assert confirmed["user_stop"] is True

    def test_refused_mission_finalizes_without_a_session(self, finalize_env, user):
        """A refusal that makes every task terminal finalizes the (data
        free) mission without a session; the refusal code persists on the
        task detail."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="starting")
        dialer_module._handle_mission_refuse(
            cn, mission_id, "filter_not_allowed", "ports [22] not in approved list"
        )
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "failed"
        assert mission.finalized_at is not None
        assert mission.session_id is None
        assert _sessions_for_mission(mission_id) == []
        task = _latest_task(cn)
        assert task.state == "failed"
        assert task.agent_stats["refuse_code"] == "filter_not_allowed"
        assert task.agent_stats["refuse_detail"] == "ports [22] not in approved list"


# ── User-initiated stop -> the mission ends "completed" ─────────────────


class TestUserStopAggregateState:
    """A USER-initiated stop (the task was in the NV-internal "stopping"
    state) confirmed by the agent's terminal "stopped" report ends the
    mission "completed" — a finished capture, not an abnormal end. The
    task's own state stays the protocol-faithful "stopped"; the
    provenance lives on task.stopped_by_user (so the finalize recompute
    and every sweep retry re-derive the SAME aggregate) and in the
    confirmation audit detail (agent_status/user_stop)."""

    def test_user_stop_confirmed_via_status_frame(
        self, finalize_env, user
    ):
        """The real graceful-stop flow: mission_status(stopped) confirms
        the user stop (PROTOCOL.md §3 sends it BEFORE mission_complete),
        the aggregate lands "completed" and the finalize stamp agrees."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="stopping")
        dialer_module._handle_mission_status(
            cn, mission_id, {"state": "stopped", "detail": "stopped"}
        )
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "completed"
        task = _latest_task(cn)
        assert task.state == "stopped"  # protocol-faithful task state
        assert task.stopped_by_user is True
        # The finalize's own recompute stamps the SAME mapped state.
        finalized = _audit_rows(mission_id, "mission_finalized")
        assert len(finalized) == 1
        assert finalized[0].detail["state"] == "completed"
        confirmation = _audit_rows(mission_id, "mission_status")[-1].detail
        assert confirmation["state"] == "stopped"
        assert confirmation["agent_status"] == "stopped"
        assert confirmation["user_stop"] is True

    def test_user_stop_confirmed_via_complete_frame(
        self, finalize_env, user
    ):
        """mission_complete(state=stopped) as the FIRST terminal report
        (no prior stopped status reached NV) with the user stop in
        flight: same mapping, provenance on the mission_complete row."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="stopping")
        dialer_module._handle_mission_complete(
            cn,
            mission_id,
            {"state": "stopped", "detail": "stopped", "packets": 7, "bytes": 300},
        )
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "completed"
        task = _latest_task(cn)
        assert task.state == "stopped"
        assert task.stopped_by_user is True
        complete = _audit_rows(mission_id, "mission_complete")
        assert len(complete) == 1
        assert complete[0].detail["agent_status"] == "stopped"
        assert complete[0].detail["user_stop"] is True
        assert complete[0].detail["packets"] == 7

    def test_agent_initiated_stopped_without_user_stop_stays_stopped(
        self, finalize_env, user
    ):
        """A terminal "stopped" WITHOUT a user stop in flight (the task
        was "running" — the agent SIGTERM'd/panicked and reported
        stopped) keeps the aggregate "stopped": the abnormal path."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="running")
        dialer_module._handle_mission_status(
            cn, mission_id, {"state": "stopped", "detail": "agent_shutdown"}
        )
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "stopped"
        task = _latest_task(cn)
        assert task.state == "stopped"
        assert task.stopped_by_user is False
        confirmation = _audit_rows(mission_id, "mission_status")[-1].detail
        assert confirmation["state"] == "stopped"
        assert "user_stop" not in confirmation
        assert "agent_status" not in confirmation

    def test_abnormal_stopped_wins_over_user_stopped_task(
        self, finalize_env, user
    ):
        """Worst outcome wins within one mission: an agent-initiated
        "stopped" next to a user-stopped task keeps the aggregate
        "stopped" (the abnormal end is never hidden)."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="running")
        with SessionLocal() as session:
            extra = CaptureMissionTask(
                mission_id=mission_id,
                agent_cn=f"{cn}-b",
                filter_json={"proto": "tcp", "ports": [443], "capture_all": False},
                # Already confirmed: the USER stop for host B landed
                # earlier (mission still active on host A).
                state="stopped",
                stopped_by_user=True,
            )
            session.add(extra)
            session.commit()
        # Host A: stopped by the agent itself (no user stop in flight).
        dialer_module._handle_mission_status(
            cn, mission_id, {"state": "stopped", "detail": "agent_shutdown"}
        )
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "stopped"


# ── Orphan sweep (PROTOCOL.md §5) ───────────────────────────────────────


class TestOrphanSweep:
    def test_stale_agent_task_orphaned_and_partial_capture_finalized(
        self, finalize_env, user, monkeypatch
    ):
        """Connection dead beyond the threshold -> task ORPHANED, audit
        row, partial capture finalized into a session, status published."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="running")
        _ensure_agent(cn, status="offline")
        with SessionLocal() as session:
            agent = session.get(CaptureAgent, cn)
            agent.last_seen_at = datetime.now(UTC) - timedelta(
                seconds=settings.capture_orphan_threshold_sec + 60
            )
            session.commit()
        _store_chunk(mission_id, cn, 0, _chunk_gz([F_A_B]))
        _store_chunk(mission_id, cn, 1, _chunk_gz([F_B_C], base_ts=_BASE_TS + 1.0))

        published: list[tuple] = []
        monkeypatch.setattr(
            mission_live, "publish_status", lambda *args, **kw: published.append(args)
        )

        transitions = capture_lifecycle.run_orphan_sweep()
        # Mission-scoped: other tests' stale rows may legitimately be
        # swept too (shared DB) — this mission must be among them.
        assert {"mission_id": mission_id, "agent_cn": cn} in transitions

        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "orphaned"
        assert mission.ended_at is not None
        task = _latest_task(cn)
        assert task.state == "orphaned"

        # Partial capture (the 2 delivered chunks) finalized.
        assert mission.session_id is not None
        assert len(_sessions_for_mission(mission_id)) == 1

        orphaned = _audit_rows(mission_id, "mission_orphaned")
        assert len(orphaned) == 1
        assert orphaned[0].agent_cn == cn
        assert orphaned[0].detail["threshold_sec"] == (
            settings.capture_orphan_threshold_sec
        )
        assert len(_audit_rows(mission_id, "mission_finalized")) == 1

        # The orphan transition surfaced through the mission status events.
        assert any(
            args[0] == mission_id and args[1] == "orphaned" for args in published
        )

    def test_sweep_drops_terminal_arm_tombstone_spares_active(
        self, finalize_env, user
    ):
        """Delta review (issue #16): a mission terminalized PURELY by the
        sweep (vanished agent -> orphaned) never passes through a frame
        handler, so its arm-registry TOMBSTONE (the consumed arm phase
        kept to make re-arming impossible) would linger until process
        shutdown — one per such mission, unbounded on a long-lived NV.
        The sweep pass drops terminal tombstones and leaves ACTIVE arm
        phases (released=False) untouched."""
        u, _ = user

        # Mission 1: sweep-eligible (offline agent, stale last_seen) and
        # carrying a CONSUMED arm phase (tombstone).
        cn_orphan = _unique_cn()
        orphan_id = _make_mission(u.id, cn_orphan, task_state="running")
        _ensure_agent(cn_orphan, status="offline")
        with SessionLocal() as session:
            agent = session.get(CaptureAgent, cn_orphan)
            agent.last_seen_at = datetime.now(UTC) - timedelta(
                seconds=settings.capture_orphan_threshold_sec + 60
            )
            session.commit()
        assert ARM_REGISTRY.register(orphan_id, [cn_orphan]) is not None
        assert ARM_REGISTRY.claim_release(orphan_id) == frozenset()
        tombstone = ARM_REGISTRY.get(orphan_id)
        assert tombstone is not None and tombstone.released is True

        # Mission 2: NOT sweep-eligible (online agent, no stale criteria)
        # with an ACTIVE arm phase (released=False) — must survive the
        # cleanup untouched.
        cn_live = _unique_cn()
        live_id = _make_mission(u.id, cn_live, task_state="starting")
        _ensure_agent(cn_live, status="online")
        assert ARM_REGISTRY.register(live_id, [cn_live]) is not None

        capture_lifecycle.run_orphan_sweep()

        # The sweep terminalized mission 1 -> its tombstone is dropped.
        mission = _db_read(lambda s: s.get(CaptureMission, orphan_id))
        assert mission.state == "orphaned"
        assert ARM_REGISTRY.get(orphan_id) is None
        # The active arm phase survives the sweep cleanup untouched.
        active = ARM_REGISTRY.get(live_id)
        assert active is not None and active.released is False
        # Hygiene: this module's fixture does not reset the registry.
        ARM_REGISTRY.drop(live_id)

    def test_sweep_is_idempotent_and_spares_fresh_agents(self, finalize_env, user):
        """A second sweep run must not re-orphan or double-audit; an agent
        seen recently (within the threshold) is left alone."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="running")
        _ensure_agent(cn, status="online")
        with SessionLocal() as session:
            agent = session.get(CaptureAgent, cn)
            agent.last_seen_at = datetime.now(UTC) - timedelta(seconds=2)
            session.commit()

        assert capture_lifecycle.run_orphan_sweep() == []
        assert _latest_task(cn).state == "running"

        # Now the agent goes silent beyond the threshold; the first sweep
        # orphans, the second is a no-op (mission-scoped assertions — the
        # shared DB may hold other tests' stale rows).
        with SessionLocal() as session:
            agent = session.get(CaptureAgent, cn)
            agent.status = "offline"
            agent.last_seen_at = datetime.now(UTC) - timedelta(
                seconds=settings.capture_orphan_threshold_sec + 10
            )
            session.commit()
        mine = [
            t
            for t in capture_lifecycle.run_orphan_sweep()
            if t["mission_id"] == mission_id
        ]
        assert len(mine) == 1
        assert not [
            t
            for t in capture_lifecycle.run_orphan_sweep()
            if t["mission_id"] == mission_id
        ]
        assert len(_audit_rows(mission_id, "mission_orphaned")) == 1

    def test_capture_window_expired_online_agent_orphaned(
        self, finalize_env, user
    ):
        """Sweep criterion (ii), the live-bug regression: an ONLINE agent
        whose mission's capture window ended long ago without a
        completion report (the agent restarted and no longer knows the
        mission) must be orphaned by the sweep — not just silently
        tolerated because the connection looks healthy."""
        u, _ = user
        cn = _unique_cn()
        now = datetime.now(UTC)
        threshold = settings.capture_orphan_threshold_sec
        started = now - timedelta(seconds=2 * threshold + 300)
        mission_id = _make_mission(
            u.id,
            cn,
            task_state="running",
            started_at=started,
            requested_duration_sec=300,
        )
        _ensure_agent(cn, status="online")
        with SessionLocal() as session:
            agent = session.get(CaptureAgent, cn)
            agent.last_seen_at = now  # fresh hello: looks perfectly healthy
            session.commit()

        mine = [
            t
            for t in capture_lifecycle.run_orphan_sweep()
            if t["mission_id"] == mission_id
        ]
        assert mine == [{"mission_id": mission_id, "agent_cn": cn}]
        task = _latest_task(cn)
        assert task.state == "orphaned"
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "orphaned"
        assert mission.ended_at is not None
        orphaned = _audit_rows(mission_id, "mission_orphaned")
        assert len(orphaned) == 1
        assert orphaned[0].detail["reason"] == "capture_window_expired"

    def test_unconfirmed_stop_online_agent_orphaned(self, finalize_env, user):
        """Sweep criterion (iii): a task stuck in "stopping" past the
        threshold while its agent stays ONLINE (the agent lost/never had
        the mission — e.g. the pre-FIX-A agent answering an unknown stop
        with an audit event only) must be orphaned regardless of
        connectivity."""
        u, _ = user
        cn = _unique_cn()
        now = datetime.now(UTC)
        threshold = settings.capture_orphan_threshold_sec
        mission_id = _make_mission(
            u.id,
            cn,
            task_state="stopping",
            stop_requested_at=now - timedelta(seconds=threshold + 60),
        )
        _ensure_agent(cn, status="online")
        with SessionLocal() as session:
            agent = session.get(CaptureAgent, cn)
            agent.last_seen_at = now
            session.commit()

        mine = [
            t
            for t in capture_lifecycle.run_orphan_sweep()
            if t["mission_id"] == mission_id
        ]
        assert mine == [{"mission_id": mission_id, "agent_cn": cn}]
        task = _latest_task(cn)
        assert task.state == "orphaned"
        orphaned = _audit_rows(mission_id, "mission_orphaned")
        assert len(orphaned) == 1
        assert orphaned[0].detail["reason"] == "stop_unconfirmed"

    def test_sweep_spares_online_agent_missions_within_window(
        self, finalize_env, user
    ):
        """Connectivity-independent criteria must be conservative: a
        running task whose capture window is still open, and a stopping
        task younger than the threshold, stay untouched while the agent
        is online."""
        u, _ = user
        now = datetime.now(UTC)
        cn_running = _unique_cn()
        running_id = _make_mission(
            u.id,
            cn_running,
            task_state="running",
            started_at=now - timedelta(seconds=60),
            requested_duration_sec=300,
        )
        cn_stopping = _unique_cn()
        stopping_id = _make_mission(
            u.id,
            cn_stopping,
            task_state="stopping",
            stop_requested_at=now - timedelta(seconds=5),
        )
        for cn in (cn_running, cn_stopping):
            _ensure_agent(cn, status="online")
            with SessionLocal() as session:
                agent = session.get(CaptureAgent, cn)
                agent.last_seen_at = now
                session.commit()

        mine = [
            t
            for t in capture_lifecycle.run_orphan_sweep()
            if t["mission_id"] in (running_id, stopping_id)
        ]
        assert mine == []
        assert _latest_task(cn_running).state == "running"
        assert _latest_task(cn_stopping).state == "stopping"
        assert len(_audit_rows(running_id, "mission_orphaned")) == 0
        assert len(_audit_rows(stopping_id, "mission_orphaned")) == 0

    def test_sweep_never_touches_terminal_tasks(self, finalize_env, user):
        """Completed/stopped tasks are terminal: even with a long-expired
        capture window and a reachable agent they are never candidates
        for the sweep."""
        u, _ = user
        now = datetime.now(UTC)
        started = now - timedelta(seconds=2 * settings.capture_orphan_threshold_sec + 300)
        cn_completed = _unique_cn()
        completed_id = _make_mission(
            u.id,
            cn_completed,
            task_state="completed",
            started_at=started,
            requested_duration_sec=300,
        )
        cn_stopped = _unique_cn()
        stopped_id = _make_mission(
            u.id,
            cn_stopped,
            task_state="stopped",
            started_at=started,
            requested_duration_sec=300,
            stop_requested_at=now
            - timedelta(seconds=settings.capture_orphan_threshold_sec + 60),
        )
        for cn in (cn_completed, cn_stopped):
            _ensure_agent(cn, status="online")
            with SessionLocal() as session:
                agent = session.get(CaptureAgent, cn)
                agent.last_seen_at = now
                session.commit()

        mine = [
            t
            for t in capture_lifecycle.run_orphan_sweep()
            if t["mission_id"] in (completed_id, stopped_id)
        ]
        assert mine == []
        assert _latest_task(cn_completed).state == "completed"
        assert _latest_task(cn_stopped).state == "stopped"
        assert len(_audit_rows(completed_id, "mission_orphaned")) == 0
        assert len(_audit_rows(stopped_id, "mission_orphaned")) == 0

    def test_sweep_retries_unfinalized_terminal_missions(
        self, finalize_env, user, monkeypatch
    ):
        """A terminal mission whose earlier finalize attempt failed
        (mission_finalize_failed) is picked up by the sweep's retry scan —
        throttled by the failure backoff (no audit spam)."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn)  # completed task -> terminal
        _store_chunk(mission_id, cn, 0, _chunk_gz([F_A_B]))
        real_build = capture_lifecycle._build_merged_capture

        def failing_build(candidate):
            if candidate == mission_id:
                raise RuntimeError("simulated storage failure")
            return real_build(candidate)

        monkeypatch.setattr(capture_lifecycle, "_build_merged_capture", failing_build)
        with pytest.raises(RuntimeError):
            capture_lifecycle.finalize_mission(mission_id)
        assert _db_read(lambda s: s.get(CaptureMission, mission_id)).finalized_at is None
        assert len(_audit_rows(mission_id, "mission_finalize_failed")) == 1

        # Sweep with the failure still in place: the backoff suppresses
        # both the retry and the audit spam.
        capture_lifecycle.run_orphan_sweep()
        assert _db_read(lambda s: s.get(CaptureMission, mission_id)).finalized_at is None
        assert len(_audit_rows(mission_id, "mission_finalize_failed")) == 1

        # Backoff cleared -> the sweep's retry scan finalizes it for real.
        monkeypatch.setattr(capture_lifecycle, "_build_merged_capture", real_build)
        capture_lifecycle._finalize_backoff[mission_id] = 0.0
        capture_lifecycle.run_orphan_sweep()
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.session_id is not None
        assert len(_sessions_for_mission(mission_id)) == 1


class TestStrandedAggregateHeal:
    """The sweep's blind spot: a mission whose tasks are ALL terminal
    while its stored aggregate never followed (state still "running"/
    "pending") is invisible to the task-driven orphan criteria (no
    orphanable task left) AND to the terminal-state retry scan (state
    not terminal) — it never finalizes, keeps its chunks and haunts the
    UI as a zombie (field evidence: a mission stranded "running" with
    both tasks "stopped" for hours). The sweep must settle such an
    aggregate and finalize the mission through the retry path, while
    never touching normally-queued missions."""

    def test_stranded_running_mission_with_all_tasks_stopped_heals(
        self, finalize_env, user, monkeypatch, caplog
    ):
        """One sweep pass heals the stranded aggregate: state settles
        terminal, the mission finalizes into a session, and the recovery
        is visible (WARNING log + live-feed status). The task itself is
        never orphaned; the finalized mission is retention-eligible."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="stopped")
        _stranded(mission_id, "running")
        _store_chunk(mission_id, cn, 0, _chunk_gz([F_A_B]))

        published: list[tuple] = []
        monkeypatch.setattr(
            mission_live, "publish_status", lambda *args, **kw: published.append(args)
        )

        caplog.set_level(logging.WARNING)
        transitions = capture_lifecycle.run_orphan_sweep()
        assert [t for t in transitions if t["mission_id"] == mission_id] == []

        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "stopped"
        assert mission.ended_at is not None
        assert mission.finalized_at is not None
        assert mission.session_id is not None
        assert _latest_task(cn).state == "stopped"  # task untouched
        assert len(_sessions_for_mission(mission_id)) == 1
        # No orphaning happened — the task was never a sweep candidate.
        assert _audit_rows(mission_id, "mission_orphaned") == []
        assert len(_audit_rows(mission_id, "mission_finalized")) == 1
        # The heal surfaced on the live feed and as a WARNING naming the
        # mission and the healed transition (recovery path).
        assert any(
            args[0] == mission_id and args[1] == "stopped" for args in published
        )
        assert any(
            record.levelno == logging.WARNING
            and mission_id in record.getMessage()
            and "running" in record.getMessage()
            and "stopped" in record.getMessage()
            for record in caplog.records
        )

        # Finalized => retention-eligible: past the retention horizon the
        # raw chunk files are removable (the session holds the capture).
        monkeypatch.setattr(settings, "capture_retention_days", 1)
        with SessionLocal() as session:
            row = session.get(CaptureMission, mission_id)
            row.ended_at = datetime.now(UTC) - timedelta(days=2)
            session.commit()
        with SessionLocal() as db:
            pruned = capture_lifecycle.sweep_capture_artifacts(db)
        assert pruned["missions"] == [mission_id]
        assert not list(
            (settings.capture_chunks_dir / mission_id).glob("**/*.pcap.gz")
        )

    def test_fresh_pending_mission_with_all_pending_tasks_untouched(
        self, finalize_env, user
    ):
        """A freshly created mission (state pending, all tasks pending)
        is NORMAL — queued, not yet dispatched. The heal must never touch
        it (pending is an active task state, not a terminal one)."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="pending")
        # No agent row at all: the harshest sweep conditions must still
        # leave a queued mission alone.
        capture_lifecycle.run_orphan_sweep()
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "pending"
        assert mission.finalized_at is None
        assert mission.session_id is None
        assert mission.ended_at is None
        assert _latest_task(cn).state == "pending"
        assert _audit_rows(mission_id, "mission_finalized") == []
        assert _audit_rows(mission_id, "mission_orphaned") == []

    def test_pending_mission_with_mixed_pending_and_terminal_tasks_untouched(
        self, finalize_env, user
    ):
        """A pending aggregate with one terminal and one still-pending
        task is Bug-1 territory (dispatch keeps offering the pending
        task) — not all tasks are terminal, so the heal must not settle
        it."""
        u, _ = user
        mission_id = _make_mission_tasks(
            u.id, mission_state="pending", task_states=["completed", "pending"]
        )
        capture_lifecycle.run_orphan_sweep()
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "pending"
        assert mission.finalized_at is None
        assert mission.session_id is None
        states = _db_read(
            lambda s: sorted(
                t.state
                for t in s.query(CaptureMissionTask)
                .filter_by(mission_id=mission_id)
                .all()
            )
        )
        assert states == ["completed", "pending"]
        assert _audit_rows(mission_id, "mission_finalized") == []
        assert _audit_rows(mission_id, "mission_orphaned") == []

    def test_healed_finalize_failure_honours_backoff(
        self, finalize_env, user, monkeypatch
    ):
        """A stranded mission whose heal-finalize FAILS must not be
        re-attempted on the next 15 s pass: the failure records the
        FINALIZE_RETRY_BACKOFF_SEC backoff (same mechanism as the retry
        scan) and a later pass finalizes it once the backoff clears."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn, task_state="stopped")
        _stranded(mission_id, "running")
        _store_chunk(mission_id, cn, 0, _chunk_gz([F_A_B]))
        real_build = capture_lifecycle._build_merged_capture

        def failing_build(candidate):
            if candidate == mission_id:
                raise RuntimeError("simulated storage failure")
            return real_build(candidate)

        # Pass 1: the heal settles the aggregate and the finalize fails.
        monkeypatch.setattr(capture_lifecycle, "_build_merged_capture", failing_build)
        capture_lifecycle.run_orphan_sweep()
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "stopped"
        assert mission.finalized_at is None
        assert len(_audit_rows(mission_id, "mission_finalize_failed")) == 1

        # Pass 2 (15 s later): the backoff suppresses the retry — no
        # second attempt (no new failure audit), no session.
        monkeypatch.setattr(capture_lifecycle, "_build_merged_capture", real_build)
        capture_lifecycle.run_orphan_sweep()
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.finalized_at is None
        assert len(_audit_rows(mission_id, "mission_finalize_failed")) == 1

        # Backoff cleared -> a later pass finalizes it for real.
        capture_lifecycle._finalize_backoff[mission_id] = 0.0
        capture_lifecycle.run_orphan_sweep()
        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.session_id is not None
        assert len(_sessions_for_mission(mission_id)) == 1


# ── Stop force-settle (issue #21: the route's stop tail) ────────────────


class TestStopForceSettle:
    """Stopping a mission whose stored aggregate is stranded ACTIVE while
    every task is ALREADY terminal (the #19 race shape) force-settles the
    aggregate and runs the shared finalize tail in the stop route — the
    stored chunks become a standard session exactly like a
    mission_complete finalization. The sweep heal covers the same shape
    asynchronously (within 15 s); the stop call itself must behave
    honestly."""

    def test_stop_settles_stranded_mission_into_session(
        self, finalize_env, client, user
    ):
        u, token = user
        mission_id = _make_mission_tasks(
            u.id, mission_state="running", task_states=["stopped"]
        )
        cn = _db_read(
            lambda s: s.query(CaptureMissionTask)
            .filter_by(mission_id=mission_id)
            .one()
            .agent_cn
        )
        chunk = _chunk_gz([F_A_B])
        _store_chunk(mission_id, cn, 0, chunk)

        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
        )
        assert resp.status_code == 200
        assert resp.json()["state"] == "stopped"
        session_id = resp.json()["session_id"]
        assert session_id

        mission = _db_read(lambda s: s.get(CaptureMission, mission_id))
        assert mission.state == "stopped"
        assert mission.ended_at is not None
        assert mission.finalized_at is not None
        assert mission.session_id == session_id
        assert _latest_task(cn).state == "stopped"  # task untouched
        assert _audit_actions(mission_id) == [
            "mission_stop_requested",
            "mission_finalized",
        ]
        # The session holds exactly the stored chunk (the shared merge +
        # standard-session pipeline, same assertions as the loopback
        # graceful-stop finalization).
        expected = build_topology(
            parse_pcap_bytes(gzip.decompress(chunk)), "expected"
        )
        topo = client.get(f"/api/sessions/{session_id}").json()
        assert topo["stats"] == expected.model_dump()["stats"]


# ── Retention (capture_retention_days) ──────────────────────────────────


class TestRetentionSweep:
    def test_expired_finalized_mission_loses_chunk_files(
        self, finalize_env, user, monkeypatch
    ):
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn)
        _store_chunk(mission_id, cn, 0, _chunk_gz([F_A_B]))
        outcome = capture_lifecycle.finalize_mission(mission_id)
        assert outcome["session_id"]
        monkeypatch.setattr(settings, "capture_retention_days", 1)
        with SessionLocal() as session:
            mission = session.get(CaptureMission, mission_id)
            mission.ended_at = datetime.now(UTC) - timedelta(days=2)
            session.commit()

        mission_dir = settings.capture_chunks_dir / mission_id
        assert list(mission_dir.glob("**/*.pcap.gz"))  # files exist before

        with SessionLocal() as db:
            pruned = capture_lifecycle.sweep_capture_artifacts(db)
        assert pruned["missions"] == [mission_id]
        assert pruned["files_removed"] == 1
        assert not list(mission_dir.glob("**/*.pcap.gz"))
        # topology.json (persisted live graph) and the chunk rows stay —
        # the mission's final live view and counters keep working.
        assert (mission_dir / "topology.json").exists()
        with SessionLocal() as session:
            assert (
                session.query(CaptureChunk).filter_by(mission_id=mission_id).count()
                == 1
            )
        # One audit row for the prune.
        assert len(_audit_rows(mission_id, "capture_artifacts_pruned")) == 1
        # Second run: nothing left to remove, no new audit row.
        with SessionLocal() as db:
            again = capture_lifecycle.sweep_capture_artifacts(db)
        assert again["files_removed"] == 0
        assert len(_audit_rows(mission_id, "capture_artifacts_pruned")) == 1

    def test_infinite_retention_removes_nothing(self, finalize_env, user, monkeypatch):
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn)
        _store_chunk(mission_id, cn, 0, _chunk_gz([F_A_B]))
        capture_lifecycle.finalize_mission(mission_id)
        monkeypatch.setattr(settings, "capture_retention_days", 0)
        with SessionLocal() as db:
            pruned = capture_lifecycle.sweep_capture_artifacts(db)
        assert pruned == {"missions": [], "files_removed": 0}
        assert list((settings.capture_chunks_dir / mission_id).glob("**/*.pcap.gz"))

    def test_unfinalized_missions_are_never_pruned(
        self, finalize_env, user, monkeypatch
    ):
        """Without a session the raw chunks are the ONLY copy — retention
        must not touch them even when the mission is ancient."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn)
        _store_chunk(mission_id, cn, 0, _chunk_gz([F_A_B]))
        monkeypatch.setattr(settings, "capture_retention_days", 1)
        with SessionLocal() as session:
            mission = session.get(CaptureMission, mission_id)
            mission.ended_at = datetime.now(UTC) - timedelta(days=30)
            session.commit()
        with SessionLocal() as db:
            pruned = capture_lifecycle.sweep_capture_artifacts(db)
        assert pruned["files_removed"] == 0
        assert list((settings.capture_chunks_dir / mission_id).glob("**/*.pcap.gz"))


# ── Streaming finalize (issue #17: the OOM root cause) ──────────────────


# Classic pcap global header (little endian, linktype 1 = Ethernet) for
# the raw struct-packed big chunks below (scapy's PcapWriter is far too
# slow for the CI-scaled ~90 MiB mission the memory pin needs).
_PCAP_GLOBAL_HEADER = struct.pack("<IHHiiii", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)


def _big_chunk_gz(
    frames: list[tuple[str, str, int]], base_ts: float, step: float = 0.01
) -> bytes:
    """A gzipped classic pcap carrying one REAL-size UDP/IP frame per
    (src_ip, dst_ip, payload_len) tuple, built with raw struct packing
    (byte-deterministic; explicit per-packet timestamps)."""
    blocks = [_PCAP_GLOBAL_HEADER]
    ts = base_ts
    for src_ip, dst_ip, payload_len in frames:
        frame = (
            b"\xaa\xbb\xcc\x00\x00\x01" + b"\xaa\xbb\xcc\x00\x00\x02" + b"\x08\x00"
            + struct.pack(
                "!BBHHHBBH4s4s",
                0x45,
                0,
                20 + 8 + payload_len,
                1,
                0x4000,
                64,
                17,
                0,
                bytes(int(part) for part in src_ip.split(".")),
                bytes(int(part) for part in dst_ip.split(".")),
            )
            + struct.pack("!HHHH", 50000, 443, 8 + payload_len, 0)
            + bytes(payload_len)
        )
        blocks.append(
            struct.pack(
                "<IIII", int(ts), int((ts % 1) * 1_000_000), len(frame), len(frame)
            )
        )
        blocks.append(frame)
        ts += step
    return gzip.compress(b"".join(blocks), 1)


def _ttl_chunk_gz(
    frames: list[tuple[str, str, int]], base_ts: float
) -> bytes:
    """A gzipped classic pcap with one UDP frame per (src_ip, dst_ip, ttl)
    — explicit per-packet TTLs, for the majority-TTL tie fixture (the
    generic MAC carries no OUI signal, so the TTL rule alone classifies
    the source)."""
    buf = io.BytesIO()
    writer = PcapWriter(buf, linktype=1, sync=True)
    ts = base_ts
    for src_ip, dst_ip, ttl in frames:
        pkt = (
            Ether(src=_MAC_GENERIC, dst=_MAC_GENERIC)
            / IP(src=src_ip, dst=dst_ip, ttl=ttl)
            / UDP(sport=51000, dport=9090)
            / Raw(b"payload")
        )
        pkt.time = ts
        writer.write(pkt)
        ts += 0.1
    writer.flush()
    return gzip.compress(buf.getvalue(), mtime=0)


def _make_mission_agents(
    owner_id: str, agent_cns: list[str], *, task_state: str = "completed"
) -> str:
    """A mission with one task per given agent CN, all in the same
    (terminal by default) state — the multi-host shape the streaming
    finalize tests need."""
    with SessionLocal() as session:
        mission = CaptureMission(
            owner_user_id=owner_id,
            reason="streaming finalize test",
            state=task_state,
        )
        session.add(mission)
        session.flush()
        for cn in agent_cns:
            session.add(
                CaptureMissionTask(
                    mission_id=mission.id,
                    agent_cn=cn,
                    filter_json={
                        "proto": "tcp",
                        "ports": [443],
                        "capture_all": False,
                    },
                    state=task_state,
                )
            )
        session.commit()
        return mission.id


def _legacy_finalize_topology(bodies: list[tuple[str, int, bytes]]):
    """The PRE-streaming finalize pipeline, kept test-side as the parity
    reference (issue #17): decompress the chunks, merge them with the
    same merge_pcaps entry point, read the whole merged capture into
    RAM, parse it to a full packet list and build_topology over it. The
    streaming session must be indistinguishable from this output."""
    with tempfile.TemporaryDirectory() as tmp_name:
        inputs = []
        for agent_cn, seq, gz in bodies:  # (agent_cn, seq) merge order
            temp = Path(tmp_name) / f"{agent_cn}-{seq:08d}.pcap"
            temp.write_bytes(gzip.decompress(gz))
            inputs.append(temp)
        if len(inputs) == 1:
            merged_bytes = inputs[0].read_bytes()
        else:
            out = Path(tmp_name) / "merged.pcapng"
            pcap_merge.merge_pcaps(inputs, out)
            merged_bytes = out.read_bytes()
        packets = parse_pcap_bytes(merged_bytes)
    return build_topology(packets, "expected")


class TestStreamingFinalize:
    def test_finalize_memory_stays_far_below_merged_size(
        self, finalize_env, user
    ):
        """THE regression pin for the POC OOM (issue #17): a large
        synthetic mission (3 agents x 15 ~2 MiB chunks ≈ 90 MiB merged)
        finalized under tracemalloc peaks far below the merged size. The
        pre-streaming pipeline held the FULL merged capture
        (merged_bytes = out.read_bytes()) PLUS the complete parsed packet
        list (each entry keeping its frame bytes) — several times the
        capture in RAM, which OOM-killed the 1 Gi pod."""
        u, _ = user
        agents = [_unique_cn() for _ in range(3)]
        mission_id = _make_mission_agents(u.id, agents)
        hosts = ("10.200.0.5", "10.200.0.9", "10.200.0.7")
        chunk_count = 15
        packets_per_chunk = 256
        payload_len = 8032  # ~2 MiB of pcap per chunk after record headers
        for agent_index, cn in enumerate(agents):
            for seq in range(chunk_count):
                base = _BASE_TS + agent_index * 0.001 + seq * 100.0
                frames = [
                    (
                        hosts[(i + agent_index) % 3],
                        hosts[(i + agent_index + 1) % 3],
                        payload_len,
                    )
                    for i in range(packets_per_chunk)
                ]
                _store_chunk(mission_id, cn, seq, _big_chunk_gz(frames, base))

        tracemalloc.start()
        try:
            outcome = capture_lifecycle.finalize_mission(mission_id)
            current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert outcome["status"] == "finalized"
        assert outcome["session_id"]

        row = _sessions_for_mission(mission_id)[0]
        merged_path = Path(row.pcap_path)
        assert merged_path.exists()
        merged_bytes = merged_path.stat().st_size
        # The pin is meaningful only if the mission really is large.
        assert merged_bytes >= 50 * 1024 * 1024
        # Peak Python allocation must stay FAR below the merged size (the
        # old pipeline peaked at merged_bytes + the full packet list).
        assert peak < merged_bytes * 0.25, (
            f"finalize peaked at {peak} bytes "
            f"({peak / merged_bytes:.1%} of the {merged_bytes}-byte merged capture)"
        )
        # The session is complete: every packet of every chunk counted.
        assert row.total_packets == chunk_count * packets_per_chunk * len(agents)
        assert row.file_checksum == capture_lifecycle._sha256_file(merged_path)

    def test_streaming_finalize_matches_legacy_pipeline(
        self, finalize_env, user
    ):
        """Parity: the streaming session's topology equals the
        PRE-streaming pipeline's output (reference kept test-side,
        _legacy_finalize_topology) for the same chunks — including the
        cross-agent timestamp interleaving the chronological merge
        produces."""
        u, _ = user
        cn_a, cn_b = _unique_cn(), _unique_cn()
        mission_id = _make_mission_agents(u.id, [cn_a, cn_b])
        bodies = [
            (cn_a, 0, _chunk_gz([F_A_B] * 2)),
            (cn_a, 1, _chunk_gz([F_B_C] * 3, base_ts=_BASE_TS + 1.0)),
            (cn_b, 0, _chunk_gz([F_A_C], base_ts=_BASE_TS + 0.5)),
            (cn_b, 1, _chunk_gz([Flow("10.0.0.7", "10.0.0.5")], base_ts=_BASE_TS + 1.5)),
        ]
        for cn, seq, gz in bodies:
            _store_chunk(mission_id, cn, seq, gz)

        outcome = capture_lifecycle.finalize_mission(mission_id)
        assert outcome["status"] == "finalized"
        row = _sessions_for_mission(mission_id)[0]

        expected = _legacy_finalize_topology(bodies).model_dump()
        doc = json.loads(Path(row.topology_json_path).read_text(encoding="utf-8"))
        assert _sorted_elements(doc["elements"]) == _sorted_elements(
            expected["elements"]
        )
        assert doc["stats"] == expected["stats"]

    def test_real_fixture_capture_finalizes_streaming(
        self, finalize_env, user, client
    ):
        """Engine check on REAL capture data (test_drop.pcapng, issue #17):
        the fixture re-encoded as two classic-pcap chunks (PROTOCOL.md §7)
        finalizes through the streaming pipeline into exactly the topology
        build_topology produces for the same bytes, and the session's
        packet table (served from the stored blob per query — never an
        in-memory packet list) holds every fixture packet."""
        from conftest import require_fixture_pcap

        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission_agents(u.id, [cn])
        fixture = require_fixture_pcap()
        with PcapReader(str(fixture)) as reader:
            fixture_packets = list(reader)
        assert len(fixture_packets) >= 4  # a real capture, not a trivial one

        # Two chunks: even-indexed packets, then odd-indexed ones.
        chunks = [fixture_packets[0::2], fixture_packets[1::2]]
        for seq, chunk_packets in enumerate(chunks):
            buf = io.BytesIO()
            writer = PcapWriter(buf, linktype=1, sync=True)
            for pkt in chunk_packets:
                writer.write(pkt)
            writer.flush()
            _store_chunk(mission_id, cn, seq, gzip.compress(buf.getvalue(), mtime=0))

        outcome = capture_lifecycle.finalize_mission(mission_id)
        assert outcome["status"] == "finalized"
        row = _sessions_for_mission(mission_id)[0]

        expected = build_topology(parse_pcap_bytes(fixture.read_bytes()), "expected")
        doc = json.loads(Path(row.topology_json_path).read_text(encoding="utf-8"))
        expected_dict = expected.model_dump()
        assert _sorted_elements(doc["elements"]) == _sorted_elements(
            expected_dict["elements"]
        )
        assert doc["stats"] == expected_dict["stats"]
        assert doc["stats"]["totalPackets"] == len(fixture_packets)

        # The finalized session is browsable with the standard tooling:
        # the packet table is served from the stored blob per query.
        resp = client.get(f"/api/sessions/{row.id}/packets")
        assert resp.status_code == 200
        assert resp.json()["total"] == len(fixture_packets)

    def test_streaming_finalize_parity_self_traffic_and_ttl_ties(
        self, finalize_env, user
    ):
        """Parity on the two shapes the 2026-12-13 standards review found
        divergent between the streamed fold (mission_live primitives) and
        the reference build_topology engine:

        (a) SELF-TRAFFIC (the host talking to itself on a captured port,
        here DNS/53): build_topology skips the packet before the protocol
        counter (topology.py's `continue` path), so stats.protocols must
        not list its protocol — while still counting it in
        totalPackets/totalBytes/node stats like the reference does;

        (b) TIED MAJORITY TTL ordered 128-first: classify_all (the build
        engine) keeps packet-order ttl_values, so the first-seen value
        wins the Counter tie and a tied 128/64 host classifies "client";
        the streamed classification must keep first-seen order too (no
        pre-sort — a sort made the same host classify "unknown")."""
        u, _ = user
        cn_a, cn_b = _unique_cn(), _unique_cn()
        mission_id = _make_mission_agents(u.id, [cn_a, cn_b])
        self_flow = Flow("10.0.0.5", "10.0.0.5", dport=53)  # self-traffic: DNS
        bodies = [
            (cn_a, 0, _chunk_gz([F_A_B, F_A_B])),
            (cn_a, 1, _chunk_gz([self_flow], base_ts=_BASE_TS + 1.0)),
            (
                cn_b,
                0,
                _ttl_chunk_gz(
                    [("10.0.0.8", "10.0.0.5", 128), ("10.0.0.8", "10.0.0.5", 64)],
                    base_ts=_BASE_TS + 0.5,
                ),
            ),
        ]
        for cn, seq, gz in bodies:
            _store_chunk(mission_id, cn, seq, gz)

        outcome = capture_lifecycle.finalize_mission(mission_id)
        assert outcome["status"] == "finalized"
        row = _sessions_for_mission(mission_id)[0]

        expected = _legacy_finalize_topology(bodies).model_dump()
        doc = json.loads(Path(row.topology_json_path).read_text(encoding="utf-8"))
        # (a) the self-traffic DNS packet is excluded from protocol counts
        # (but present in totals: 2 + 2 UDP + 1 self = 5 packets).
        assert doc["stats"]["protocols"] == {"UDP": 4}
        assert "DNS" not in doc["stats"]["protocols"]
        assert doc["stats"]["totalPackets"] == 5
        # (b) the tied-TTL host classifies from FIRST-SEEN ttl order
        # (128 first -> majority 128 -> "client"), matching the reference.
        nodes = {n["data"]["id"]: n["data"] for n in doc["elements"]["nodes"]}
        expected_nodes = {
            n["data"]["id"]: n["data"] for n in expected["elements"]["nodes"]
        }
        assert nodes["10.0.0.8"]["type"] == expected_nodes["10.0.0.8"]["type"]
        assert nodes["10.0.0.8"]["type"] == "client"
        # Full-document parity: everything else aggregates identically.
        assert _sorted_elements(doc["elements"]) == _sorted_elements(
            expected["elements"]
        )
        assert doc["stats"] == expected["stats"]

    def test_single_chunk_finalize_keeps_original_bytes(
        self, finalize_env, user
    ):
        """Single-chunk semantics unchanged (same rule as single-file
        uploads): the stored blob is a byte-identical copy of the
        decompressed chunk in its original .pcap format — now streamed
        through the pcap store's temp slot instead of a full read into
        RAM (issue #17)."""
        u, _ = user
        cn = _unique_cn()
        mission_id = _make_mission(u.id, cn)
        gz = _chunk_gz([F_A_B, F_B_C])
        raw = gzip.decompress(gz)
        _store_chunk(mission_id, cn, 0, gz)

        outcome = capture_lifecycle.finalize_mission(mission_id)
        assert outcome["status"] == "finalized"
        row = _sessions_for_mission(mission_id)[0]
        assert row.pcap_path.endswith(".pcap")
        assert Path(row.pcap_path).read_bytes() == raw

        expected = build_topology(parse_pcap_bytes(raw), "expected")
        doc = json.loads(Path(row.topology_json_path).read_text(encoding="utf-8"))
        assert _sorted_elements(doc["elements"]) == _sorted_elements(
            expected.model_dump()["elements"]
        )
        assert doc["stats"] == expected.model_dump()["stats"]

    def test_forced_scapy_fallback_streams_and_finalizes(
        self, finalize_env, user, monkeypatch
    ):
        """No mergecap (shared hosting): the STREAMING scapy fallback
        merge produces a valid capture the parser can read and a session
        whose topology matches the legacy pipeline for the same chunks."""
        monkeypatch.setattr(pcap_merge, "find_mergecap", lambda: None)
        u, _ = user
        cn_a, cn_b = _unique_cn(), _unique_cn()
        mission_id = _make_mission_agents(u.id, [cn_a, cn_b])
        bodies = [
            (cn_a, 0, _chunk_gz([F_A_B] * 2)),
            (cn_a, 1, _chunk_gz([F_A_C] * 2, base_ts=_BASE_TS + 1.0)),
            (cn_b, 0, _chunk_gz([F_B_C], base_ts=_BASE_TS + 0.5)),
            (cn_b, 1, _chunk_gz([Flow("10.0.0.7", "10.0.0.5")], base_ts=_BASE_TS + 1.5)),
        ]
        for cn, seq, gz in bodies:
            _store_chunk(mission_id, cn, seq, gz)

        outcome = capture_lifecycle.finalize_mission(mission_id)
        assert outcome["status"] == "finalized"
        finalized = _audit_rows(mission_id, "mission_finalized")
        assert len(finalized) == 1
        assert finalized[0].detail["merge_method"] == "scapy"

        row = _sessions_for_mission(mission_id)[0]
        # The merged fallback output is a valid capture for the parser.
        packets = parse_pcap(Path(row.pcap_path))
        assert len(packets) == 6

        expected = _legacy_finalize_topology(bodies).model_dump()
        doc = json.loads(Path(row.topology_json_path).read_text(encoding="utf-8"))
        assert _sorted_elements(doc["elements"]) == _sorted_elements(
            expected["elements"]
        )
        assert doc["stats"] == expected["stats"]
