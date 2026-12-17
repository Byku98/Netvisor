"""Engine selection (issue #2): NETVISOR_DB_URL vs the local SQLite fallback.

src.db.engine builds the module-level ORM engine at import time from
whatever env conftest pinned (empty NETVISOR_DB_URL -> sqlite fallback),
so these tests exercise the RESOLUTION layer (database_url,
engine_connect_args, build_engine) instead of the singleton, plus the
alembic side of the same setting: alembic/env.py is re-executed per
command and resolves the URL through src.db.engine, so running
'alembic upgrade head' in-process (the same funnel startup_init uses)
proves the external URL is honored verbatim.

Fixture-free by policy: no PCAP fixtures, no session/DB fixtures.
"""

import sqlite3

from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, make_url

from alembic import command
from src.config import settings
from src.db.engine import build_engine, database_url, engine_connect_args, is_sqlite_url

POSTGRES_URL = "postgresql+psycopg://netvisor:s3cret@db.example.com:5432/netvisor"


def _alembic_head() -> str:
    """Head revision according to the repo's migration scripts."""
    cfg = AlembicConfig(str(settings.base_dir / "alembic.ini"))
    return ScriptDirectory.from_config(cfg).get_current_head()


def _upgrade_head() -> None:
    """Run 'alembic upgrade head' in-process (same funnel as startup_init)."""
    cfg = AlembicConfig(str(settings.base_dir / "alembic.ini"))
    cfg.attributes["in_process"] = True
    command.upgrade(cfg, "head")


def _stamped_revisions(db_path) -> list[str]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    return [r[0] for r in rows]


class TestDatabaseUrl:
    def test_unset_defaults_to_local_sqlite(self, monkeypatch):
        """NETVISOR_DB_URL unset -> the zero-config local sqlite file."""
        monkeypatch.setattr(settings, "db_url", "")
        assert database_url() == f"sqlite:///{settings.db_path}"

    def test_set_is_honored_verbatim(self, monkeypatch):
        """NETVISOR_DB_URL set -> passed through verbatim, dialect decides."""
        monkeypatch.setattr(settings, "db_url", POSTGRES_URL)
        assert database_url() == POSTGRES_URL

    def test_remote_sqlite_url_honored_verbatim(self, monkeypatch):
        """A remote sqlite URL is still passed through verbatim."""
        monkeypatch.setattr(settings, "db_url", "sqlite:////tmp/netvisor-remote.db")
        assert database_url() == "sqlite:////tmp/netvisor-remote.db"


class TestIsSqliteUrl:
    def test_local_file_sqlite(self):
        assert is_sqlite_url(f"sqlite:///{settings.db_path}")

    def test_server_dialects_are_not_sqlite(self):
        assert not is_sqlite_url(POSTGRES_URL)
        assert not is_sqlite_url("mysql+pymysql://u:p@db.example.com:3306/netvisor")

    def test_sqlite_dialect_variants(self):
        assert is_sqlite_url("sqlite://")
        assert is_sqlite_url("sqlite:///relative/app.db")
        assert is_sqlite_url("sqlite+aiosqlite:///app.db")


class TestEngineConnectArgs:
    def test_sqlite_gets_check_same_thread_false(self):
        assert engine_connect_args(f"sqlite:///{settings.db_path}") == {
            "check_same_thread": False
        }

    def test_non_sqlite_gets_no_connect_args(self):
        # check_same_thread is a sqlite-only DBAPI kwarg: passing it to a
        # psycopg/pymysql connect() would raise a TypeError at connect time.
        assert engine_connect_args(POSTGRES_URL) == {}


class TestBuildEngine:
    def test_sqlite_engine_builds_and_connects(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'engine.db'}"
        eng = build_engine(url)
        assert isinstance(eng, Engine)
        with eng.connect() as conn:
            assert conn.exec_driver_sql("SELECT 1").scalar() == 1
        eng.dispose()

    def test_default_builds_the_fallback_engine(self, monkeypatch):
        """No explicit URL -> the engine targets the local sqlite fallback."""
        monkeypatch.setattr(settings, "db_url", "")
        eng = build_engine()
        assert eng.url == make_url(f"sqlite:///{settings.db_path}")
        eng.dispose()

    def test_default_engine_allows_cross_thread_use(self, monkeypatch):
        """check_same_thread=False must reach the DBAPI connection: a
        connection opened on one thread is usable on another — the whole
        reason the sqlite fallback carries that connect arg for FastAPI."""
        import threading

        monkeypatch.setattr(settings, "db_url", "")
        eng = build_engine()
        results: list = []
        errors: list = []

        def use_connection(conn):
            try:
                results.append(conn.exec_driver_sql("SELECT 1").scalar())
            except Exception as exc:  # noqa: BLE001 - asserted below
                errors.append(exc)

        with eng.connect() as conn:
            thread = threading.Thread(target=use_connection, args=(conn,))
            thread.start()
            thread.join()
        assert not errors
        assert results == [1]
        eng.dispose()


class TestAlembicUrlResolution:
    def test_netvisor_db_url_migrates_the_external_db(self, tmp_path, monkeypatch):
        """NETVISOR_DB_URL set -> alembic targets THAT database verbatim
        (alembic/env.py sources the same URL as src.db.engine), never the
        local fallback file."""
        external = tmp_path / "external.db"
        monkeypatch.setattr(settings, "db_url", f"sqlite:///{external.as_posix()}")
        fallback = tmp_path / "fallback.db"
        monkeypatch.setattr(settings, "db_path", fallback)

        _upgrade_head()

        assert _stamped_revisions(external) == [_alembic_head()]
        assert not fallback.exists()

    def test_url_with_percent_encoding_migrates(self, tmp_path, monkeypatch):
        """Regression (spec gate, 2026-12-17): a URL containing a literal
        '%' — the percent-encoding of e.g. a password — must survive
        alembic's configparser path. set_main_option() stores the value
        raw and interpolation happens at READ time, so env.py escapes
        '%' -> '%%' before handing the URL to alembic (configparser
        decodes '%%' back to '%'). The ORM and alembic then honor the
        SAME URL verbatim. The migration must land in a database file
        under tmp_path (the sqlite path's percent-decoding of %40 is
        platform-dependent: Windows keeps 'pct%40db.db' verbatim, Linux
        decodes to 'pct@db.db') and the fallback file must stay absent."""
        monkeypatch.setattr(
            settings, "db_url", f"sqlite:///{tmp_path.as_posix()}/pct%40db.db"
        )
        fallback = tmp_path / "fallback.db"
        monkeypatch.setattr(settings, "db_path", fallback)

        _upgrade_head()

        landed = [p for p in tmp_path.glob("*.db") if p.name != "fallback.db"]
        assert len(landed) == 1
        assert _stamped_revisions(landed[0]) == [_alembic_head()]
        assert not fallback.exists()

    def test_unset_url_migrates_the_local_fallback_file(self, tmp_path, monkeypatch):
        """NETVISOR_DB_URL empty -> alembic targets the local sqlite file
        (current zero-config behavior, byte-identical)."""
        fallback = tmp_path / "fallback.db"
        monkeypatch.setattr(settings, "db_url", "")
        monkeypatch.setattr(settings, "db_path", fallback)

        _upgrade_head()

        assert fallback.exists()
        assert _stamped_revisions(fallback) == [_alembic_head()]
