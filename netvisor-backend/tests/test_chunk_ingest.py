"""Chunk ingest service tests (slice 3 milestone A).

Direct exercises of src.services.chunk_ingest (no dialer): payload
parsing per PROTOCOL.md section 4, persist-then-ack outcomes, the
(mission_id, agent_cn, seq) idempotency anchor, duplicate / unknown-
mission handling and the audit trail. Chunk bodies are REAL gzipped
classic-pcap files (PROTOCOL.md section 7) built with struct.
"""

import gzip
import hashlib
import struct
import uuid
from pathlib import Path

import pytest

from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import CaptureAudit, CaptureChunk, CaptureMission, User
from src.services import chunk_ingest
from src.services.chunk_ingest import ChunkPayloadError, MissionChunkStats


def _pcap_gz(n_packets: int = 2) -> bytes:
    """A tiny classic pcap, gzipped (PROTOCOL.md section 7): little-endian
    magic d4 c3 b2 a1 on disk, version 2.4, LINKTYPE_ETHERNET, microsecond
    timestamps. mtime=0 keeps the bytes deterministic so conflicting-
    payload tests can craft provably different captures."""
    header = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    body = b""
    for i in range(n_packets):
        frame = (
            b"\xaa\xbb\xcc\xdd\xee\xff"
            + b"\x11\x22\x33\x44\x55\x66"
            + struct.pack(">H", 0x0800)
            + b"payload-%d" % i
        )
        body += struct.pack("<IIII", 1764800000 + i, 0, len(frame), len(frame)) + frame
    return gzip.compress(header + body, mtime=0)


def _payload(mission_id: str, seq: int, gzip_data: bytes | None = None) -> bytes:
    """Wire-shaped chunk payload: id_len u8 | mission_id | seq uint32 BE | gz."""
    ident = mission_id.encode("utf-8")
    return (
        struct.pack(">B", len(ident)) + ident + struct.pack(">I", seq) + (gzip_data or _pcap_gz())
    )


@pytest.fixture()
def ingest_env(tmp_path, monkeypatch):
    """Isolated chunk dir + clean stats + one owned mission per test."""
    monkeypatch.setattr(settings, "capture_chunks_dir", tmp_path / "chunks")
    chunk_ingest.reset_stats()
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        user = User(username=f"chunk-{suffix}", email=f"chunk-{suffix}@example.com")
        db.add(user)
        db.flush()
        mission = CaptureMission(
            owner_user_id=user.id, reason="chunk ingest test", state="running"
        )
        db.add(mission)
        db.commit()
        mission_id = mission.id
    yield mission_id
    chunk_ingest.reset_stats()


class TestParseChunkPayload:
    def test_valid_roundtrip(self):
        gz = _pcap_gz()
        parsed = chunk_ingest.parse_chunk_payload(_payload("a" * 36, 7, gz))
        assert parsed.mission_id == "a" * 36
        assert parsed.seq == 7
        assert parsed.gzip_data == gz

    def test_seq_boundaries(self):
        for seq in (0, 0xFFFFFFFF):
            parsed = chunk_ingest.parse_chunk_payload(_payload("a" * 36, seq))
            assert parsed.seq == seq

    def test_empty_payload_rejected(self):
        with pytest.raises(ChunkPayloadError):
            chunk_ingest.parse_chunk_payload(b"")

    def test_short_payload_rejected(self):
        with pytest.raises(ChunkPayloadError):
            chunk_ingest.parse_chunk_payload(b"\x05ab")  # no room for seq

    def test_zero_id_len_rejected(self):
        with pytest.raises(ChunkPayloadError):
            chunk_ingest.parse_chunk_payload(b"\x00" + struct.pack(">I", 0) + _pcap_gz())

    def test_truncated_header_rejected(self):
        # id_len claims 10 bytes of mission id but the payload ends early.
        payload = struct.pack(">B", 10) + b"short" + struct.pack(">I", 1)
        with pytest.raises(ChunkPayloadError):
            chunk_ingest.parse_chunk_payload(payload)

    def test_oversized_id_len_rejected(self):
        payload = struct.pack(">B", 0xFF) + b"x" * 10
        with pytest.raises(ChunkPayloadError):
            chunk_ingest.parse_chunk_payload(payload)

    def test_non_utf8_mission_id_rejected(self):
        payload = struct.pack(">B", 2) + b"\xff\xfe" + struct.pack(">I", 0) + _pcap_gz()
        with pytest.raises(ChunkPayloadError):
            chunk_ingest.parse_chunk_payload(payload)

    def test_bad_gzip_magic_rejected(self):
        payload = struct.pack(">B", 3) + b"abc" + struct.pack(">I", 0) + b"PK\x03\x04zz"
        with pytest.raises(ChunkPayloadError):
            chunk_ingest.parse_chunk_payload(payload)


class TestIngestChunk:
    def test_store_file_row_and_stats(self, ingest_env):
        mission_id = ingest_env
        gz = _pcap_gz()
        result = chunk_ingest.ingest_chunk("worker-a", mission_id, 0, gz)
        assert result.outcome == "stored"
        assert result.size_bytes == len(gz)
        assert result.sha256 == hashlib.sha256(gz).hexdigest()

        path = Path(chunk_ingest.chunk_file_path(mission_id, "worker-a", 0))
        assert path.read_bytes() == gz  # byte-identical persistence

        with SessionLocal() as db:
            row = db.query(CaptureChunk).filter_by(mission_id=mission_id).one()
            assert row.agent_cn == "worker-a"
            assert row.seq == 0
            assert row.size_bytes == len(gz)
            assert row.sha256 == result.sha256
            assert row.received_at is not None
            # Volume rule: a plain store is NOT audited (only duplicate /
            # unknown-mission / malformed chunk events are).
            audits = (
                db.query(CaptureAudit).filter_by(mission_id=mission_id).all()
            )
            assert audits == []

        assert chunk_ingest.mission_stats(mission_id) == MissionChunkStats(
            received=1, acked=1, duplicates=0, unknown=0, stored_bytes=len(gz)
        )

    def test_file_layout_is_mission_and_agent_scoped(self, ingest_env):
        mission_id = ingest_env
        chunk_ingest.ingest_chunk("worker-a", mission_id, 7, _pcap_gz())
        expected = (
            settings.capture_chunks_dir
            / mission_id
            / "worker-a"
            / "00000007.pcap.gz"
        )
        assert Path(chunk_ingest.chunk_file_path(mission_id, "worker-a", 7)) == expected
        assert expected.exists()

    def test_path_sanitized_against_traversal(self, ingest_env):
        """A hostile agent CN cannot escape the chunks directory."""
        mission_id = ingest_env
        result = chunk_ingest.ingest_chunk("../../evil", mission_id, 0, _pcap_gz())
        assert result.outcome == "stored"
        path = Path(chunk_ingest.chunk_file_path(mission_id, "../../evil", 0))
        assert ".." not in path.parts
        assert path.exists()
        assert settings.capture_chunks_dir in path.parents

    def test_duplicate_delivery_noop_but_reported(self, ingest_env):
        mission_id = ingest_env
        gz = _pcap_gz()
        first = chunk_ingest.ingest_chunk("worker-a", mission_id, 3, gz)
        second = chunk_ingest.ingest_chunk("worker-a", mission_id, 3, gz)
        assert first.outcome == "stored"
        assert second.outcome == "duplicate"

        with SessionLocal() as db:
            rows = db.query(CaptureChunk).filter_by(mission_id=mission_id).all()
            assert len(rows) == 1  # no second row
            dup_audits = (
                db.query(CaptureAudit)
                .filter_by(mission_id=mission_id, action="chunk_duplicate")
                .all()
            )
            assert len(dup_audits) == 1
            assert dup_audits[0].agent_cn == "worker-a"
            assert dup_audits[0].detail["conflict"] is False

        path = Path(chunk_ingest.chunk_file_path(mission_id, "worker-a", 3))
        assert path.read_bytes() == gz  # untouched by the redelivery
        stats = chunk_ingest.mission_stats(mission_id)
        assert (stats.received, stats.acked, stats.duplicates) == (2, 1, 1)

    def test_conflicting_duplicate_keeps_first_capture(self, ingest_env):
        """§4: payloads are identical bytes for a given (mission_id, seq).
        A redelivery with different bytes must never overwrite the stored
        capture; it is audited as a conflict and still re-acked."""
        mission_id = ingest_env
        gz1, gz2 = _pcap_gz(2), _pcap_gz(3)
        assert gz1 != gz2
        first = chunk_ingest.ingest_chunk("worker-a", mission_id, 0, gz1)
        second = chunk_ingest.ingest_chunk("worker-a", mission_id, 0, gz2)
        assert first.outcome == "stored"
        assert second.outcome == "duplicate"

        with SessionLocal() as db:
            row = db.query(CaptureChunk).filter_by(mission_id=mission_id).one()
            assert row.sha256 == hashlib.sha256(gz1).hexdigest()
            dup_audits = (
                db.query(CaptureAudit)
                .filter_by(mission_id=mission_id, action="chunk_duplicate")
                .all()
            )
            assert len(dup_audits) == 1
            assert dup_audits[0].detail["conflict"] is True

        path = Path(chunk_ingest.chunk_file_path(mission_id, "worker-a", 0))
        assert path.read_bytes() == gz1  # the FIRST stored capture wins

    def test_unknown_mission_not_stored_not_acked(self, ingest_env, tmp_path):
        # Per-test ghost id: the test DB is shared across the whole run,
        # and the dialer suite's unknown-mission test writes the same
        # audit action for its own ghost mission — a hardcoded id would
        # collide with those rows when both files share a worker.
        ghost = f"f0000000-0000-0000-0000-{uuid.uuid4().hex[:12]}"
        result = chunk_ingest.ingest_chunk("worker-a", ghost, 3, _pcap_gz())
        assert result.outcome == "unknown_mission"

        with SessionLocal() as db:
            assert db.query(CaptureChunk).filter_by(mission_id=ghost).all() == []
            audits = (
                db.query(CaptureAudit)
                .filter_by(mission_id=ghost, action="chunk_unknown_mission")
                .all()
            )
            assert len(audits) == 1
            assert audits[0].agent_cn == "worker-a"
            assert audits[0].detail["seq"] == 3
            assert audits[0].detail["size_bytes"] > 0

        # Nothing was written under the unknown mission's scope.
        assert not (settings.capture_chunks_dir / chunk_ingest.safe_component(ghost)).exists()
        stats = chunk_ingest.mission_stats(ghost)
        assert (stats.received, stats.unknown) == (1, 1)

    def test_out_of_order_seqs_stored(self, ingest_env):
        mission_id = ingest_env
        for seq in (5, 2, 9, 0):
            result = chunk_ingest.ingest_chunk("worker-a", mission_id, seq, _pcap_gz())
            assert result.outcome == "stored"
        with SessionLocal() as db:
            rows = (
                db.query(CaptureChunk)
                .filter_by(mission_id=mission_id)
                .order_by(CaptureChunk.seq.asc())
                .all()
            )
        assert [row.seq for row in rows] == [0, 2, 5, 9]  # milestone B orders by seq
        for seq in (0, 2, 5, 9):
            assert Path(chunk_ingest.chunk_file_path(mission_id, "worker-a", seq)).exists()

    def test_commit_race_loser_resolves_as_duplicate(self, ingest_env, monkeypatch):
        """POSIX-flavored same-seq race, deterministic (replaces the
        former uncontrolled ThreadPoolExecutor variant): on Linux BOTH
        os.replace calls succeed (atomic rename, last writer wins) and
        the loser's INSERT hits the UNIQUE constraint at commit because
        the winner's row committed in between. The loser must resolve as
        a duplicate (re-ackable outcome, chunk_duplicate audit) and the
        unique constraint itself must guarantee exactly one row — the
        idempotency anchor. os.replace is patched through chunk_ingest's
        module namespace (the binding ingest actually uses); the winner's
        row commits from its OWN session inside the patched call, which
        is exactly the interleaving that makes the loser's later commit
        hit the constraint."""
        mission_id = ingest_env
        gz = _pcap_gz()
        winner_sha = hashlib.sha256(gz).hexdigest()

        real_replace = chunk_ingest.os.replace
        winner_committed = False

        def replace_then_winner_commits(src, dst):
            # The rename succeeds (the Linux race behavior); the rival's
            # row commits from its own session while THIS call returns.
            nonlocal winner_committed
            result = real_replace(src, dst)
            if not winner_committed:
                winner_committed = True
                with SessionLocal() as db:
                    db.add(
                        CaptureChunk(
                            mission_id=mission_id,
                            agent_cn="worker-a",
                            seq=0,
                            size_bytes=len(gz),
                            sha256=winner_sha,
                        )
                    )
                    db.commit()
            return result

        monkeypatch.setattr(chunk_ingest.os, "replace", replace_then_winner_commits)
        result = chunk_ingest.ingest_chunk("worker-a", mission_id, 0, gz)

        assert result.outcome == "duplicate"  # re-ackable per PROTOCOL.md section 4
        assert result.sha256 == winner_sha
        with SessionLocal() as db:
            rows = db.query(CaptureChunk).filter_by(mission_id=mission_id).all()
            assert len(rows) == 1  # the unique constraint fired: one row only
            assert rows[0].sha256 == winner_sha
            dup_audits = (
                db.query(CaptureAudit)
                .filter_by(mission_id=mission_id, action="chunk_duplicate")
                .all()
            )
            assert len(dup_audits) == 1
            assert dup_audits[0].detail["conflict"] is False
        assert Path(chunk_ingest.chunk_file_path(mission_id, "worker-a", 0)).exists()
        assert chunk_ingest.mission_stats(mission_id) == MissionChunkStats(
            received=1, acked=0, duplicates=1, unknown=0, stored_bytes=0
        )

    def test_temp_file_names_are_per_call_unique(self, ingest_env, monkeypatch):
        """Temp names carry a fresh uuid4 per call, so racing ingests never
        collide on the temp path itself — the Windows same-seq race is lost
        at os.replace over the SHARED destination, not at tmp creation."""
        mission_id = ingest_env
        real_replace = chunk_ingest.os.replace
        seen_names: list[str] = []

        def spy_replace(src, dst):
            seen_names.append(Path(src).name)
            return real_replace(src, dst)

        monkeypatch.setattr(chunk_ingest.os, "replace", spy_replace)
        chunk_ingest.ingest_chunk("worker-a", mission_id, 0, _pcap_gz())
        chunk_ingest.ingest_chunk("worker-a", mission_id, 1, _pcap_gz())
        assert len(seen_names) == 2
        assert all(name.startswith(".tmp-") for name in seen_names)
        assert seen_names[0] != seen_names[1]

    def test_replace_race_loser_resolves_as_duplicate(self, ingest_env, monkeypatch):
        """Windows same-seq race, deterministic: the loser's os.replace
        raises PermissionError (WinError 5) right after the winner's row
        committed. The loser must resolve as a duplicate (re-ackable
        outcome, chunk_duplicate audit), keep the winner's row, and leave
        no temp file behind. os.replace is patched through
        chunk_ingest's module namespace (the binding ingest actually
        uses); the patch lasts only for this test and is auto-restored,
        and nothing else runs concurrently in a single-threaded unit
        test."""
        mission_id = ingest_env
        gz = _pcap_gz()
        winner_sha = hashlib.sha256(gz).hexdigest()

        def winner_won_then_access_denied(src, dst):
            # Simulate the racing winner: its row commits from its OWN
            # session (its own thread's SessionLocal) while THIS call is
            # inside os.replace — then Windows denies the replace.
            with SessionLocal() as db:
                db.add(
                    CaptureChunk(
                        mission_id=mission_id,
                        agent_cn="worker-a",
                        seq=0,
                        size_bytes=len(gz),
                        sha256=winner_sha,
                    )
                )
                db.commit()
            raise PermissionError(5, "Access is denied")

        monkeypatch.setattr(chunk_ingest.os, "replace", winner_won_then_access_denied)
        result = chunk_ingest.ingest_chunk("worker-a", mission_id, 0, gz)

        assert result.outcome == "duplicate"  # re-ackable per PROTOCOL.md section 4
        assert result.sha256 == winner_sha
        with SessionLocal() as db:
            rows = db.query(CaptureChunk).filter_by(mission_id=mission_id).all()
            assert len(rows) == 1  # the winner's row survived, no second row
            assert rows[0].sha256 == winner_sha
            dup_audits = (
                db.query(CaptureAudit)
                .filter_by(mission_id=mission_id, action="chunk_duplicate")
                .all()
            )
            assert len(dup_audits) == 1
            assert dup_audits[0].detail["conflict"] is False
        chunk_dir = Path(settings.capture_chunks_dir) / mission_id / "worker-a"
        assert chunk_dir.exists()
        assert list(chunk_dir.glob(".tmp-*")) == []  # our temp file was cleaned up
        assert chunk_ingest.mission_stats(mission_id) == MissionChunkStats(
            received=1, acked=0, duplicates=1, unknown=0, stored_bytes=0
        )

    def test_replace_race_loser_conflicting_bytes_audited(self, ingest_env, monkeypatch):
        """Same race, but the loser carries DIFFERENT bytes: the stored
        capture still wins untouched and the resolution is audited as a
        conflict (first stored capture wins, PROTOCOL.md section 4)."""
        mission_id = ingest_env
        gz_loser = _pcap_gz(2)
        winner_sha = hashlib.sha256(_pcap_gz(3)).hexdigest()
        assert hashlib.sha256(gz_loser).hexdigest() != winner_sha

        def winner_won_then_access_denied(src, dst):
            with SessionLocal() as db:
                db.add(
                    CaptureChunk(
                        mission_id=mission_id,
                        agent_cn="worker-a",
                        seq=0,
                        size_bytes=123,
                        sha256=winner_sha,
                    )
                )
                db.commit()
            raise PermissionError(5, "Access is denied")

        monkeypatch.setattr(chunk_ingest.os, "replace", winner_won_then_access_denied)
        result = chunk_ingest.ingest_chunk("worker-a", mission_id, 0, gz_loser)

        assert result.outcome == "duplicate"  # still re-acked: first capture wins
        with SessionLocal() as db:
            rows = db.query(CaptureChunk).filter_by(mission_id=mission_id).all()
            assert len(rows) == 1
            assert rows[0].sha256 == winner_sha
            dup_audits = (
                db.query(CaptureAudit)
                .filter_by(mission_id=mission_id, action="chunk_duplicate")
                .all()
            )
            assert len(dup_audits) == 1
            assert dup_audits[0].detail["conflict"] is True

    def test_genuine_replace_permission_error_still_raises(self, ingest_env, monkeypatch):
        """A PermissionError with NO winner row behind it is a genuine
        storage failure, not a race: it must propagate (no ack without
        proven durability), store nothing, audit nothing, and still clean
        up the temp file."""
        mission_id = ingest_env

        def access_denied(src, dst):
            raise PermissionError(5, "Access is denied")

        monkeypatch.setattr(chunk_ingest.os, "replace", access_denied)
        with pytest.raises(PermissionError):
            chunk_ingest.ingest_chunk("worker-a", mission_id, 0, _pcap_gz())

        with SessionLocal() as db:
            assert db.query(CaptureChunk).filter_by(mission_id=mission_id).all() == []
            audits = (
                db.query(CaptureAudit).filter_by(mission_id=mission_id).all()
            )
            assert audits == []
        chunk_dir = Path(settings.capture_chunks_dir) / mission_id / "worker-a"
        assert list(chunk_dir.glob(".tmp-*")) == []  # temp cleaned on the failure path
        assert not Path(chunk_ingest.chunk_file_path(mission_id, "worker-a", 0)).exists()
        assert chunk_ingest.mission_stats(mission_id) == MissionChunkStats()
