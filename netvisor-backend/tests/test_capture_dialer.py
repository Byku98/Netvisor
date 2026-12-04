"""Dialer integration tests (Branch 2 slice 2) — real TLS loopback.

A FakeAgent (daemon thread with its own asyncio loop, TLS 1.3 SERVER
context requiring+verifying NV's client cert against OUR capture CA,
mirroring Go's RequireAndVerifyClientCert) listens on an ephemeral
127.0.0.1 port; NV's DialerThread dials it exactly like it dials real
agents. All tests share the persistent test DB, so every identity is
unique per test, and the dialer thread + fake agents are torn down in
the fixture/context managers.
"""

import asyncio
import base64
import json
import ssl
import struct
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from sqlalchemy.orm import joinedload

from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import CaptureAgent, CaptureAudit, CaptureMissionTask
from src.services import agent_registry, capture_ca, frame_codec
from src.services import dialer as dialer_module
from src.services.capture_ca import CaptureCAError


def wait_until(predicate, timeout=15.0, interval=0.2, message="condition not met"):
    """Poll a predicate until it holds or the timeout hits (assert)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"{message} within {timeout}s")


@pytest.fixture()
def dialer_env(tmp_path, monkeypatch):
    """Isolated capture material + cold caches + a fresh dialer thread,
    reset before AND after each test (mirrors capture_env in
    test_capture_registry_csr.py, plus the dialer singleton)."""
    ca_dir = tmp_path / "capture-ca"
    monkeypatch.setattr(settings, "capture_ca_dir", ca_dir)
    monkeypatch.setattr(settings, "capture_ca_cert", None)
    monkeypatch.setattr(settings, "capture_ca_key", None)
    monkeypatch.setattr(settings, "capture_signing_key", None)
    monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 4)
    dialer_module.reset_dialer()
    capture_ca.reset_capture_ca_cache()
    # Warm the CA cache in the main thread BEFORE any dialer/agent thread
    # can load-or-generate concurrently: two racing generators would write
    # different CA material and fail every handshake.
    capture_ca.get_capture_ca()
    yield ca_dir
    dialer_module.reset_dialer()
    capture_ca.reset_capture_ca_cache()


def _unique_cn(prefix: str = "agent") -> str:
    """Unique agent CN per test (the test DB is shared across tests and
    route commits persist — see _unique_cn in test_capture_missions.py)."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _json_bytes(message: dict) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode("utf-8")


def _auth_cookie(token: str) -> dict:
    return {"access_token": token}


def _mission_body(cn: str) -> dict:
    return {
        "reason": "investigate prometheus scrape path",
        "duration_sec": 300,
        "tasks": [
            {"agent_cn": cn, "filter": {"proto": "tcp", "ports": [443]}},
        ],
    }


# ── FakeAgent (TLS server stand-in for a netvisor-agent listener) ──────


class FakeAgent:
    """Minimal TLS server mirroring the agent side of PROTOCOL.md:

    - TLS 1.3 server context, verify_mode=CERT_REQUIRED against OUR
      capture CA (the agent verifies NV's client cert, like Go's
      RequireAndVerifyClientCert), presenting its own host cert issued
      from capture_ca.sign_csr (CN = <cn>).
    - Sends hello (protocol 1 by default) FIRST, echoes pong for ping
      (same seq), verifies mission-envelope signatures LOCALLY with the
      NV signing public key and answers accept -> status(running)
      (-> complete(completed) when auto_complete) and mission_stop with
      mission_status(stopped).
    - Records every received frame + signature verdict (GIL-atomic list
      appends are thread-safe enough for test assertions).
    """

    def __init__(self, cn: str, *, protocol: int = 1, auto_complete: bool = False):
        self.cn = cn
        self.protocol = protocol
        self.auto_complete = auto_complete
        self.received: list[dict] = []
        self.received_types: list[int] = []
        self.signature_results: list[bool] = []
        self.port: int | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._tmpdir: tempfile.TemporaryDirectory | None = None

    def start(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._thread = threading.Thread(
            target=self._run, name=f"fake-agent-{self.cn}", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(timeout=10):
            self.stop()
            raise RuntimeError("fake agent failed to start")

    def stop(self) -> None:
        if self._server is not None and self._loop is not None:
            if self._loop.is_running():
                self._loop.call_soon_threadsafe(self._server.close)
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._tmpdir is not None:
            self._tmpdir.cleanup()

    def __enter__(self) -> "FakeAgent":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        finally:
            self._loop.close()

    async def _serve(self) -> None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.verify_mode = ssl.CERT_REQUIRED  # agent REQUIRES the NV client cert
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ca = capture_ca.get_capture_ca()
        ctx.load_verify_locations(
            cadata=ca.cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
        )
        cert_path, key_path = self._issue_agent_cert()
        ctx.load_cert_chain(cert_path, key_path)
        server = await asyncio.start_server(self._handle, "127.0.0.1", 0, ssl=ctx)
        self._server = server
        self.port = server.sockets[0].getsockname()[1]
        self._ready.set()
        async with server:
            try:
                await server.serve_forever()
            except asyncio.CancelledError:
                pass  # stop() closes the server (cancels the serving future)
        # Server closed (stop()): cancel lingering connection handlers so
        # the loop shuts down without pending-task warnings.
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _issue_agent_cert(self) -> tuple[str, str]:
        """A host cert for CN=<cn> issued by OUR capture CA (the CSR flow
        the real agents use, minus the HTTP roundtrip)."""
        key = ec.generate_private_key(ec.SECP256R1())
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, self.cn)]))
            .sign(key, hashes.SHA256())
        )
        cert = capture_ca.sign_csr(csr)
        cert_path = Path(self._tmpdir.name) / "agent.crt"
        key_path = Path(self._tmpdir.name) / "agent.key"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return str(cert_path), str(key_path)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            hello = {
                "type": "hello",
                "protocol": self.protocol,
                "agent_id": self.cn,
                "version": "test-agent",
                "capabilities": {
                    "protocol": 1,
                    "agent_id": self.cn,
                    "generated_at": "2026-12-04T10:00:00Z",
                    "interfaces": [
                        {"name": "eth0", "ifindex": 2, "mtu": 1500, "ips": ["10.0.0.5"]}
                    ],
                    "listeners": [{"proto": "tcp", "port": 443}],
                },
            }
            writer.write(frame_codec.encode_frame(frame_codec.HELLO, _json_bytes(hello)))
            await writer.drain()
            while True:
                frame_type, payload = await frame_codec.read_frame(reader)
                self.received_types.append(frame_type)
                if frame_type == frame_codec.CHUNK:
                    self.received.append({"_binary": len(payload)})
                    continue
                message = json.loads(payload.decode("utf-8"))
                self.received.append(message)
                await self._respond(writer, frame_type, message)
        except (ConnectionError, frame_codec.FrameError, OSError, ValueError):
            pass  # connection dropped or protocol violation; the test
            # double just ends its handler
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _respond(
        self, writer: asyncio.StreamWriter, frame_type: int, message: dict
    ) -> None:
        if frame_type == frame_codec.PING:
            await self._send(
                writer,
                frame_codec.PONG,
                {"type": "pong", "seq": message.get("seq"), "ts": message.get("ts")},
            )
        elif frame_type == frame_codec.MISSION:
            if self._verify_signature(message):
                self.signature_results.append(True)
                mission_id = message["payload"]["mission_id"]
                await self._send(
                    writer,
                    frame_codec.MISSION_ACCEPT,
                    {"type": "mission_accept", "mission_id": mission_id},
                )
                await self._send(
                    writer,
                    frame_codec.MISSION_STATUS,
                    {
                        "type": "mission_status",
                        "mission_id": mission_id,
                        "state": "running",
                        "detail": "capture started",
                    },
                )
                if self.auto_complete:
                    await self._send(
                        writer,
                        frame_codec.MISSION_COMPLETE,
                        {
                            "type": "mission_complete",
                            "mission_id": mission_id,
                            "state": "completed",
                            "detail": "window_end",
                            "packets": 3,
                            "bytes": 120,
                            "chunks_sent": 1,
                            "chunks_dropped": 0,
                        },
                    )
            else:
                self.signature_results.append(False)
                await self._send(
                    writer,
                    frame_codec.MISSION_REFUSE,
                    {
                        "type": "mission_refuse",
                        "mission_id": message["payload"]["mission_id"],
                        "code": "bad_signature",
                        "detail": "signature verification failed",
                    },
                )
        elif frame_type == frame_codec.MISSION_STOP:
            await self._send(
                writer,
                frame_codec.MISSION_STATUS,
                {
                    "type": "mission_status",
                    "mission_id": message.get("mission_id"),
                    "state": "stopped",
                    "detail": "stopped",
                },
            )
        # ERROR / unknown types: recorded only, no response.

    async def _send(self, writer: asyncio.StreamWriter, frame_type: int, message: dict) -> None:
        writer.write(frame_codec.encode_frame(frame_type, _json_bytes(message)))
        await writer.drain()

    def _verify_signature(self, envelope: dict) -> bool:
        """Mirror the agent's verification: re-serialize the DECODED
        payload canonically and verify the ed25519 signature against the
        NV signing public key."""
        try:
            signature = base64.b64decode(envelope["sig"])
            public = ed25519.Ed25519PublicKey.from_public_bytes(
                base64.b64decode(capture_ca.get_signing_public_key_base64())
            )
            public.verify(
                signature, capture_ca.canonical_mission_payload(envelope["payload"])
            )
            return True
        except Exception:
            return False


# ── DB polling helpers (fresh short-lived sessions see other threads) ──


def _db_read(query_fn):
    with SessionLocal() as session:
        return query_fn(session)


def _latest_task(cn: str):
    def query(session):
        return (
            session.query(CaptureMissionTask)
            .filter_by(agent_cn=cn)
            .order_by(CaptureMissionTask.id.desc())
            .first()
        )

    return _db_read(query)


def wait_task_state(cn: str, state: str, timeout: float = 15.0) -> None:
    """Poll the DB (fresh session per round) until the agent's latest
    task row reaches the state."""
    assert _latest_task(cn) is not None, f"no task row for {cn}"
    wait_until(
        lambda: _latest_task(cn).state == state,
        timeout=timeout,
        message=f"task for {cn} never reached {state}",
    )


def _latest_mission(cn: str):
    def query(session):
        task = (
            session.query(CaptureMissionTask)
            .options(joinedload(CaptureMissionTask.mission))
            .filter_by(agent_cn=cn)
            .order_by(CaptureMissionTask.id.desc())
            .first()
        )
        return task.mission if task else None

    return _db_read(query)


def _agent_row(cn: str):
    return _db_read(lambda session: session.query(CaptureAgent).filter_by(cn=cn).first())


def _audit_actions(mission_id: str) -> list[str]:
    def query(session):
        return [
            row.action
            for row in session.query(CaptureAudit).filter_by(mission_id=mission_id).all()
        ]

    return _db_read(query)


def _make_dial_agent(db, cn: str, port: int) -> None:
    """Registry row pointing at the fake agent's listener."""
    agent_registry.upsert_agent(db, cn, listen_addr="127.0.0.1", listen_port=port)
    agent = agent_registry.get_agent(db, cn)
    agent.approved_manifest = {
        "approved_ports": [443],
        "allow_unfiltered_capture": False,
    }
    agent.capabilities = None  # replaced by the hello's capability sheet
    db.commit()


# ── Full happy path THROUGH the HTTP API ───────────────────────────────


class TestLoopbackHappyPath:
    def test_offer_accept_running_then_stop(self, dialer_env, db, user, client):
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            assert resp.json()["tasks"][0]["state"] == "pending"

            wait_task_state(cn, "running")
            mission = _latest_mission(cn)
            assert mission.state == "running"
            assert mission.started_at is not None

            # The fake agent verified the offer signature with the NV key.
            assert agent.signature_results == [True]
            envelope = agent.received[0]
            assert envelope["type"] == "mission"
            assert envelope["key_id"].startswith("nv-ed25519-")
            payload = envelope["payload"]
            assert payload["host"] == cn  # host == agent identity
            assert payload["owner"] == user[0].username  # owner from the JWT
            assert payload["reason"] == "investigate prometheus scrape path"
            assert payload["filter"]["proto"] == "tcp"
            assert payload["filter"]["ports"] == [443]
            issued = datetime.strptime(
                payload["issued_at"], "%Y-%m-%dT%H:%M:%SZ"
            ).replace(tzinfo=UTC)
            window_end = datetime.strptime(
                payload["window_end"], "%Y-%m-%dT%H:%M:%SZ"
            ).replace(tzinfo=UTC)
            assert (window_end - issued).total_seconds() == 300  # hard end

            actions = _audit_actions(mission_id)
            assert "mission_created" in actions
            assert "mission_offered" in actions
            assert "mission_accepted" in actions

            resp = client.post(
                f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
            )
            assert resp.status_code == 200
            wait_task_state(cn, "stopped")
            mission = _latest_mission(cn)
            assert mission.state == "stopped"
            assert mission.ended_at is not None
            assert "mission_stop_requested" in _audit_actions(mission_id)
            stop_frames = [m for m in agent.received if m.get("type") == "mission_stop"]
            assert len(stop_frames) >= 1
            assert stop_frames[0]["mission_id"] == mission_id

    def test_mission_complete_is_terminal(self, dialer_env, db, user, client):
        """mission_complete drives the terminal transition + closing stats."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, auto_complete=True) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]

            wait_task_state(cn, "completed")
            mission = _latest_mission(cn)
            assert mission.state == "completed"
            assert mission.ended_at is not None

            def complete_audit(session):
                return (
                    session.query(CaptureAudit)
                    .filter_by(mission_id=mission_id, action="mission_complete")
                    .one()
                )

            audit = _db_read(complete_audit)
            assert audit.detail["state"] == "completed"
            assert audit.detail["packets"] == 3
            assert audit.detail["bytes"] == 120
            assert audit.detail["chunks_sent"] == 1
            assert audit.detail["chunks_dropped"] == 0


# ── Heartbeat (PROTOCOL.md section 2) ──────────────────────────────────


class TestHeartbeat:
    def test_ping_pong_keeps_connection_alive(
        self, dialer_env, db, user, client, monkeypatch
    ):
        # Short DB flush interval so last_seen advances are visible fast.
        monkeypatch.setattr(dialer_module, "LAST_SEEN_FLUSH_SEC", 1.0)
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn) as agent:  # holds the mission running
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            wait_task_state(cn, "running")
            assert _agent_row(cn).status == "online"
            seen_before = _agent_row(cn).last_seen_at
            assert seen_before is not None

            def pings():
                return [m for m in agent.received if m.get("type") == "ping"]
            # heartbeat is 4s; two round trips prove sustained keepalive
            wait_until(lambda: len(pings()) >= 2, timeout=15, message="no pings received")
            ping = pings()[0]
            assert isinstance(ping["seq"], int)
            assert ping["ts"].endswith("Z")

            def last_seen_advanced():
                row = _agent_row(cn)
                return row.last_seen_at is not None and row.last_seen_at > seen_before

            wait_until(last_seen_advanced, timeout=15, message="last_seen_at not advanced")
            # Connection stayed alive across the pongs; the mission is
            # still running (no reconnect re-offer happened).
            assert _latest_task(cn).state == "running"
            assert _agent_row(cn).status == "online"
            assert agent.signature_results == [True]  # offered exactly once


# ── Hello handling ─────────────────────────────────────────────────────


class TestHello:
    def test_capability_sheet_landed(self, dialer_env, db):
        cn = _unique_cn()
        with FakeAgent(cn) as agent:
            _make_dial_agent(db, cn, agent.port)
            dialer_module._get_dialer().ensure_agent_connection(cn)
            wait_until(
                lambda: _agent_row(cn).status == "online",
                timeout=15,
                message="agent never marked online",
            )
            sheet = _agent_row(cn).capabilities
            assert sheet["protocol"] == 1
            assert sheet["agent_id"] == cn
            assert sheet["interfaces"][0]["name"] == "eth0"
            assert sheet["listeners"] == [{"proto": "tcp", "port": 443}]
            assert _agent_row(cn).last_seen_at is not None

    def test_bad_protocol_hello_rejected(self, dialer_env, db, user, client):
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, protocol=2) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201

            def errors():
                return [m for m in agent.received if m.get("type") == "error"]
            wait_until(
                lambda: len(errors()) >= 1,
                timeout=15,
                message="no error frame received",
            )
            assert errors()[0]["code"] == "protocol_version"
            # NV closed: the task is never offered.
            time.sleep(1.5)
            assert _latest_task(cn).state == "pending"


# ── Identity checks ────────────────────────────────────────────────────


class TestIdentityChecks:
    def test_cn_mismatch_rejected(self, dialer_env, db, user, client, caplog):
        _, token = user
        row_cn = _unique_cn("agent-a")  # registry row NV dials expecting
        cert_cn = _unique_cn("agent-b")  # CN the fake agent actually presents
        with FakeAgent(cert_cn) as agent:
            _make_dial_agent(db, row_cn, agent.port)
            with caplog.at_level("WARNING", logger="netvisor.dialer"):
                resp = client.post(
                    "/api/capture/missions",
                    json=_mission_body(row_cn),
                    cookies=_auth_cookie(token),
                )
                assert resp.status_code == 201
                # The task never reaches running: NV closes on the
                # identity mismatch BEFORE processing the hello.
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    assert _latest_task(row_cn).state == "pending"
                    time.sleep(0.2)

                wait_until(
                    lambda: any(
                        "CN mismatch" in r.getMessage() and cert_cn in r.getMessage()
                        for r in caplog.records
                    ),
                    timeout=10,
                    message="CN mismatch warning not logged",
                )
                wait_until(
                    lambda: _agent_row(row_cn).status == "offline",
                    timeout=15,
                    message="agent not marked offline",
                )
            assert agent.received == []  # no mission frames ever sent


# ── Frame codec (PROTOCOL.md section 1) ────────────────────────────────


class TestFrameCodec:
    def test_encode_read_roundtrip(self):
        async def scenario():
            payload = _json_bytes({"type": "ping", "seq": 7})
            reader = asyncio.StreamReader()
            reader.feed_data(frame_codec.encode_frame(frame_codec.PING, payload))
            reader.feed_eof()
            return await frame_codec.read_frame(reader)

        frame_type, payload = asyncio.run(scenario())
        assert frame_type == frame_codec.PING
        assert json.loads(payload.decode("utf-8")) == {"type": "ping", "seq": 7}

    def test_length_field_counts_type_byte_not_length_bytes(self):
        wire = frame_codec.encode_frame(frame_codec.MISSION, b"abc")
        assert int.from_bytes(wire[:4], "big") == 4  # 1 + 3
        assert wire[4] == frame_codec.MISSION
        assert len(wire) == 4 + 4  # header + len field value

    def test_empty_payload_allowed(self):
        async def scenario():
            reader = asyncio.StreamReader()
            reader.feed_data(frame_codec.encode_frame(frame_codec.HELLO, b""))
            reader.feed_eof()
            return await frame_codec.read_frame(reader)

        frame_type, payload = asyncio.run(scenario())
        assert frame_type == frame_codec.HELLO
        assert payload == b""

    def test_oversized_length_raises_frame_error(self):
        async def scenario():
            reader = asyncio.StreamReader()
            reader.feed_data(
                struct.pack(">IB", frame_codec.MAX_FRAME_BYTES + 1, frame_codec.HELLO)
            )
            reader.feed_eof()
            await frame_codec.read_frame(reader)

        with pytest.raises(frame_codec.FrameError):
            asyncio.run(scenario())

    def test_zero_length_raises_frame_error(self):
        async def scenario():
            reader = asyncio.StreamReader()
            reader.feed_data(struct.pack(">IB", 0, frame_codec.HELLO))
            reader.feed_eof()
            await frame_codec.read_frame(reader)

        with pytest.raises(frame_codec.FrameError):
            asyncio.run(scenario())

    def test_encode_frame_rejects_oversize_payload(self):
        with pytest.raises(ValueError):
            frame_codec.encode_frame(
                frame_codec.CHUNK, b"x" * frame_codec.MAX_FRAME_BYTES
            )

    def test_truncated_frame_raises_connection_error(self):
        async def scenario():
            reader = asyncio.StreamReader()
            reader.feed_data(b"\x00")  # partial header, then EOF
            reader.feed_eof()
            await frame_codec.read_frame(reader)

        with pytest.raises(ConnectionError):
            asyncio.run(scenario())


# ── NV client certificate (capture_ca) ─────────────────────────────────


def _spki(cert: x509.Certificate) -> bytes:
    return cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


class TestEnsureNvClientCert:
    def test_issues_client_cert_chained_to_ca(self, dialer_env):
        cert_pem, key_pem = capture_ca.ensure_nv_client_cert()
        cert = x509.load_pem_x509_certificate(cert_pem.encode("ascii"))
        cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
        assert cn == capture_ca.NV_CLIENT_CN
        # Persisted under capture_ca_dir with the documented file names.
        assert (dialer_env / "nv-mission-client.crt").read_bytes().decode("ascii") == cert_pem
        assert (dialer_env / "nv-mission-client.key").read_bytes().decode("ascii") == key_pem
        # Issued by the capture CA (verify against the CA trust anchor).
        ca = capture_ca.get_capture_ca()
        cert.verify_directly_issued_by(ca.cert)
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        assert ExtendedKeyUsageOID.CLIENT_AUTH in eku

    def test_second_call_returns_same_material(self, dialer_env):
        first = capture_ca.ensure_nv_client_cert()
        capture_ca.reset_capture_ca_cache()  # forces a disk reload
        second = capture_ca.ensure_nv_client_cert()
        assert first == second  # idempotent: same material, never regenerated
        assert _spki(x509.load_pem_x509_certificate(first[0].encode())) == _spki(
            x509.load_pem_x509_certificate(second[0].encode())
        )

    def test_half_present_material_raises(self, dialer_env):
        capture_ca.ensure_nv_client_cert()
        (dialer_env / "nv-mission-client.key").unlink()
        capture_ca.reset_capture_ca_cache()
        with pytest.raises(CaptureCAError):
            capture_ca.ensure_nv_client_cert()
