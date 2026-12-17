"""One-shot migration tool (issue #3): scripts/migrate_db.py, sqlite -> sqlite.

No PCAP/client fixtures: the tmp databases are seeded directly with Core
inserts (SQLAlchemy SQLite files under tmp_path -- test data is never
committed), and the alembic step runs for real through the repo's own
alembic.ini/env.py funnel -- env.py resolves the URL from
src.config.settings, which ensure_schema_at() pins temporarily.
"""

import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from scripts.migrate_db import (
    MigrationError,
    ensure_schema_at,
    resolve_urls,
    run_migration,
)
from src.db.engine import build_engine
from src.db.models import Base

# The test's own Fernet KEK: proves the copied api_key_encrypted values
# decrypt with the SAME key (no re-encryption) without touching the app's
# conftest-pinned encryption key.
TEST_FERNET_KEY = Fernet.generate_key()


def _url(path) -> str:
    return f"sqlite:///{path.as_posix()}"


def _engine(url):
    return build_engine(url)


def _stamp(path: Path) -> str:
    with sqlite3.connect(path) as conn:
        return conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]


def _app_counts(path: Path) -> dict[str, int]:
    """Row counts for every app table (alembic_version excluded)."""
    with sqlite3.connect(path) as conn:
        names = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name != 'alembic_version'"
            )
        ]
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in names}


def _seed_source(source_path: Path) -> str:
    """Populate a head-stamped source with rows for every app table.

    Returns the Fernet-encrypted personal-key token for the byte check.
    """
    source_url = _url(source_path)
    ensure_schema_at(source_url)  # real alembic upgrade head + stamp
    now = datetime.now(UTC)
    later = now + timedelta(hours=1)
    token = Fernet(TEST_FERNET_KEY).encrypt(b"sk-test-12345").decode()

    user1, user2 = str(uuid.uuid4()), str(uuid.uuid4())
    session1 = str(uuid.uuid4())
    chat1 = str(uuid.uuid4())
    agent1 = "agent-01.example"
    mission1 = str(uuid.uuid4())
    tables = Base.metadata.tables
    with _engine(source_url).begin() as conn:
        conn.execute(
            tables["users"].insert(),
            [
                {
                    "id": user1,
                    "username": "alice",
                    "email": "alice@example.com",
                    "created_at": now,
                },
                {
                    "id": user2,
                    "username": "bob",
                    "email": "bob@example.com",
                    "google_id": "google-123",
                    "created_at": now,
                },
            ],
        )
        conn.execute(
            tables["sessions"].insert(),
            [
                {
                    "id": session1,
                    "user_id": user1,
                    "filename": "cap.pcapng",
                    "file_checksum": "a" * 64,
                    "source_files": [{"name": "cap.pcapng", "checksum": "a" * 64}],
                    "capture_meta": None,
                    "pcap_path": "/tmp/cap.pcapng",
                    "topology_json_path": "/tmp/cap.json",
                    "total_packets": 10,
                    "total_bytes": 1024,
                    "unique_hosts": 3,
                    "duration_sec": 1.5,
                    "created_at": now,
                }
            ],
        )
        conn.execute(
            tables["user_llm_keys"].insert(),
            [
                {
                    "user_id": user1,
                    "provider": "openrouter",
                    "base_url": "https://openrouter.example/api/v1",
                    "model": "test/model",
                    "api_key_encrypted": token,
                    "price_in": 1.5,
                    "price_out": 2.5,
                    "updated_at": now,
                }
            ],
        )
        conn.execute(
            tables["ai_usage"].insert(),
            [
                {
                    "user_id": user1,
                    "ts": now,
                    "tokens": 100,
                    "model": "test/model",
                    "prompt_tokens": 60,
                    "completion_tokens": 40,
                    "cost_usd": 0.01,
                    "chat_id": chat1,
                }
            ],
        )
        conn.execute(
            tables["ai_chats"].insert(),
            [
                {
                    "id": chat1,
                    "user_id": user1,
                    "session_id": session1,
                    "title": "chat",
                    "created_at": now,
                }
            ],
        )
        conn.execute(
            tables["ai_chat_messages"].insert(),
            [
                {
                    "user_id": user1,
                    "session_id": session1,
                    "chat_id": chat1,
                    "role": "user",
                    "content": "hello",
                    "created_at": now,
                },
                {
                    "user_id": user1,
                    "session_id": session1,
                    "chat_id": chat1,
                    "role": "assistant",
                    "content": "world",
                    "created_at": later,
                },
            ],
        )
        conn.execute(
            tables["capture_agents"].insert(),
            [{"cn": agent1, "created_at": now, "status": "online"}],
        )
        conn.execute(
            tables["capture_missions"].insert(),
            [
                {
                    "id": mission1,
                    "owner_user_id": user1,
                    "reason": "test",
                    "created_at": now,
                    "bundled_bytes": 0,
                }
            ],
        )
        conn.execute(
            tables["capture_mission_tasks"].insert(),
            [
                {
                    "mission_id": mission1,
                    "agent_cn": agent1,
                    "filter_json": {"proto": "tcp", "ports": [80], "hosts": []},
                    "interfaces": ["eth0"],
                    "state": "completed",
                    "stopped_by_user": True,
                }
            ],
        )
        conn.execute(
            tables["capture_chunks"].insert(),
            [
                {
                    "mission_id": mission1,
                    "agent_cn": agent1,
                    "seq": 0,
                    "received_at": now,
                    "size_bytes": 500,
                    "sha256": "b" * 64,
                    "applied": 0,
                }
            ],
        )
        conn.execute(
            tables["capture_audit"].insert(),
            [
                {
                    "ts": now,
                    "actor_user_id": user1,
                    "action": "mission_create",
                    "mission_id": mission1,
                    "agent_cn": agent1,
                    "detail": {"reason": "test"},
                }
            ],
        )
    return token


@pytest.fixture()
def populated_source(tmp_path):
    """A populated source SQLite URL + its encrypted key token."""
    source_path = tmp_path / "source.db"
    token = _seed_source(source_path)
    return _url(source_path), token


def test_round_trip_counts_and_rows(tmp_path, populated_source):
    """Every app table's row count survives the copy, stamp included."""
    source_url, _ = populated_source
    source_path, target_path = tmp_path / "source.db", tmp_path / "target.db"

    assert run_migration(source_url, _url(target_path)) is True

    assert _app_counts(target_path) == _app_counts(source_path)
    assert _stamp(target_path) == _stamp(source_path)
    tables = Base.metadata.tables
    with _engine(_url(target_path)).connect() as conn:
        users = conn.execute(tables["users"].select()).mappings().all()
        messages = conn.execute(tables["ai_chat_messages"].select()).mappings().all()
    assert [u["username"] for u in users] == ["alice", "bob"]
    assert [m["content"] for m in messages] == ["hello", "world"]


def test_encrypted_column_copies_byte_for_byte(tmp_path, populated_source):
    """api_key_encrypted lands on the target as the exact source token."""
    source_url, token = populated_source
    target_path = tmp_path / "target.db"

    assert run_migration(source_url, _url(target_path)) is True

    keys_table = Base.metadata.tables["user_llm_keys"]
    with _engine(_url(target_path)).connect() as conn:
        copied = conn.execute(
            keys_table.select().order_by(keys_table.c.user_id)
        ).mappings().all()
    assert len(copied) == 1
    assert copied[0]["api_key_encrypted"] == token  # byte-for-byte, no re-encrypt
    assert Fernet(TEST_FERNET_KEY).decrypt(copied[0]["api_key_encrypted"].encode()) == (
        b"sk-test-12345"
    )


def test_dry_run_writes_nothing(tmp_path, populated_source):
    """--dry-run counts and plans; the target never gains a schema or a row."""
    source_url, _ = populated_source
    target_path = tmp_path / "target.db"

    assert run_migration(source_url, _url(target_path), dry_run=True) is True

    if target_path.exists():  # a bare sqlite connect may create an empty file
        with sqlite3.connect(target_path) as conn:
            tables = conn.execute("SELECT name FROM sqlite_master").fetchall()
        assert tables == []


def test_refuses_non_empty_target(tmp_path, populated_source):
    """A target holding rows is refused -- and left exactly as it was."""
    source_url, _ = populated_source
    target_path = tmp_path / "target.db"
    target_url = _url(target_path)

    ensure_schema_at(target_url)
    stray = str(uuid.uuid4())
    with _engine(target_url).begin() as conn:
        conn.execute(
            Base.metadata.tables["users"].insert(),
            [{"id": stray, "username": "stray", "email": "stray@example.com"}],
        )

    with pytest.raises(MigrationError, match="non-empty"):
        run_migration(source_url, target_url)

    with _engine(target_url).connect() as conn:
        remaining = [
            r["id"]
            for r in conn.execute(Base.metadata.tables["users"].select()).mappings()
        ]
    assert remaining == [stray]


def test_force_overwrites_non_empty_target(tmp_path, populated_source):
    """--force clears the stray rows and lands the source's data instead."""
    source_url, _ = populated_source
    source_path, target_path = tmp_path / "source.db", tmp_path / "target.db"
    target_url = _url(target_path)

    ensure_schema_at(target_url)
    with _engine(target_url).begin() as conn:
        conn.execute(
            Base.metadata.tables["users"].insert(),
            [{"id": str(uuid.uuid4()), "username": "stray", "email": "stray@example.com"}],
        )

    assert run_migration(source_url, target_url, force=True) is True

    assert _app_counts(target_path) == _app_counts(source_path)
    with _engine(target_url).connect() as conn:
        names = [
            r["username"]
            for r in conn.execute(Base.metadata.tables["users"].select()).mappings()
        ]
    assert names == ["alice", "bob"]


def test_refuses_source_not_at_alembic_head(tmp_path):
    """Rows without an alembic stamp: the provenance guard fires."""
    source_path = tmp_path / "legacy.db"
    source_url = _url(source_path)
    with _engine(source_url).begin() as conn:
        Base.metadata.create_all(conn)
        conn.execute(
            Base.metadata.tables["users"].insert(),
            [{"id": str(uuid.uuid4()), "username": "x", "email": "x@example.com"}],
        )

    with pytest.raises(MigrationError, match="no alembic_version stamp"):
        run_migration(source_url, _url(tmp_path / "target.db"))


def test_refuses_source_behind_head(tmp_path):
    """A source stamped at an old revision is refused before any write."""
    from alembic.config import Config as AlembicConfig
    from alembic.script import ScriptDirectory

    from src.config import settings

    head = ScriptDirectory.from_config(
        AlembicConfig(str(settings.base_dir / "alembic.ini"))
    ).get_current_head()

    source_path = tmp_path / "old.db"
    source_url = _url(source_path)
    with _engine(source_url).begin() as conn:
        Base.metadata.create_all(conn)
        conn.execute(
            Base.metadata.tables["users"].insert(),
            [{"id": str(uuid.uuid4()), "username": "x", "email": "x@example.com"}],
        )
        conn.exec_driver_sql(
            "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        conn.exec_driver_sql(
            "INSERT INTO alembic_version (version_num) VALUES ('00000000not_head')"
        )

    with pytest.raises(MigrationError, match=f"stamped: 00000000not_head.*head: {head}"):
        run_migration(source_url, _url(tmp_path / "target.db"))


def test_refuses_stale_stamped_empty_source_upfront(tmp_path):
    """Empty source + stale stamp: refused BEFORE any target write.

    The refusal must not depend on the source holding rows -- otherwise the
    stale stamp would first be copied onto the head-stamped target and only
    fail at the late verification.
    """
    source_path = tmp_path / "empty-stale.db"
    source_url = _url(source_path)
    with _engine(source_url).begin() as conn:
        Base.metadata.create_all(conn)
        conn.exec_driver_sql(
            "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        conn.exec_driver_sql(
            "INSERT INTO alembic_version (version_num) VALUES ('00000000not_head')"
        )
    target_path = tmp_path / "target.db"

    with pytest.raises(MigrationError, match="not at alembic head"):
        run_migration(source_url, _url(target_path))

    # Upfront: the guard fired before Step 1, so the target was never
    # touched (no connect, no alembic run, no rows).
    if target_path.exists():
        with sqlite3.connect(target_path) as conn:
            assert conn.execute("SELECT name FROM sqlite_master").fetchall() == []


def test_refuses_same_source_and_target(tmp_path):
    """source == target is rejected before anything runs."""
    url = _url(tmp_path / "same.db")
    with pytest.raises(MigrationError, match="same database"):
        run_migration(url, url)


def test_resolve_urls_defaults(tmp_path, monkeypatch):
    """Defaults: source = the local SQLite file, target = NETVISOR_DB_URL."""
    import argparse

    from src.config import settings

    db_path = tmp_path / "fallback.db"
    monkeypatch.setattr(settings, "db_url", f"sqlite:///{db_path.as_posix()}")
    source, target = resolve_urls(argparse.Namespace(to=None, from_url=None))
    assert target == f"sqlite:///{db_path.as_posix()}"
    assert source.startswith("sqlite:///")

    monkeypatch.setattr(settings, "db_url", "")
    with pytest.raises(MigrationError, match="no target database"):
        resolve_urls(argparse.Namespace(to=None, from_url=None))