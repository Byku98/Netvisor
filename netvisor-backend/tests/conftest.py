"""Shared pytest fixtures for the NetVisor backend test suite.

Env vars are set BEFORE importing the app so src.config picks them up:
- NETVISOR_BASE_DIR redirects the whole data dir (db, pcaps, pcapstore,
  topology) into a per-test-run temp directory.
- NETVISOR_ENCRYPTION_KEY enables personal-key encryption.
- No enterprise LLM key by default (tests set it explicitly when needed).
"""

import os
import tempfile
import uuid
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_TMP = tempfile.mkdtemp(prefix="netvisor-tests-")

FIXTURE_PCAP = Path(__file__).parent / "fixtures" / "test_drop.pcapng"


def require_fixture_pcap() -> Path:
    """Skip the calling test when the fixture PCAP is absent.

    Test data (*.pcapng) is never committed (AGENTS.md), so CI has no
    fixtures — every test that reads one must go through this guard,
    otherwise the gates fail with FileNotFoundError instead of skipping.
    """
    if not FIXTURE_PCAP.exists():
        pytest.skip("test_drop.pcapng fixture not present")
    return FIXTURE_PCAP


# NOTE: override the individual path fields (not just BASE_DIR). Since the
# path-derivation fix, NETVISOR_BASE_DIR alone WOULD relocate the whole tree;
# the explicit per-store overrides below keep every store in its own temp
# subdir regardless of what else moves, so no test depends on that behavior.
os.environ["NETVISOR_DB_PATH"] = os.path.join(_TMP, "netvisor.db")
os.environ["NETVISOR_PCAP_DIR"] = os.path.join(_TMP, "pcaps")
os.environ["NETVISOR_PCAPSTORE_DIR"] = os.path.join(_TMP, "pcapstore")
os.environ["NETVISOR_TOPOLOGY_DIR"] = os.path.join(_TMP, "topology")
# Mission chunk store (slice 3): keep chunk files out of the repo data dir.
os.environ["NETVISOR_CAPTURE_CHUNKS_DIR"] = os.path.join(_TMP, "capture-chunks")
# Each xdist worker has its own encryption key, so its CA files must be private too.
os.environ["NETVISOR_CAPTURE_CA_DIR"] = os.path.join(_TMP, "capture-ca")
os.environ["NETVISOR_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
os.environ["NETVISOR_LLM_API_KEY"] = ""
# GA4 analytics OFF by default in tests (demo-only setting; tests that
# exercise it monkeypatch settings.ga4_measurement_id explicitly).
os.environ["NETVISOR_GA4_MEASUREMENT_ID"] = ""
# Engine selection (issue #2): tests exercise the sqlite fallback path;
# a NETVISOR_DB_URL exported in the developer's shell would otherwise
# redirect every test run's DB connection.
os.environ["NETVISOR_DB_URL"] = ""
os.environ["NETVISOR_JWT_SECRET"] = "test-secret"
# Issue #46 follow-up: pin the audit-era vars to empty so a dev-shell
# export cannot alter the settings singleton (empty = unset).
os.environ["NETVISOR_COOKIE_SECURE"] = ""
os.environ["NETVISOR_COOKIE_SAMESITE"] = ""
os.environ["NETVISOR_ANON_RETENTION_HOURS"] = ""
os.environ["NETVISOR_LOG_DIR"] = ""
os.environ["NETVISOR_LOG_LEVEL"] = ""
os.environ["NETVISOR_LOG_MAX_BYTES"] = ""
os.environ["NETVISOR_LOG_BACKUP_COUNT"] = ""
os.environ["NETVISOR_TSHARK_PATH"] = ""
os.environ["NETVISOR_MERGECAP_PATH"] = ""
os.environ["NETVISOR_UVICORN_HOST"] = ""
os.environ["NETVISOR_UVICORN_PORT"] = ""
# Slice 4: the background orphan sweeper (owned by the dialer thread) is
# DISABLED in tests — tests that exercise orphan handling call
# capture_lifecycle.run_orphan_sweep() directly for determinism instead of
# racing a background thread.
os.environ["NETVISOR_CAPTURE_ORPHAN_SWEEP_ENABLED"] = "false"
# The periodic agent liveness probe (also owned by the dialer thread) is
# DISABLED in tests the same way (interval <= 0) — tests that exercise it
# monkeypatch settings.capture_agent_probe_interval_sec explicitly.
os.environ["NETVISOR_CAPTURE_AGENT_PROBE_INTERVAL_SEC"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from src.api.main import app  # noqa: E402
from src.auth.jwt import create_access_token  # noqa: E402
from src.config import settings  # noqa: E402
from src.db.engine import SessionLocal, engine  # noqa: E402
from src.db.models import Base, User  # noqa: E402

# Ensure tables exist (mirrors startup_init)
Base.metadata.create_all(bind=engine)


@pytest.fixture()
def db():
    """Fresh DB session per test."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture()
def user(db):
    """A test user with a valid auth cookie value (unique per test)."""
    import uuid

    suffix = uuid.uuid4().hex[:8]
    u = User(username=f"tester-{suffix}", email=f"tester-{suffix}@example.com")
    db.add(u)
    db.commit()
    token = create_access_token(u.id)
    return u, token


@pytest.fixture()
def client():
    return TestClient(app)


def auth_cookie(token: str) -> dict:
    return {"access_token": token}


@pytest.fixture()
def dialer_env(tmp_path, monkeypatch):
    """Isolated capture material + cold caches + a fresh dialer thread,
    reset before AND after each test (shared by the dialer loopback suite
    and the finalization suite — both drive real TLS agent traffic)."""
    from src.services import capture_ca, chunk_ingest, mission_live
    from src.services import dialer as dialer_module

    ca_dir = tmp_path / "capture-ca"
    monkeypatch.setattr(settings, "capture_ca_dir", ca_dir)
    monkeypatch.setattr(settings, "capture_ca_cert", None)
    monkeypatch.setattr(settings, "capture_ca_key", None)
    monkeypatch.setattr(settings, "capture_signing_key", None)
    monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 4)
    dialer_module.reset_dialer()
    capture_ca.reset_capture_ca_cache()
    chunk_ingest.reset_stats()
    mission_live.reset_live_state()
    # Warm the CA cache in the main thread BEFORE any dialer/agent thread
    # can load-or-generate concurrently: two racing generators would write
    # different CA material and fail every handshake.
    capture_ca.get_capture_ca()
    yield ca_dir
    dialer_module.reset_dialer()
    capture_ca.reset_capture_ca_cache()
    mission_live.reset_live_state()


@pytest.fixture()
def pcap_session(db, user):
    """A session row + real PCAP file + topology JSON (test_drop.pcapng)."""
    import shutil

    from src.db.models import Session as SessionModel
    from src.services.parser import parse_pcap
    from src.services.topology import build_topology

    u, _ = user
    fixture = Path(__file__).parent / "fixtures" / "test_drop.pcapng"
    if not fixture.exists():
        pytest.skip("test_drop.pcapng fixture not present")
    session_id = f"test-ai-{uuid.uuid4().hex[:8]}"
    pcap_path = Path(settings.pcap_dir) / f"{session_id}.pcapng"
    shutil.copy(fixture, pcap_path)

    packets = parse_pcap(pcap_path)
    topo = build_topology(packets, session_id)
    s = SessionModel(
        id=session_id,
        user_id=u.id,
        filename="test_drop.pcapng",
        pcap_path=str(pcap_path),
        topology_json_path=str(settings.topology_dir / "test-ai-session.json"),
        total_packets=topo.stats.totalPackets,
        total_bytes=topo.stats.totalBytes,
        unique_hosts=topo.stats.uniqueHosts,
        duration_sec=topo.stats.duration,
    )
    db.add(s)
    db.commit()
    return s, pcap_path
