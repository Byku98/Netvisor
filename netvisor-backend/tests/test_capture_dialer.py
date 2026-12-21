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
import contextlib
import gzip
import hashlib
import io
import json
import ssl
import struct
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from scapy.all import IP, UDP, Ether, Raw
from scapy.utils import PcapWriter
from sqlalchemy.orm import joinedload

from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import (
    CaptureAgent,
    CaptureAudit,
    CaptureChunk,
    CaptureMission,
    CaptureMissionTask,
)
from src.services import (
    agent_registry,
    capture_ca,
    capture_lifecycle,
    chunk_ingest,
    frame_codec,
    mission_live,
    mission_service,
)
from src.services import dialer as dialer_module
from src.services.arm_registry import ARM_REGISTRY
from src.services.capture_ca import CaptureCAError


def wait_until(predicate, timeout=15.0, interval=0.2, message="condition not met"):
    """Poll a predicate until it holds or the timeout hits (assert)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"{message} within {timeout}s")


def _unique_cn(prefix: str = "agent") -> str:
    """Unique agent CN per test (the test DB is shared across tests and
    route commits persist — see _unique_cn in test_capture_missions.py)."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _json_bytes(message: dict) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode("utf-8")


def make_classic_pcap_gz(n_packets: int = 2) -> bytes:
    """A tiny classic pcap, gzipped — the exact chunk body a real agent
    writes (PROTOCOL.md section 7: little-endian pcap magic d4 c3 b2 a1
    on disk, version 2.4, snaplen 65535, LINKTYPE_ETHERNET=1, microsecond
    timestamps), built with struct so tests exercise the REAL format."""
    # Global header: magic, version 2.4, thiszone, sigfigs, snaplen, network.
    header = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    body = b""
    base_ts = 1764800000  # fixed epoch second; micro second field = 0
    for i in range(n_packets):
        eth = (
            b"\xaa\xbb\xcc\xdd\xee\xff"
            + b"\x11\x22\x33\x44\x55\x66"
            + struct.pack(">H", 0x0800)
        )
        data = b"payload-%d" % i
        frame = eth + data
        # Per-packet header: ts_sec, ts_usec, incl_len, orig_len.
        body += struct.pack("<IIII", base_ts + i, 0, len(frame), len(frame)) + frame
    # mtime=0: byte-deterministic output — the PROTOCOL.md section 4 rule
    # "chunk payloads are identical bytes for a given (mission_id, seq)"
    # is exercised literally by the reconnect replay test.
    return gzip.compress(header + body, mtime=0)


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
    - Sends hello (protocol 1 by default) FIRST (unless send_hello=False
      or first_frame overrides it), echoes pong for ping (same seq),
      verifies mission-envelope signatures LOCALLY with the NV signing
      public key and answers accept -> status(running)
      (-> complete(completed) when auto_complete) and mission_stop with
      mission_status(stopped). Optional fault injection (refuse /
      silent_stop / poison / chunk stream / bogus_starting) drives the
      error-path tests.
    - Records every received frame + signature verdict (GIL-atomic list
      appends are thread-safe enough for test assertions).
    - stop() really disconnects NV: it cancels the serve loop and every
      connection handler so their writers close (EOF).
    """

    def __init__(
        self,
        cn: str,
        *,
        protocol: int = 1,
        auto_complete: bool = False,
        refuse: tuple[str, str] | None = None,
        silent_stop: bool = False,
        hello_agent_id: str | None = None,
        hostname: str | None = None,
        send_hello: bool = True,
        first_frame: str | None = None,
        poison: str | None = None,
        chunk_interval: float | None = None,
        chunk_after_accept: bool = False,
        chunk_plan: list[int] | None = None,
        chunks_on_connect: list[tuple[str, int]] | None = None,
        chunk_malformed: str | None = None,
        chunk_after_stop: bool = False,
        bogus_starting: bool = False,
        chunk_bodies: dict[int, bytes] | None = None,
        complete_stats: dict | None = None,
        unknown_stop: bool = False,
        two_phase: bool = True,
        never_accept: bool = False,
        hold_release: bool = False,
    ):
        self.cn = cn
        self.protocol = protocol
        self.auto_complete = auto_complete
        # Refuse every offer with this (code, detail) instead of accepting.
        self.refuse = refuse
        # Record mission_stop but never confirm it (the NV task stays in
        # the NV-internal "stopping" state — reconnect re-send tests).
        self.silent_stop = silent_stop
        # Answer mission_stop with a TERMINAL mission_status(failed)
        # instead of status(stopped) — simulates the agent that restarted
        # mid-mission and no longer knows the mission (the fixed agent's
        # PROTOCOL.md section 3 behaviour).
        self.unknown_stop = unknown_stop
        # Override hello.agent_id (identity spoofing checks).
        self.hello_agent_id = hello_agent_id
        # Optional hello.hostname (issue #39); None mirrors an old agent
        # that omits the additive field.
        self.hostname = hostname
        # send_hello=False: stay silent after TLS (NV must hit the hello
        # timeout). first_frame: send this INSTEAD of hello ("pong"), or
        # the agent's single-connection dial refusal ("error_busy": error
        # frame code=busy, then close — agent.go Run).
        self.send_hello = send_hello
        self.first_frame = first_frame
        # Send one broken frame right after the FIRST ping of every
        # connection (NV is inside its session loop then): "error",
        # "unknown" or "malformed".
        self.poison = poison
        # Stream chunk frames every <interval> seconds after an accept
        # (ping-cadence regression test), or send exactly one chunk.
        self.chunk_interval = chunk_interval
        self.chunk_after_accept = chunk_after_accept
        # Send chunks with these seqs (in order) after an accept — drives
        # out-of-order / duplicate delivery scenarios.
        self.chunk_plan = chunk_plan
        # Replay (mission_id, seq) chunk payloads right after hello on
        # EVERY connection — the real agent unparks buffered chunks with
        # a fresh attempt window on reconnect (PROTOCOL.md section 4).
        self.chunks_on_connect = chunks_on_connect
        # Send a MALFORMED chunk instead of a valid one after an accept:
        # "bad_gzip_magic" | "truncated_header" | "empty_payload".
        self.chunk_malformed = chunk_malformed
        # Send one final chunk right after answering mission_stop (§3
        # graceful stop: the agent flushes the partial chunk and delivers
        # buffered chunks AFTER the stop).
        self.chunk_after_stop = chunk_after_stop
        # Per-seq chunk BODIES (gzipped pcaps): the live-topology tests
        # stream REAL IP/UDP packets instead of make_classic_pcap_gz's
        # raw Ethernet frames, with a distinct capture per seq.
        self.chunk_bodies = chunk_bodies or {}
        # Send a bogus mission_status(starting) right after status(running)
        # (status-downgrade guard test).
        self.bogus_starting = bogus_starting
        # Overrides for the auto mission_complete closing stats (defaults
        # mirror the protocol example). Used by the finalization tests to
        # produce matching / mismatching / dropped-counter scenarios.
        self.complete_stats = complete_stats or {}
        # Two-phase start (issue #16): True (default) mirrors the REAL
        # agent — accept PREPARES (no status frame, capture closed) and
        # only mission_release opens it. False reproduces the retired
        # single-phase behaviour (accept -> immediate status(running)).
        self.two_phase = two_phase
        # never_accept=True: verify + record the offer but never answer it
        # (no accept, no refuse) — the arm-phase straggler for the
        # partial-arm/zero-armed timeout tests.
        self.never_accept = never_accept
        # hold_release=True: accept + arm, but a mission_release is
        # recorded only — the capture never opens and no status frame
        # goes out, so the task stays "starting" after the release (the
        # never-re-arms invariant test's released-but-silent host).
        self.hold_release = hold_release
        # Mission ids this double has accepted but not yet released.
        self.armed: set[str] = set()
        self.received: list[dict] = []
        self.received_times: list[float] = []  # monotonic, aligned with received
        self.received_types: list[int] = []
        self.signature_results: list[bool] = []
        self.chunks_sent = 0  # chunk frames streamed TO NV
        # Exact gzip bodies sent per (mission_id, seq) — byte-identity
        # assertions for what NV persisted.
        self.sent_chunks: list[dict] = []
        self.connection_starts: list[float] = []
        self.connection_ends: list[float] = []
        self.port: int | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._tmpdir: tempfile.TemporaryDirectory | None = None
        self._tasks: list[asyncio.Task] = []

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
        if self._loop is not None and self._loop.is_running():
            def _shutdown():
                # Runs on the agent loop: cancel the serve loop AND every
                # connection handler so their writers close — a stopped
                # fake agent must actually disconnect NV (EOF), otherwise
                # reconnect tests would wait on a zombie connection
                # forever.
                tasks = [
                    t for t in asyncio.all_tasks() if t is not asyncio.current_task()
                ]
                for task in tasks:
                    task.cancel()
                if self._server is not None:
                    self._server.close()

            self._loop.call_soon_threadsafe(_shutdown)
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
        except asyncio.CancelledError:
            pass  # stop() cancelled the serve loop: clean shutdown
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
        self.connection_starts.append(time.monotonic())
        poisoned = False
        try:
            if self.first_frame is not None:
                # Deliberately wrong first frame (NV must reject it).
                if self.first_frame == "pong":
                    await self._send(
                        writer,
                        frame_codec.PONG,
                        {"type": "pong", "seq": 1, "ts": "2026-12-04T10:00:00Z"},
                    )
                elif self.first_frame == "error_busy":
                    # The agent's single-connection refusal (agent.go Run:
                    # a second concurrent connection receives an error
                    # frame code=busy "agent already has an NV connection"
                    # and is closed) — the exact frame shape NV must
                    # classify as a BUSY-type dial refusal (issue #22).
                    await self._send(
                        writer,
                        frame_codec.ERROR,
                        {
                            "type": "error",
                            "code": "busy",
                            "detail": "agent already has an NV connection",
                        },
                    )
                    return  # the real agent closes right after refusing
            elif not self.send_hello:
                pass  # stay silent: NV must hit the hello timeout
            else:
                hello = {
                    "type": "hello",
                    "protocol": self.protocol,
                    "agent_id": self.hello_agent_id if self.hello_agent_id else self.cn,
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
                if self.hostname is not None:
                    hello["hostname"] = self.hostname
                writer.write(frame_codec.encode_frame(frame_codec.HELLO, _json_bytes(hello)))
                await writer.drain()
            if self.chunks_on_connect:
                # Reconnect unpark simulation: buffered chunks go out
                # right after hello, before any offer/dispatch (a running
                # mission is never re-offered, yet its chunks ARE
                # re-delivered — PROTOCOL.md section 4).
                for mission_id, seq in self.chunks_on_connect:
                    await self._send_chunk(writer, mission_id, seq)
            while True:
                frame_type, payload = await frame_codec.read_frame(reader)
                self.received_types.append(frame_type)
                self.received_times.append(time.monotonic())
                if frame_type == frame_codec.CHUNK:
                    self.received.append({"_binary": len(payload)})
                    continue
                message = json.loads(payload.decode("utf-8"))
                self.received.append(message)
                if not poisoned and self.poison and frame_type == frame_codec.PING:
                    # NV is inside its session loop now: inject the broken
                    # frame instead of the pong.
                    poisoned = True
                    await self._send_poison(writer)
                    continue
                await self._respond(writer, frame_type, message)
        except (ConnectionError, frame_codec.FrameError, OSError, ValueError):
            pass  # connection dropped or protocol violation; the test
            # double just ends its handler
        finally:
            self.connection_ends.append(time.monotonic())
            try:
                writer.close()
            except Exception:
                pass

    async def _send_poison(self, writer: asyncio.StreamWriter) -> None:
        if self.poison == "error":
            await self._send(
                writer,
                frame_codec.ERROR,
                {"type": "error", "code": "busy", "detail": "poison error frame"},
            )
        elif self.poison == "unknown":
            writer.write(
                frame_codec.encode_frame(0x7F, _json_bytes({"type": "mystery"}))
            )
            await writer.drain()
        elif self.poison == "malformed":
            writer.write(
                frame_codec.encode_frame(frame_codec.MISSION_STATUS, b"not-json")
            )
            await writer.drain()

    async def _send_chunk(
        self, writer: asyncio.StreamWriter, mission_id: str, seq: int
    ) -> None:
        """One binary chunk frame, wire-shaped per PROTOCOL.md section 4
        (id_len + id + seq BE + gzipped classic pcap)."""
        ident = mission_id.encode("utf-8")
        gzip_data = self.chunk_bodies.get(seq) or make_classic_pcap_gz()
        payload = (
            struct.pack(">B", len(ident))
            + ident
            + struct.pack(">I", seq)
            + gzip_data
        )
        writer.write(frame_codec.encode_frame(frame_codec.CHUNK, payload))
        await writer.drain()
        self.chunks_sent += 1
        self.sent_chunks.append(
            {"mission_id": mission_id, "seq": seq, "gzip_data": gzip_data}
        )

    async def _send_malformed_chunk(
        self, writer: asyncio.StreamWriter, mission_id: str
    ) -> None:
        """One deliberately broken chunk frame (never ackable)."""
        ident = mission_id.encode("utf-8")
        if self.chunk_malformed == "bad_gzip_magic":
            body = b"\x00\x01not-gzip"
            payload = struct.pack(">B", len(ident)) + ident + struct.pack(">I", 0) + body
        elif self.chunk_malformed == "truncated_header":
            # Header claims a mission id but the seq field is cut off.
            payload = struct.pack(">B", len(ident)) + ident + b"\x00\x00"
        elif self.chunk_malformed == "empty_payload":
            payload = b""
        else:
            raise AssertionError(f"unknown chunk_malformed mode {self.chunk_malformed!r}")
        writer.write(frame_codec.encode_frame(frame_codec.CHUNK, payload))
        await writer.drain()
        self.chunks_sent += 1

    async def _stream_chunks(self, writer: asyncio.StreamWriter, mission_id: str) -> None:
        seq = 0
        try:
            while True:
                await asyncio.sleep(self.chunk_interval)
                await self._send_chunk(writer, mission_id, seq)
                seq += 1
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError):
            pass  # NV closed the connection; the streamer ends quietly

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
            verified = self._verify_signature(message)
            self.signature_results.append(verified)
            mission_id = message["payload"]["mission_id"]
            if self.refuse is not None:
                code, detail = self.refuse
                await self._send(
                    writer,
                    frame_codec.MISSION_REFUSE,
                    {
                        "type": "mission_refuse",
                        "mission_id": mission_id,
                        "code": code,
                        "detail": detail,
                    },
                )
                return
            if not verified:
                await self._send(
                    writer,
                    frame_codec.MISSION_REFUSE,
                    {
                        "type": "mission_refuse",
                        "mission_id": mission_id,
                        "code": "bad_signature",
                        "detail": "signature verification failed",
                    },
                )
                return
            if self.never_accept:
                # Straggler simulation (two-phase start tests): the offer
                # is verified and recorded, but NEVER answered — the NV
                # arm phase must time out for this host.
                return
            await self._send(
                writer,
                frame_codec.MISSION_ACCEPT,
                {"type": "mission_accept", "mission_id": mission_id},
            )
            # Two-phase start (issue #16): the agent PREPARES on accept and
            # does NOT open capture until mission_release arrives — the
            # status(running) frame and everything that follows move to the
            # release branch below.
            self.armed.add(mission_id)
            if not self.two_phase:
                await self._post_accept(writer, mission_id)
        elif frame_type == frame_codec.MISSION_RELEASE:
            mission_id = message.get("mission_id")
            if self.hold_release and mission_id in self.armed:
                # hold_release mode: armed but the release is recorded
                # only — the capture never opens, no status frame goes
                # out (the task stays "starting" post-release; the
                # never-re-arms invariant test uses this).
                return
            if mission_id in self.armed:
                self.armed.discard(mission_id)
                await self._post_accept(writer, mission_id)
            # A release for a mission this double never accepted: recorded
            # only (no response).
        elif frame_type == frame_codec.MISSION_STOP:
            if self.unknown_stop:
                # Agent restarted: the mission is unknown to it -> a
                # terminal mission_status(failed) (PROTOCOL.md section 3),
                # the frame shape NV's stop-across-restart recovery relies on.
                await self._send(
                    writer,
                    frame_codec.MISSION_STATUS,
                    {
                        "type": "mission_status",
                        "mission_id": message.get("mission_id"),
                        "state": "failed",
                        "detail": "mission unknown to this agent (agent restarted?)",
                    },
                )
                return
            if self.silent_stop:
                return  # recorded above; never confirmed
            if self.chunk_after_stop:
                # §3 graceful stop: the agent flushes the partial chunk
                # and delivers buffered chunks BEFORE reporting status
                # stopped ("...flushes the partial chunk, delivers
                # buffered chunks best-effort, then reports status
                # stopped").
                await self._send_chunk(writer, message.get("mission_id"), 0)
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

    async def _post_accept(
        self, writer: asyncio.StreamWriter, mission_id: str
    ) -> None:
        """The post-accept (i.e. post-release in the two-phase default)
        sequence: status(running) first — the REAL starting -> running
        transition — then the optional bogus-downgrade / chunk-stream /
        auto-complete payloads driven by the constructor flags."""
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
        if self.bogus_starting:
            await self._send(
                writer,
                frame_codec.MISSION_STATUS,
                {
                    "type": "mission_status",
                    "mission_id": mission_id,
                    "state": "starting",
                    "detail": "bogus downgrade",
                },
            )
        if self.chunk_after_accept:
            await self._send_chunk(writer, mission_id, 0)
        for seq in self.chunk_plan or []:
            await self._send_chunk(writer, mission_id, seq)
        if self.chunk_malformed:
            await self._send_malformed_chunk(writer, mission_id)
        if self.chunk_interval is not None:
            self._tasks.append(
                asyncio.create_task(self._stream_chunks(writer, mission_id))
            )
        if self.auto_complete:
            complete = {
                "type": "mission_complete",
                "mission_id": mission_id,
                "state": "completed",
                "detail": "window_end",
                "packets": 3,
                "bytes": 120,
                "chunks_sent": 1,
                "chunks_dropped": 0,
            }
            complete.update(self.complete_stats)
            await self._send(
                writer,
                frame_codec.MISSION_COMPLETE,
                complete,
            )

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


def _chunk_rows(mission_id: str, agent_cn: str | None = None) -> list:
    def query(session):
        q = session.query(CaptureChunk).filter_by(mission_id=mission_id)
        if agent_cn is not None:
            q = q.filter_by(agent_cn=agent_cn)
        return q.order_by(CaptureChunk.seq.asc()).all()

    return _db_read(query)


def _agent_audit_rows(cn: str, action: str) -> list:
    def query(session):
        return session.query(CaptureAudit).filter_by(agent_cn=cn, action=action).all()

    return _db_read(query)


def _chunk_acks(agent) -> list[dict]:
    return [m for m in agent.received if m.get("type") == "chunk_ack"]


def _make_dial_agent(db, cn: str, port: int) -> None:
    """Registry row pointing at the fake agent's listener, marked ONLINE:
    the create-mission pre-flight (issue #16, frozen decision #6)
    hard-blocks missions to non-online agents, and the FakeAgent IS
    listening."""
    agent_registry.upsert_agent(db, cn, listen_addr="127.0.0.1", listen_port=port)
    agent = agent_registry.get_agent(db, cn)
    agent.approved_manifest = {
        "approved_ports": [443],
        "allow_unfiltered_capture": False,
    }
    agent.capabilities = None  # replaced by the hello's capability sheet
    agent_registry.mark_online(db, cn)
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
            # A USER stop confirmed by the agent reads as a FINISHED
            # capture: the mission's final aggregate is "completed"
            # ("stopped" stays for abnormal ends only).
            assert mission.state == "completed"
            assert mission.ended_at is not None
            task = _latest_task(cn)
            assert task.stopped_by_user is True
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


# ── Mission-stop reliability (agent restarted mid-mission) ─────────────


class TestMissionStopReliability:
    def test_unknown_stop_failed_status_frees_task(
        self, dialer_env, db, user, client
    ):
        """FIX A end-to-end over real TLS loopback: the agent restarted
        mid-mission, NV stops it, the agent does not KNOW the mission and
        answers mission_stop with a terminal mission_status(failed)
        (PROTOCOL.md section 3) — NV's stop-in-flight downgrade guard
        accepts the terminal confirmation, so the task leaves the
        slot-holding "stopping" state immediately and the mission
        finalizes."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, unknown_stop=True) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")

            resp = client.post(
                f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
            )
            assert resp.status_code == 200
            wait_task_state(cn, "failed")
            mission = _latest_mission(cn)
            assert mission.state == "failed"
            assert mission.ended_at is not None
            # A failed mission has no capture data: finalized WITHOUT a
            # session, nothing stuck in "stopping" for the sweep. Finalize
            # runs on the worker thread AFTER the task-state commit — poll
            # instead of asserting once (race window under xdist load).
            wait_until(
                lambda: _latest_mission(cn).finalized_at is not None,
                timeout=15.0,
                message="failed mission never finalized",
            )
            mission = _latest_mission(cn)
            assert mission.session_id is None

            # NV's stop-in-flight guard accepted the failed status and
            # audited the transition with the agent's detail.
            def status_audit(session):
                return (
                    session.query(CaptureAudit)
                    .filter_by(mission_id=mission_id, action="mission_status")
                    .all()
                )

            rows = _db_read(status_audit)
            assert any(
                row.detail.get("state") == "failed"
                and "unknown" in str(row.detail.get("detail", ""))
                for row in rows
            ), f"no mission_status(failed) audit row: {[r.detail for r in rows]}"
            # The offer WAS dispatched (the task ran) -> the agent's own
            # unknown-mission detail is kept (issue #81 diagnostic split).
            assert _latest_task(cn).agent_stats["detail"] == (
                "mission unknown to this agent (agent restarted?)"
            )

    def test_sweep_rescues_unconfirmed_stop_despite_online_agent(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """FIX B end-to-end (the fallback while agents pre-FIX-A are
        deployed): a silent_stop agent stays ONLINE, NV's stop is never
        confirmed; once the stop request is older than the orphan
        threshold the sweep must orphan the task and free the slot
        regardless of the healthy-looking connection."""
        published: list[tuple] = []
        monkeypatch.setattr(
            mission_live, "publish_status", lambda *args, **kw: published.append(args)
        )
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, silent_stop=True) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")

            resp = client.post(
                f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
            )
            assert resp.status_code == 200
            wait_task_state(cn, "stopping", timeout=10)
            # The agent is alive and online the whole time.
            assert _agent_row(cn).status == "online"

            # Age the stop request past the orphan threshold (the
            # sweep's stop_unconfirmed timestamp source).
            def backdate(session):
                row = (
                    session.query(CaptureAudit)
                    .filter_by(
                        mission_id=mission_id, action="mission_stop_requested"
                    )
                    .order_by(CaptureAudit.id.desc())
                    .first()
                )
                assert row is not None, "stop request was never audited"
                row.ts = datetime.now(UTC) - timedelta(
                    seconds=settings.capture_orphan_threshold_sec + 60
                )
                session.commit()

            _db_read(backdate)
            transitions = [
                t
                for t in capture_lifecycle.run_orphan_sweep()
                if t["mission_id"] == mission_id
            ]
            assert transitions == [{"mission_id": mission_id, "agent_cn": cn}]
            assert _latest_task(cn).state == "orphaned"
            mission = _latest_mission(cn)
            assert mission.state == "orphaned"
            assert mission.finalized_at is not None


# ── Per-host stop (issue #32) ──────────────────────────────────────────


class TestPerHostStop:
    @staticmethod
    def _two_host_body(cn1: str, cn2: str) -> dict:
        return {
            "reason": "investigate prometheus scrape path",
            "duration_sec": 300,
            "tasks": [
                {"agent_cn": cn1, "filter": {"proto": "tcp", "ports": [443]}},
                {"agent_cn": cn2, "filter": {"proto": "tcp", "ports": [443]}},
            ],
        }

    def test_per_host_stop_targets_one_agent_only(
        self, dialer_env, db, user, client
    ):
        """The per-host stop dispatches mission_stop to ONLY the targeted
        agent (whole-mission stop fans out to every non-terminal host):
        only that task flips terminal, the other host keeps capturing and
        the mission stays active."""
        _, token = user
        cn1, cn2 = _unique_cn(), _unique_cn()
        with FakeAgent(cn1) as agent1, FakeAgent(cn2) as agent2:
            _make_dial_agent(db, cn1, agent1.port)
            _make_dial_agent(db, cn2, agent2.port)
            resp = client.post(
                "/api/capture/missions",
                json=self._two_host_body(cn1, cn2),
                cookies=_auth_cookie(token),
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn1, "running")
            wait_task_state(cn2, "running")

            resp = client.post(
                f"/api/capture/missions/{mission_id}/stop/{cn1}",
                cookies=_auth_cookie(token),
            )
            assert resp.status_code == 200
            # FakeAgent answers mission_stop with mission_status(stopped):
            # only the targeted task leaves the slot-holding states.
            wait_task_state(cn1, "stopped")
            assert _latest_task(cn2).state == "running"
            stops1 = [m for m in agent1.received if m.get("type") == "mission_stop"]
            stops2 = [m for m in agent2.received if m.get("type") == "mission_stop"]
            assert [m["mission_id"] for m in stops1] == [mission_id]
            assert stops2 == []
            # The mission still aggregates as active (cn2 keeps running).
            mission = _db_read(
                lambda s: s.query(CaptureMission).filter_by(id=mission_id).first()
            )
            assert mission.state == "running"
            assert mission.ended_at is None

    def test_per_host_stop_confirmation_finalizes_mission(
        self, dialer_env, db, user, client
    ):
        """The last non-terminal task confirmed terminal through a
        per-host stop finalizes the mission via the SHARED agent-frame
        path (no handler changes were needed): user stop -> task
        "stopped" with stopped_by_user -> aggregate "completed" ->
        finalized; the per-task stop audit row carries agent_cn."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")

            resp = client.post(
                f"/api/capture/missions/{mission_id}/stop/{cn}",
                cookies=_auth_cookie(token),
            )
            assert resp.status_code == 200
            wait_task_state(cn, "stopped")
            task = _latest_task(cn)
            assert task.stopped_by_user is True
            stops = [m for m in agent.received if m.get("type") == "mission_stop"]
            assert [m["mission_id"] for m in stops] == [mission_id]

        mission = _latest_mission(cn)
        assert mission.state == "completed"
        assert mission.ended_at is not None
        # Finalize runs on the worker thread AFTER the task-state commit —
        # poll instead of asserting once (race window under xdist load).
        wait_until(
            lambda: _latest_mission(cn).finalized_at is not None,
            timeout=15.0,
            message="per-host stopped mission never finalized",
        )

        def stop_audit(session):
            return (
                session.query(CaptureAudit)
                .filter_by(mission_id=mission_id, action="mission_stop_requested")
                .one()
            )

        row = _db_read(stop_audit)
        assert row.agent_cn == cn
        assert row.detail["hosts"] == [cn]

    def test_per_host_stop_redelivered_on_reconnect(
        self, dialer_env, db, user, client
    ):
        """The per-host stop survives reconnects exactly like a
        whole-mission stop: the "stopping" task's mission_stop is re-sent
        by the fresh connection's post-hello dispatch (_pending_stops) —
        no new queueing logic — and confirmed by the next agent."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, silent_stop=True) as agent1:
            _make_dial_agent(db, cn, agent1.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")

            resp = client.post(
                f"/api/capture/missions/{mission_id}/stop/{cn}",
                cookies=_auth_cookie(token),
            )
            assert resp.status_code == 200
            # The silent agent never confirms: the task sticks in the
            # NV-internal "stopping" state (the stop request survived).
            wait_task_state(cn, "stopping", timeout=10)
            stops1 = [m for m in agent1.received if m.get("type") == "mission_stop"]
            assert [m["mission_id"] for m in stops1] == [mission_id]

        # agent1 is GONE; cycle 2: the fresh connection re-sends the stop
        # for the still-"stopping" task and this agent confirms it.
        with FakeAgent(cn) as agent2:
            with SessionLocal() as session:
                agent_registry.upsert_agent(
                    session, cn, listen_addr="127.0.0.1", listen_port=agent2.port
                )
                session.commit()
            wait_task_state(cn, "stopped", timeout=25)
            stops2 = [m for m in agent2.received if m.get("type") == "mission_stop"]
            assert [m["mission_id"] for m in stops2] == [mission_id]
            mission = _latest_mission(cn)
            assert mission.state == "completed"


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
        with FakeAgent(cn, hostname="worker-01.lab") as agent:
            _make_dial_agent(db, cn, agent.port)
            dialer_module._get_dialer().ensure_agent_connection(cn)
            # _make_dial_agent pre-marks the row online (the pre-flight
            # requires online agents), so the HELLO's marks are proven by
            # the capability sheet + last_seen landing, not by the status.
            wait_until(
                lambda: (_agent_row(cn).capabilities or {}).get("protocol") == 1,
                timeout=15,
                message="agent hello never landed (no capability sheet)",
            )
            sheet = _agent_row(cn).capabilities
            assert sheet["protocol"] == 1
            assert sheet["agent_id"] == cn
            assert sheet["interfaces"][0]["name"] == "eth0"
            assert sheet["listeners"] == [{"proto": "tcp", "port": 443}]
            assert _agent_row(cn).last_seen_at is not None
            # The hello hostname landed into display_hostname (issue #39).
            assert _agent_row(cn).display_hostname == "worker-01.lab"

    def test_old_agent_hello_keeps_display_hostname(self, dialer_env, db):
        cn = _unique_cn()
        with FakeAgent(cn) as agent:
            _make_dial_agent(db, cn, agent.port)
            agent_registry.upsert_agent(db, cn, display_hostname="stored-name")
            db.commit()
            dialer_module._get_dialer().ensure_agent_connection(cn)
            wait_until(
                lambda: (_agent_row(cn).capabilities or {}).get("protocol") == 1,
                timeout=15,
                message="agent hello never landed (no capability sheet)",
            )
            # Old agent omits hostname: the stored value is not clobbered.
            assert _agent_row(cn).display_hostname == "stored-name"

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
            # NV closed: the dial loop's offline bookkeeping ran and the
            # task is never offered — offer dispatch happens only after a
            # completed hello, which never happens for protocol 2 (the
            # offline mark replaces the old fixed wait).
            wait_until(
                lambda: _agent_row(cn).status == "offline",
                timeout=15,
                message="agent not marked offline after the protocol rejection",
            )
            assert not [m for m in agent.received if m.get("type") == "mission"]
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
                # The identity mismatch is detected during the dial (the
                # peer-cert CN check runs BEFORE hello processing and
                # offer dispatch): once the warning is logged the task can
                # never be offered — a single state read replaces the old
                # wall-clock polling window.
                wait_until(
                    lambda: any(
                        "CN mismatch" in r.getMessage() and cert_cn in r.getMessage()
                        for r in caplog.records
                    ),
                    timeout=10,
                    message="CN mismatch warning not logged",
                )
                assert _latest_task(row_cn).state == "pending"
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


# ── Refusal path (mission_refuse) ──────────────────────────────────────


class TestRefusal:
    def test_refusal_fails_task_and_persists_audit(self, dialer_env, db, user, client):
        _, token = user
        cn = _unique_cn()
        code, detail = "filter_not_allowed", "ports [22] not in approved list"
        with FakeAgent(cn, refuse=(code, detail)) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]

            wait_task_state(cn, "failed")
            assert _latest_mission(cn).state == "failed"
            assert _latest_mission(cn).ended_at is not None

            def refused_rows():
                return _db_read(
                    lambda session: session.query(CaptureAudit)
                    .filter_by(mission_id=mission_id, action="mission_refused")
                    .all()
                )

            wait_until(lambda: len(refused_rows()) == 1, message="refusal audit row missing")
            assert refused_rows()[0].detail["code"] == code
            assert refused_rows()[0].detail["detail"] == detail
            # The offer WAS verified (the refusal is the agent's decision,
            # not a signature failure).
            assert agent.signature_results == [True]

            # Idempotent on the terminal state: a late duplicate refuse
            # (reconnect race) changes nothing and writes no audit row.
            dialer_module._handle_mission_refuse(cn, mission_id, "busy", "again")
            assert _latest_task(cn).state == "failed"
            assert len(refused_rows()) == 1


# ── Reconnect semantics (PROTOCOL.md sections 2/5) ─────────────────────


class TestReconnect:
    def test_live_missions_dispatch_immediately_unsent_ones_reoffered(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """A mission created while the agent is CONNECTED is dispatched
        immediately on the live connection (the frozen user story: mission
        -> live graph assembling, no wait for a connection drop). The
        fresh-connection dispatch remains the fallback for offers that
        could NOT be sent live: a mission created while the agent is
        unreachable stays pending and is offered by the next fresh
        connection — which never re-offers RUNNING missions."""
        monkeypatch.setattr(settings, "capture_max_concurrent_per_agent", 4)
        _, token = user
        cn = _unique_cn()

        def create_mission():
            # The create-time pre-flight (issue #16) requires the agent
            # row to read "online": poll for it with a deadline instead of
            # racing the FakeAgent hello's asynchronous mark-online. (The
            # between-cycles create below additionally re-marks the row
            # online right before creating — see its comment for why a
            # poll alone is not enough there.)
            wait_until(
                lambda: _agent_row(cn).status == "online",
                timeout=10,
                message="agent row never read online before the create",
            )
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            return resp.json()["id"]

        def task_state(mission_id):
            row = _db_read(
                lambda session: session.query(CaptureMissionTask)
                .filter_by(agent_cn=cn, mission_id=mission_id)
                .first()
            )
            assert row is not None
            return row.state

        def offered(agent):
            return [
                m["payload"]["mission_id"]
                for m in agent.received
                if m.get("type") == "mission"
            ]

        # Cycle 0: agent1 holds the first connection. A becomes running;
        # D is created while the connection is LIVE and its envelope goes
        # out on that live connection immediately (no reconnect needed).
        with FakeAgent(cn) as agent1:
            _make_dial_agent(db, cn, agent1.port)
            mission_a = create_mission()
            wait_task_state(cn, "running")
            mission_d = create_mission()
            wait_until(
                lambda: task_state(mission_d) == "running",
                message="mission created on a live connection was not dispatched",
            )
            assert offered(agent1) == [mission_a, mission_d]
            assert agent1.signature_results == [True, True]
            assert task_state(mission_a) == "running"

        # Between cycles: agent1 is GONE — a mission created while nothing
        # can be sent stays PENDING (it could not be delivered live). The
        # create-time pre-flight (issue #16) requires the agent row to
        # read "online", but the reconnect loop is still dialing agent1's
        # dead port (A/D are running) and EVERY failed dial marks the
        # agent offline — a blind mark_online here would race the next
        # offline mark (the flake). Deterministic instead: wait for one of
        # the loop's offline marks to COMMIT (proof the loop is between
        # attempts — the next failed dial, and its offline mark, is a full
        # backoff interval away), then mark online and create at once.
        # The connection is still gone, which is the state under test.
        wait_until(
            lambda: _agent_row(cn).status == "offline",
            timeout=15,
            message="the reconnect loop never marked the dead endpoint offline",
        )
        with SessionLocal() as session:
            agent_registry.mark_online(session, cn)
            session.commit()
        mission_e = create_mission()
        assert task_state(mission_e) == "pending"

        # Cycle 1 (agent2): the pending E IS offered by the fresh
        # connection; the running A and D are NOT re-offered.
        with FakeAgent(cn, silent_stop=True) as agent2:
            with SessionLocal() as session:
                agent_registry.upsert_agent(
                    session, cn, listen_addr="127.0.0.1", listen_port=agent2.port
                )
                session.commit()
            wait_until(
                lambda: task_state(mission_e) == "running",
                timeout=25,
                message="pending mission E was not offered by the fresh connection",
            )
            assert offered(agent2) == [mission_e]
            assert task_state(mission_a) == "running"
            assert task_state(mission_d) == "running"

            # B is created on the LIVE agent2 connection -> dispatched
            # immediately, without a reconnect.
            mission_b = create_mission()
            wait_until(
                lambda: task_state(mission_b) == "running",
                message="mission created on a live connection was not dispatched",
            )
            assert offered(agent2) == [mission_e, mission_b]

            # Stopping A stays "stopping" (the silent agent never
            # confirms); its stop reached the live connection directly.
            resp = client.post(
                f"/api/capture/missions/{mission_a}/stop", cookies=_auth_cookie(token)
            )
            assert resp.status_code == 200
            wait_until(
                lambda: task_state(mission_a) == "stopping",
                message="mission A never reached stopping",
            )
            stops2 = [m for m in agent2.received if m.get("type") == "mission_stop"]
            assert [m["mission_id"] for m in stops2] == [mission_a]

        # Cycle 2 (agent3): nothing is pending anymore — NO offer at all;
        # the stopping A gets its mission_stop re-sent (and confirmed this
        # time); the running B/D/E are left alone.
        with FakeAgent(cn) as agent3:
            with SessionLocal() as session:
                agent_registry.upsert_agent(
                    session, cn, listen_addr="127.0.0.1", listen_port=agent3.port
                )
                session.commit()
            wait_until(
                lambda: task_state(mission_a) == "stopped",
                timeout=25,
                message="stopping mission A never got its stop re-sent/confirmed",
            )
            assert task_state(mission_b) == "running"
            assert task_state(mission_d) == "running"
            assert task_state(mission_e) == "running"
            assert offered(agent3) == []  # running missions were never re-offered
            stops3 = [m for m in agent3.received if m.get("type") == "mission_stop"]
            assert [m["mission_id"] for m in stops3] == [mission_a]
            assert agent3.signature_results == []  # exactly zero offers

    def test_dispatch_send_failure_reverts_tasks_to_pending(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """A send error mid-dispatch (connection drops right after hello)
        must revert the just-flipped tasks to "pending" so the reconnect
        loop re-offers them — never a permanent "starting" state from an
        NV-side send error."""
        _, token = user
        cn = _unique_cn()
        real_send_json = dialer_module.AgentConnection._send_json

        async def failing_send_json(self, writer, frame_type, message):
            if frame_type == frame_codec.MISSION:
                raise ConnectionResetError("simulated mid-dispatch drop")
            return await real_send_json(self, writer, frame_type, message)

        monkeypatch.setattr(
            dialer_module.AgentConnection, "_send_json", failing_send_json
        )
        with FakeAgent(cn) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]

            def offered_audits():
                return _db_read(
                    lambda session: session.query(CaptureAudit)
                    .filter_by(mission_id=mission_id, action="mission_offered")
                    .all()
                )

            # The dispatch actually started (offer persisted) and the
            # connection churned through several failed cycles.
            wait_until(
                lambda: len(offered_audits()) >= 2,
                timeout=20,
                message="dispatch never retried",
            )
            wait_until(
                lambda: len(agent.connection_starts) >= 2,
                timeout=20,
                message="no reconnect cycles after the send failure",
            )
            # The task was reverted to pending after every failed send —
            # with the bug it would be stuck in "starting" forever.
            wait_until(
                lambda: _latest_task(cn).state == "pending",
                timeout=5,
                message="task stuck in starting after the send failure",
            )
            assert _latest_mission(cn).state == "pending"
            assert agent.received == []  # no offer ever reached the agent


# ── _pending_offers selection (offer race, issue #9) ───────────────────


class TestPendingOffers:
    """Direct unit tests of the dispatch SELECTION in _pending_offers
    (which pending tasks a fresh connection is offered after hello).

    The offer race (issue #9): the FIRST agent to accept flips the
    mission aggregate to "running" (mission_accept -> settle_mission ->
    compute_mission_state), so the other hosts' still-pending tasks must
    stay dispatchable — with the old mission-state == "pending" filter
    they were stranded forever (the orphan sweep excludes "pending"
    tasks, and only a user stop un-sticks them, via "stopping" -> agent frame or the sweep).
    """

    def _make_mission(self, db, owner, states_by_cn, mission_state="pending"):
        """One mission with one task per agent CN in the given states
        (rows inserted directly — the selection logic under test does not
        involve the create-route validation), plus the registry rows the
        task's FK needs."""
        mission = CaptureMission(
            owner_user_id=owner.id,
            reason="investigate offer race",
            state=mission_state,
            requested_duration_sec=300,
        )
        db.add(mission)
        db.flush()
        for cn, state in states_by_cn.items():
            agent_registry.upsert_agent(
                db, cn, listen_addr="10.0.0.5", listen_port=9443
            )
            db.add(
                CaptureMissionTask(
                    mission_id=mission.id,
                    agent_cn=cn,
                    filter_json={"proto": "tcp", "ports": [443], "capture_all": False},
                    state=state,
                )
            )
        db.commit()
        return mission

    def _mission_state(self, mission_id: str) -> str:
        return _db_read(
            lambda session: session.query(CaptureMission)
            .filter_by(id=mission_id)
            .first()
        ).state

    def test_staggered_accepts_still_offer_other_hosts(self, dialer_env, db, user):
        """Multi-agent staggered accept: host 1 dispatches + accepts (the
        mission aggregate flips to "running"), and the fresh connections
        of hosts 2/3 that finish their hellos LATER still get offered
        their pending tasks (the bug stranded them forever)."""
        owner, _ = user
        cn1, cn2, cn3 = _unique_cn(), _unique_cn(), _unique_cn()
        mission = self._make_mission(
            db, owner, {cn1: "pending", cn2: "pending", cn3: "pending"}
        )

        # Host 1's fresh connection: the dispatch flips its task to
        # "starting" (with the audit row) and the offer is returned.
        # Direct dispatches also (re-)open the in-memory arm phase
        # (issue #16); these unit tests pin the dispatch/revert mechanics
        # in isolation (no live connection a release could reach), so the
        # arm entry is dropped right after each direct dispatch.
        dispatch = dialer_module._pending_offers(cn1)
        assert [mission_id for mission_id, _envelope in dispatch] == [mission.id]
        ARM_REGISTRY.drop(mission.id)
        assert dispatch[0][1]["payload"]["mission_id"] == mission.id

        # Host 1 ACCEPTS: settle_mission recomputes the aggregate —
        # "running" as soon as ANY task is starting/running/stopping.
        dialer_module._handle_mission_accept(cn1, mission.id)
        assert self._mission_state(mission.id) == "running"

        # Hosts 2 and 3 connect afterwards: their pending tasks must
        # STILL be offered even though the mission aggregate is running.
        assert [m for m, _envelope in dialer_module._pending_offers(cn2)] == [
            mission.id
        ]
        assert [m for m, _envelope in dialer_module._pending_offers(cn3)] == [
            mission.id
        ]

    @pytest.mark.parametrize(
        "terminal_state", ["completed", "stopped", "orphaned", "failed"]
    )
    def test_terminal_mission_pending_tasks_not_reoffered(
        self, dialer_env, db, user, terminal_state
    ):
        """Terminal missions are never dispatchable: whatever pending
        task rows a completed/stopped/orphaned/failed mission still
        carries, _pending_offers returns nothing for them."""
        owner, _ = user
        cn = _unique_cn()
        self._make_mission(
            db, owner, {cn: "pending"}, mission_state=terminal_state
        )
        assert dialer_module._pending_offers(cn) == []

    def test_dispatched_task_not_reoffered_while_mission_running(
        self, dialer_env, db, user
    ):
        """The task-state clause alone prevents duplicates: once a task
        left "pending" (the dispatch flip, then the accept), no later
        _pending_offers pass returns it — even though the mission
        aggregate is "running" and therefore dispatchable in principle
        for hosts not yet offered."""
        owner, _ = user
        cn = _unique_cn()
        mission = self._make_mission(db, owner, {cn: "pending"})

        first = dialer_module._pending_offers(cn)
        assert [m for m, _envelope in first] == [mission.id]
        ARM_REGISTRY.drop(mission.id)  # arm phase out of scope here (issue #16)

        # A fresh reconnect BEFORE the accept: the task is "starting"
        # (claimed by the first dispatch) — nothing to offer again.
        assert dialer_module._pending_offers(cn) == []

        # The accept confirms "starting" and flips the aggregate to
        # "running" — still nothing to re-offer on the next pass.
        dialer_module._handle_mission_accept(cn, mission.id)
        assert self._mission_state(mission.id) == "running"
        assert dialer_module._pending_offers(cn) == []

    def test_send_pending_offers_drain_is_bounded(
        self, dialer_env, db, user, monkeypatch
    ):
        """Issue #30: a stalled peer (writer.drain() never resolves) must
        not hang the direct offer dispatch — the probe sweep's re-kick
        awaits _deliver_offers -> send_pending_offers directly. The send is
        bounded with the same NOTIFY_TIMEOUT_SEC the notify path uses, and
        the unanswered offer reverts to pending so a reconnect re-offers
        it (the existing send-failure semantics)."""
        owner, _ = user
        cn = _unique_cn()
        mission = self._make_mission(db, owner, {cn: "pending"})
        monkeypatch.setattr(dialer_module, "NOTIFY_TIMEOUT_SEC", 0.2)

        class StalledWriter:
            """StreamWriter stand-in for a peer that stopped reading:
            write() buffers, drain() never completes."""

            def __init__(self):
                self.written = 0

            def write(self, data):
                self.written += len(data)

            async def drain(self):
                await asyncio.Event().wait()  # never resolves

        conn = dialer_module.AgentConnection(cn)
        writer = StalledWriter()
        conn._writer = writer
        conn._session_live = True

        async def dispatch():
            started = time.monotonic()
            with pytest.raises(TimeoutError):
                await conn.send_pending_offers()
            return time.monotonic() - started

        elapsed = asyncio.run(dispatch())

        assert elapsed < 2.0, f"stalled drain hung the dispatch for {elapsed:.2f}s"
        assert writer.written > 0  # the offer frame hit the stalled writer
        task = _db_read(
            lambda session: session.query(CaptureMissionTask)
            .filter_by(agent_cn=cn, mission_id=mission.id)
            .first()
        )
        assert task.state == "pending"  # reverted; reconnect re-offers it
        assert self._mission_state(mission.id) == "pending"


# ── Offer-never-dispatched diagnostic detail (issue #81) ───────────────


class TestOfferNeverDispatchedDetail:
    """Issue #81: "mission unknown to this agent (agent restarted?)" is the
    agent's answer to a mission_stop / mission_release for a mission it does
    not know. When the offer was NEVER dispatched (no mission_offered audit
    row) the task gets a distinct detail naming the real cause; when the
    offer did reach the agent the agent's own detail is kept."""

    AGENT_DETAIL = "mission unknown to this agent (agent restarted?)"

    def _make_mission(self, db, owner, cn, state):
        mission = CaptureMission(
            owner_user_id=owner.id,
            reason="diagnostic detail split",
            state="pending",
            requested_duration_sec=300,
        )
        db.add(mission)
        db.flush()
        agent_registry.upsert_agent(db, cn, listen_addr="10.0.0.5", listen_port=9443)
        db.add(
            CaptureMissionTask(
                mission_id=mission.id,
                agent_cn=cn,
                filter_json={"proto": "tcp", "ports": [443], "capture_all": False},
                state=state,
            )
        )
        db.commit()
        return mission

    def _status_audits(self, mission_id: str):
        return _db_read(
            lambda session: session.query(CaptureAudit)
            .filter_by(mission_id=mission_id, action="mission_status")
            .all()
        )

    def test_never_dispatched_offer_gets_distinct_detail(
        self, dialer_env, db, user, caplog
    ):
        """The user stopped the task before its offer ever went out (task
        flipped pending -> stopping with no mission_offered audit row, e.g.
        the agent was unreachable at dispatch time); the stop reaches the
        agent, which answers the unknown-mission failed status. NV must
        record the distinct never-dispatched detail instead of blaming an
        agent restart, and log the context."""
        owner, _ = user
        cn = _unique_cn()
        mission = self._make_mission(
            db, owner, cn, mission_service.STOPPING_TASK_STATE
        )
        with caplog.at_level("WARNING", logger="netvisor.dialer"):
            dialer_module._handle_mission_status(
                cn,
                mission.id,
                {
                    "type": "mission_status",
                    "mission_id": mission.id,
                    "state": "failed",
                    "detail": self.AGENT_DETAIL,
                },
            )
        task = _latest_task(cn)
        assert task.state == "failed"
        assert task.agent_stats["detail"] == (
            "offer never dispatched (mission state changed before offer)"
        )
        assert task.agent_stats["detail"] == dialer_module.OFFER_NEVER_DISPATCHED_DETAIL
        audits = self._status_audits(mission.id)
        assert audits[-1].detail["detail"] == dialer_module.OFFER_NEVER_DISPATCHED_DETAIL
        assert any(
            "never dispatched" in r.getMessage()
            and "no mission_offered audit row" in r.getMessage()
            for r in caplog.records
        ), "the never-dispatched warning was not logged"

    def test_dispatched_offer_keeps_agent_unknown_detail(self, dialer_env, db, user):
        """The same agent report for a task whose offer WAS dispatched (the
        mission_offered audit row exists — the genuine agent-restart case)
        keeps the agent's own detail unchanged."""
        owner, _ = user
        cn = _unique_cn()
        mission = self._make_mission(db, owner, cn, "pending")
        assert [m for m, _env in dialer_module._pending_offers(cn)] == [mission.id]
        ARM_REGISTRY.drop(mission.id)
        # The user stop flips the dispatched task to stopping; the restarted
        # agent no longer knows the mission and reports it failed.
        with SessionLocal() as session:
            row = (
                session.query(CaptureMissionTask)
                .filter_by(agent_cn=cn, mission_id=mission.id)
                .one()
            )
            row.state = mission_service.STOPPING_TASK_STATE
            session.commit()
        dialer_module._handle_mission_status(
            cn,
            mission.id,
            {
                "type": "mission_status",
                "mission_id": mission.id,
                "state": "failed",
                "detail": self.AGENT_DETAIL,
            },
        )
        task = _latest_task(cn)
        assert task.state == "failed"
        assert task.agent_stats["detail"] == self.AGENT_DETAIL
        audits = self._status_audits(mission.id)
        assert audits[-1].detail["detail"] == self.AGENT_DETAIL


# ── Mission state serialization (issue #19) ────────────────────────────


class TestMissionStateSerialization:
    """The dialer's mission frame handlers settle the mission AGGREGATE
    (settle_mission) from a read of ALL sibling tasks before committing
    their own write — each on its own asyncio.to_thread worker with its
    own DB session. Concurrent handlers could therefore settle on
    non-repeatable reads (issue #19): two stop confirmations arriving
    together each saw the sibling task as still non-terminal, so NEITHER
    ran _finalize_if_terminal and the mission stayed "running" with every
    task terminal. The four frame handlers and the unsent-offer revert
    are serialized by _MISSION_STATE_LOCK; these tests pin the observable
    invariants."""

    def _make_mission(self, db, owner, states_by_cn):
        """One mission with one task per agent CN in the given states
        (rows inserted directly — the handlers under test do not involve
        the create-route validation), plus the registry rows the task's
        FK needs."""
        mission = CaptureMission(
            owner_user_id=owner.id,
            reason="investigate settlement race",
            state="pending",
            requested_duration_sec=300,
        )
        db.add(mission)
        db.flush()
        for cn, state in states_by_cn.items():
            agent_registry.upsert_agent(
                db, cn, listen_addr="10.0.0.5", listen_port=9443
            )
            db.add(
                CaptureMissionTask(
                    mission_id=mission.id,
                    agent_cn=cn,
                    filter_json={
                        "proto": "tcp",
                        "ports": [443],
                        "capture_all": False,
                    },
                    state=state,
                )
            )
        db.commit()
        return mission

    def _task_state(self, cn: str, mission_id: str) -> str:
        row = _db_read(
            lambda session: session.query(CaptureMissionTask)
            .filter_by(agent_cn=cn, mission_id=mission_id)
            .first()
        )
        assert row is not None, f"no task row for {cn}/{mission_id}"
        return row.state

    def _mission_state(self, mission_id: str) -> str:
        row = _db_read(
            lambda session: session.query(CaptureMission)
            .filter_by(id=mission_id)
            .first()
        )
        assert row is not None, f"no mission row for {mission_id}"
        return row.state

    def _mission_row(self, mission_id: str) -> CaptureMission:
        row = _db_read(
            lambda session: session.query(CaptureMission)
            .filter_by(id=mission_id)
            .first()
        )
        assert row is not None, f"no mission row for {mission_id}"
        return row

    def test_concurrent_stop_confirmations_finalize_once(
        self, dialer_env, db, user, monkeypatch
    ):
        """Two agents' stop confirmations arriving TOGETHER (two
        connections -> two to_thread workers -> two DB sessions) must
        settle the aggregate so the mission finalizes EXACTLY once and
        both tasks end "stopped" (issue #19): the second handler runs
        after the first one's commit and takes the aggregate terminal.
        Without the lock both handlers read the sibling task as still
        non-terminal, both settle the mission as "running" and neither
        finalizes (field evidence: mission b34c6b35...)."""
        owner, _ = user
        cn1, cn2 = _unique_cn(), _unique_cn()
        mission = self._make_mission(db, owner, {cn1: "stopping", cn2: "stopping"})
        # Capture the id eagerly on the MAIN thread (issue #83): db.commit()
        # inside _make_mission expired the ORM attributes, and SQLAlchemy
        # Sessions are not thread-safe. Two workers evaluating the expired
        # mission.id concurrently refreshed the main thread's session on
        # the shared sqlite connection and intermittently failed with
        # sqlite3.InterfaceError / ObjectDeletedError under full-suite
        # load. The workers receive the plain id string only; each handler
        # opens its OWN session.
        mission_id = mission.id

        # Force the pre-lock race shape: BOTH handlers meet inside
        # settle_mission, so both compute the aggregate from the DB
        # before either task flip is committed — the exact
        # non-repeatable-read interleaving the lock must forbid. The
        # 0.5 s bound keeps this a no-op under the lock (the sibling
        # handler cannot enter settle until the first one released it,
        # so the wait times out and each handler proceeds alone).
        real_settle = mission_service.settle_mission
        rendezvous = threading.Barrier(2)

        def racing_settle(target):
            try:
                rendezvous.wait(timeout=0.5)
            except threading.BrokenBarrierError:
                pass
            return real_settle(target)

        monkeypatch.setattr(mission_service, "settle_mission", racing_settle)

        finalize_calls: list[str] = []
        real_finalize = capture_lifecycle.finalize_terminal_mission

        def counting_finalize(mission_id, *, retry=False):
            finalize_calls.append(mission_id)
            return real_finalize(mission_id, retry=retry)

        monkeypatch.setattr(
            capture_lifecycle, "finalize_terminal_mission", counting_finalize
        )

        barrier = threading.Barrier(2)
        failures: list[BaseException] = []

        def confirm(cn: str) -> None:
            try:
                barrier.wait(timeout=10)
                dialer_module._handle_mission_status(
                    cn, mission_id, {"type": "mission_status", "state": "stopped"}
                )
            except BaseException as exc:  # surfaced below
                failures.append(exc)

        threads = [
            threading.Thread(target=confirm, args=(cn,), name=f"confirm-{cn}")
            for cn in (cn1, cn2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            assert not thread.is_alive(), "stop confirmation handler hung"
        assert not failures, failures

        # Both tasks stopped and flagged as user-stop confirmations; the
        # aggregate completed and the mission finalized EXACTLY once (the
        # zero-chunk finalize stamps finalized_at without a session).
        assert self._task_state(cn1, mission_id) == "stopped"
        assert self._task_state(cn2, mission_id) == "stopped"
        for cn in (cn1, cn2):
            task = _db_read(
                lambda session, cn=cn: session.query(CaptureMissionTask)
                .filter_by(agent_cn=cn, mission_id=mission_id)
                .first()
            )
            assert task.stopped_by_user is True
        assert self._mission_state(mission_id) == "completed"
        assert finalize_calls == [mission_id]
        assert self._mission_row(mission_id).finalized_at is not None

    def test_revert_after_accept_does_not_clobber_accepted_task(
        self, dialer_env, db, user
    ):
        """The revert race (issue #19 scope addition): a send failure
        reverts the dispatched task to "pending" — but when the envelope
        reached the agent anyway (partial delivery) and its accept was
        ALREADY processed, the revert must not clobber the accepted task
        back to "pending": the next reconnect would re-offer an accepted
        mission, and an agent refusal there would fail the task
        mid-capture. Under the mission state lock the revert re-checks
        the audit trail and leaves the accepted task alone."""
        owner, _ = user
        cn = _unique_cn()
        mission = self._make_mission(db, owner, {cn: "pending"})

        # Dispatch: the task flips to "starting" with its mission_offered
        # audit row, committed BEFORE the offer frame goes out. The arm
        # phase opened by the direct dispatch is dropped: this test pins
        # the #19 revert race in isolation (no live connection a release
        # could reach — the release machinery has its own suite,
        # test_capture_arm_release.py).
        assert [m for m, _env in dialer_module._pending_offers(cn)] == [mission.id]
        ARM_REGISTRY.drop(mission.id)

        # The envelope reached the agent despite the failed send and its
        # accept was processed first (idempotent starting->starting,
        # aggregate -> "running", mission_accepted audit row written).
        dialer_module._handle_mission_accept(cn, mission.id)
        assert self._task_state(cn, mission.id) == "starting"
        assert self._mission_state(mission.id) == "running"

        # The send-failure revert runs AFTER the accept: the accept audit
        # row is newer than this attempt's mission_offered row, so the
        # task stays "starting".
        dialer_module._revert_unsent_offers(cn, [mission.id])
        assert self._task_state(cn, mission.id) == "starting"
        assert self._mission_state(mission.id) == "running"
        # And the accepted mission is never re-offered.
        assert dialer_module._pending_offers(cn) == []

    def test_revert_unanswered_offer_resettles_aggregate(
        self, dialer_env, db, user, monkeypatch
    ):
        """The normal revert path stays intact AND settles: a task whose
        offer was never answered goes back to "pending", the affected
        mission is re-settled exactly once (the aggregate reflects the
        revert), and the task is dispatchable again — while a SIBLING
        agent's accept never suppresses another agent's revert (the
        audit re-check is scoped to the (mission, agent) pair)."""
        owner, _ = user
        cn1, cn2 = _unique_cn(), _unique_cn()
        mission = self._make_mission(db, owner, {cn1: "pending", cn2: "pending"})
        assert [m for m, _env in dialer_module._pending_offers(cn1)] == [mission.id]
        assert [m for m, _env in dialer_module._pending_offers(cn2)] == [mission.id]
        ARM_REGISTRY.drop(mission.id)  # arm phase out of scope here (issue #16)

        # cn1 accepted (aggregate "running"); cn2's offer never made it
        # onto the wire and was never answered.
        dialer_module._handle_mission_accept(cn1, mission.id)
        assert self._mission_state(mission.id) == "running"

        settles: list[str] = []
        real_settle = mission_service.settle_mission

        def counting_settle(target):
            settles.append(target.id)
            return real_settle(target)

        monkeypatch.setattr(mission_service, "settle_mission", counting_settle)

        dialer_module._revert_unsent_offers(cn2, [mission.id])

        assert self._task_state(cn2, mission.id) == "pending"
        assert settles == [mission.id]  # the revert re-ran settle_mission
        # The aggregate is recomputed from current states: cn1's active
        # task keeps the mission at "running".
        assert self._mission_state(mission.id) == "running"
        # cn2's task is dispatchable again (issue #9: a pending task on a
        # running mission is offered to the host not yet offered).
        assert [m for m, _env in dialer_module._pending_offers(cn2)] == [mission.id]

    def test_revert_demotes_stale_running_aggregate_and_publishes(
        self, dialer_env, db, user, monkeypatch
    ):
        """The re-settle must be able to DEMOTE the aggregate: a mission
        reads "running" while its last active task is "starting"; when
        that task's unanswered offer is reverted, the otherwise-terminal
        mission drops to "pending" (issue #19: an all-pending mission
        must never stay "running") and the change reaches the live
        feed."""
        owner, _ = user
        cn1, cn2 = _unique_cn(), _unique_cn()
        mission = self._make_mission(db, owner, {cn1: "pending", cn2: "pending"})
        assert [m for m, _env in dialer_module._pending_offers(cn1)] == [mission.id]
        assert [m for m, _env in dialer_module._pending_offers(cn2)] == [mission.id]
        ARM_REGISTRY.drop(mission.id)  # arm phase out of scope here (issue #16)

        # cn1 captured and completed; the aggregate stays "running" only
        # because cn2's task is still "starting".
        dialer_module._handle_mission_accept(cn1, mission.id)
        dialer_module._handle_mission_complete(
            cn1, mission.id, {"type": "mission_complete", "state": "completed"}
        )
        assert self._task_state(cn1, mission.id) == "completed"
        assert self._mission_state(mission.id) == "running"

        published: list[tuple[str, str]] = []
        monkeypatch.setattr(
            mission_live,
            "publish_status",
            lambda mission_id, state, detail=None: published.append(
                (mission_id, state)
            ),
        )
        # cn2's offer never made it onto the wire and was never answered.
        dialer_module._revert_unsent_offers(cn2, [mission.id])

        assert self._task_state(cn2, mission.id) == "pending"
        assert self._mission_state(mission.id) == "pending"
        assert published == [(mission.id, "pending")]


# ── Session protocol errors (error frame / unknown type / malformed) ───


class TestSessionErrors:
    def test_error_frame_closes_connection_and_grows_backoff(
        self, dialer_env, db, user, client, monkeypatch
    ):
        # Fast cycles: the poison fires after the first ping (1 s).
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, poison="error") as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            wait_task_state(cn, "running")

            def pings():
                return [m for m in agent.received if m.get("type") == "ping"]

            wait_until(
                lambda: len(pings()) >= 1,
                timeout=15,
                message="no ping (poison error frame never triggered)",
            )
            # NV must close on the error frame and keep reconnecting (the
            # mission is still active) — WITHOUT resetting the backoff:
            # the wait before the third connection must exceed the 2 s
            # base rate (it is 4 s: one failed cycle already happened).
            wait_until(
                lambda: len(agent.connection_starts) >= 3,
                timeout=30,
                message="NV did not reconnect after the error frame",
            )
            gap = agent.connection_starts[2] - agent.connection_ends[1]
            assert gap >= 3.5, (
                f"backoff was reset after an error-frame session "
                f"(reconnect gap {gap:.2f}s is at the 2s base rate)"
            )
            # The running mission was never re-offered.
            assert agent.signature_results == [True]
            assert _latest_task(cn).state == "running"

    def test_unknown_frame_type_is_fatal(self, dialer_env, db, user, client, monkeypatch):
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, poison="unknown") as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            wait_task_state(cn, "running")

            def errors():
                return [m for m in agent.received if m.get("type") == "error"]

            wait_until(
                lambda: len(errors()) >= 1,
                timeout=15,
                message="NV did not answer the unknown frame type with an error frame",
            )
            assert errors()[0]["code"] == "bad_request"
            assert "unknown frame type" in errors()[0]["detail"]
            # ...and closed the connection (reconnect follows).
            wait_until(
                lambda: len(agent.connection_starts) >= 2,
                timeout=30,
                message="NV did not close+reconnect on the unknown frame type",
            )
            assert agent.signature_results == [True]

    def test_malformed_json_closes_connection(self, dialer_env, db, user, client, monkeypatch):
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, poison="malformed") as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            wait_task_state(cn, "running")
            wait_until(
                lambda: len(agent.connection_starts) >= 2,
                timeout=30,
                message="NV did not close+reconnect on malformed JSON",
            )
            # The task state survived the close (running tasks are never
            # re-offered; the reconnect dispatch sends nothing).
            assert agent.signature_results == [True]
            assert _latest_task(cn).state == "running"


# ── Hello hardening (agent_id cross-check, timeout, first frame) ───────


class TestHelloHardening:
    def test_hello_agent_id_mismatch_rejected(self, dialer_env, db, user, client):
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, hello_agent_id=f"impostor-{cn}") as agent:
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
                message="no error frame for the spoofed hello agent_id",
            )
            assert errors()[0]["code"] == "bad_request"
            assert errors()[0]["detail"] == "agent_id mismatch"
            # The spoofed hello was never trusted: no capability sheet,
            # the agent is not online, the task is never offered.
            assert _agent_row(cn).capabilities is None
            wait_until(
                lambda: _agent_row(cn).status == "offline",
                timeout=15,
                message="agent not marked offline after the spoofed hello",
            )
            # The spoofed hello was never trusted and the task is never
            # offered: dispatch happens only after a completed hello, and
            # any bug-offer would have arrived during the wait above.
            assert not [m for m in agent.received if m.get("type") == "mission"]
            assert _latest_task(cn).state == "pending"

    def test_hello_timeout_closes(self, dialer_env, db, user, client, monkeypatch):
        monkeypatch.setattr(dialer_module, "HELLO_TIMEOUT_SEC", 1.0)
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, send_hello=False) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            wait_until(
                lambda: len(agent.connection_starts) >= 2,
                timeout=20,
                message="NV did not close+reconnect after the hello timeout",
            )
            # Nothing was ever sent (dispatch happens only after hello).
            assert agent.received == []
            assert _latest_task(cn).state == "pending"

    def test_first_frame_not_hello_rejected(self, dialer_env, db, user, client):
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, first_frame="pong") as agent:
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
                message="no error frame for a non-hello first frame",
            )
            assert errors()[0]["code"] == "bad_request"
            assert errors()[0]["detail"] == "expected hello"
            assert _agent_row(cn).capabilities is None
            assert _latest_task(cn).state == "pending"


# ── Busy-type dial refusal (issue #22) ─────────────────────────────────


class TestBusyDialRefusal:
    def test_busy_refusal_keeps_agent_online_and_retries(
        self, dialer_env, db, user, client
    ):
        """The agent answers a mission dial with its busy error frame
        (code=busy — its single NV connection slot is taken, PROTOCOL.md
        section 2). The refusal PROVES the agent alive: the registry
        status must NOT flip offline (issue #22), and the reconnect
        backoff keeps retrying so the offer still goes out once the
        conflicting connection closes."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, first_frame="error_busy") as agent:
            _make_dial_agent(db, cn, agent.port)
            # The agent was online before the refused dial (e.g. a recent
            # session/probe): the busy refusal must not undo that.
            agent_registry.mark_online(db, cn)
            db.commit()
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201

            # The backoff retry re-dials (2 s start, doubling — the offer
            # goes out when the slot frees; the probe-hold collision is
            # issue #23's scope, not this branch's).
            wait_until(
                lambda: len(agent.connection_starts) >= 2,
                timeout=20,
                message="NV did not retry after the busy refusal",
            )
            # The busy refusal proved the agent alive: its status must NOT
            # have been flipped by the failed dial (issue #22). Both this
            # and the pending state below are invariants of the refusal
            # path — no fixed wait needed to prove them.
            assert _agent_row(cn).status == "online"
            # The offer was never deliverable: the task stays pending and
            # no mission frame ever reached the agent.
            assert _latest_task(cn).state == "pending"
            assert agent.received == []

    def test_genuine_handshake_failure_still_marks_offline(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """Pins the pre-existing behavior the busy path must NOT swallow:
        a genuine handshake failure (no hello within the timeout) still
        flips the agent offline until the next hello."""
        monkeypatch.setattr(dialer_module, "HELLO_TIMEOUT_SEC", 1.0)
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, send_hello=False) as agent:
            _make_dial_agent(db, cn, agent.port)
            agent_registry.mark_online(db, cn)
            db.commit()
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            wait_until(
                lambda: len(agent.connection_starts) >= 2,
                timeout=20,
                message="NV did not retry after the hello timeout",
            )
            wait_until(
                lambda: _agent_row(cn).status == "offline",
                timeout=10,
                message="agent not marked offline after the hello timeout",
            )

    def test_busy_refusal_logged_with_cn(self, dialer_env, db, user, client, caplog):
        """The busy refusal is logged with the agent CN (visibility
        without flipping the status or raising alarm noise)."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, first_frame="error_busy") as agent:
            _make_dial_agent(db, cn, agent.port)
            agent_registry.mark_online(db, cn)
            db.commit()
            with caplog.at_level("WARNING", logger="netvisor.dialer"):
                resp = client.post(
                    "/api/capture/missions",
                    json=_mission_body(cn),
                    cookies=_auth_cookie(token),
                )
                assert resp.status_code == 201
                wait_until(
                    lambda: any(
                        "refused the dial" in r.getMessage()
                        and cn in r.getMessage()
                        and "busy" in r.getMessage()
                        for r in caplog.records
                    ),
                    timeout=15,
                    message="busy dial refusal not logged",
                )
                # The log accompanies the status-keeping behavior.
                assert _agent_row(cn).status == "online"


# ── Ping cadence + chunk frames (PROTOCOL.md sections 2/4) ─────────────


class TestPingCadence:
    def test_pings_continue_while_chunks_stream(self, monkeypatch):
        """Regression for the fixed-interval ping cadence (PROTOCOL.md
        section 2), driven DIRECTLY through _session_loop with an
        event-based wait (the deterministic redesign of the former
        TLS-loopback test — no wall-clock gap arithmetic): a continuous
        stream of agent chunk frames must NOT suppress pings — the agent
        refreshes its watchdog only on frames RECEIVED FROM NV, so
        silence-triggered pinging would orphan a healthy streaming
        mission.

        The full-stack variant of this property (real TLS, real chunks
        stored + acked while a ping arrives on the same connection) is
        covered by TestChunkIngest and
        test_chunk_frame_stored_acked_connection_stays_up; this test
        pins the cadence itself against continuous traffic."""
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        # No pong comes back in this window; the pong-timeout path has
        # its own test — keep the session alive for the cadence check.
        monkeypatch.setattr(dialer_module, "PONG_TIMEOUT_SEC", 60.0)
        # The fed payloads are not valid chunks; stub the malformed-chunk
        # audit so this unit test stays hermetic (no DB writes).
        malformed: list[tuple] = []
        monkeypatch.setattr(
            chunk_ingest,
            "record_malformed_chunk",
            lambda cn, size, reason: malformed.append((cn, size, reason)),
        )
        conn = dialer_module.AgentConnection("agent-x")

        async def scenario():
            reader = asyncio.StreamReader()
            third_ping = asyncio.Event()

            class PingCountingWriter(_StubWriter):
                def write(self, data: bytes) -> None:
                    super().write(data)
                    if len(data) >= 5 and data[4] == frame_codec.PING:
                        if _frame_types(self).count(frame_codec.PING) >= 3:
                            third_ping.set()

            writer = PingCountingWriter()

            async def stream_chunks():
                # Continuous traffic for the whole window: a chunk every
                # 50 ms, well inside the 1 s heartbeat. Silence-triggered
                # pinging would produce ZERO pings under this load.
                for _ in range(200):
                    reader.feed_data(
                        frame_codec.encode_frame(frame_codec.CHUNK, b"x" * 16)
                    )
                    await asyncio.sleep(0.05)

            loop = asyncio.get_running_loop()
            session = loop.create_task(conn._session_loop(reader, writer))
            feeder = loop.create_task(stream_chunks())
            try:
                await asyncio.wait_for(third_ping.wait(), timeout=10.0)
            finally:
                feeder.cancel()
                session.cancel()
                await asyncio.gather(feeder, session, return_exceptions=True)
            return conn, writer, malformed

        conn, writer, malformed = asyncio.run(scenario())
        # >=3 pings fired while the chunk stream was continuous: the
        # cadence is traffic-independent. The event above (third ping
        # observed) IS the proof — no wall-clock gap arithmetic.
        pings = _frame_types(writer).count(frame_codec.PING)
        assert pings >= 3
        assert conn._chunks_seen >= 20, "chunk stream was not continuous"
        assert conn._chunks_seen == len(malformed)  # every chunk hit ingest

    def test_chunk_frame_stored_acked_connection_stays_up(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """A valid chunk is stored durably and acked; the connection
        stays up (no reconnect, mission keeps running)."""
        # A 1 s heartbeat keeps the same-connection ping proof quick.
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, chunk_after_accept=True) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")
            wait_until(
                lambda: agent.chunks_sent >= 1,
                timeout=15,
                message="chunk never sent",
            )

            def acks():
                return [m for m in agent.received if m.get("type") == "chunk_ack"]

            wait_until(
                lambda: len(acks()) >= 1,
                timeout=15,
                message="chunk never acked",
            )
            assert acks()[0]["mission_id"] == mission_id
            assert acks()[0]["seq"] == 0
            # The connection stays up well past a heartbeat interval: a
            # ping arrives on the SAME connection (no reconnect happened).
            wait_until(
                lambda: any(m.get("type") == "ping" for m in agent.received),
                timeout=15,
                message="no ping after the chunk",
            )
            assert len(agent.connection_starts) == 1
            assert _latest_task(cn).state == "running"
            assert agent.signature_results == [True]


# ── Chunk ingest (slice 3 milestone A, PROTOCOL.md sections 4/7) ───────


class TestChunkIngest:
    """End-to-end chunk ingest through the live TLS loopback: real
    gzipped classic-pcap chunk payloads, persist-then-ack semantics."""

    def test_chunk_stored_acked_file_row_and_stats(
        self, dialer_env, db, user, client
    ):
        """Happy path: chunk -> file persisted byte-identical -> DB row ->
        chunk_ack(mission_id, seq) -> in-memory stats move."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, chunk_after_accept=True) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")

            wait_until(
                lambda: len(_chunk_acks(agent)) >= 1,
                timeout=15,
                message="chunk never acked",
            )
            ack = _chunk_acks(agent)[0]
            assert ack["mission_id"] == mission_id
            assert ack["seq"] == 0

            # File: exact bytes the agent sent, at the documented path.
            sent = agent.sent_chunks[0]
            path = Path(
                chunk_ingest.chunk_file_path(mission_id, cn, 0)
            )
            assert path.exists(), f"chunk file missing at {path}"
            assert path.read_bytes() == sent["gzip_data"]

            # Row: seq anchor + integrity metadata.
            rows = _chunk_rows(mission_id)
            assert len(rows) == 1
            row = rows[0]
            assert row.agent_cn == cn
            assert row.seq == 0
            assert row.size_bytes == len(sent["gzip_data"])
            assert row.sha256 == hashlib.sha256(sent["gzip_data"]).hexdigest()
            assert row.received_at is not None

            # Stats surface (milestone B builds on this).
            stats = chunk_ingest.mission_stats(mission_id)
            assert stats.received == 1
            assert stats.acked == 1
            assert stats.duplicates == 0
            assert stats.unknown == 0
            assert stats.stored_bytes == len(sent["gzip_data"])

    def test_duplicate_delivery_acked_twice_stored_once(
        self, dialer_env, db, user, client
    ):
        """Same (mission_id, seq) delivered twice on one connection: one
        file, one row, an ack BOTH times (idempotent re-ack, §4)."""
        _, token = user
        cn = _unique_cn()
        # chunk_after_accept sends seq 0, then chunk_plan sends seq 0 again.
        with FakeAgent(cn, chunk_after_accept=True, chunk_plan=[0]) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")

            wait_until(
                lambda: len(_chunk_acks(agent)) >= 2,
                timeout=15,
                message="duplicate chunk not re-acked",
            )
            assert [a["seq"] for a in _chunk_acks(agent)] == [0, 0]
            rows = _chunk_rows(mission_id)
            assert len(rows) == 1  # no second row for the duplicate
            path = Path(chunk_ingest.chunk_file_path(mission_id, cn, 0))
            assert path.read_bytes() == agent.sent_chunks[0]["gzip_data"]
            # The duplicate re-ack is audited (an event that matters).
            dups = _agent_audit_rows(cn, "chunk_duplicate")
            assert len(dups) == 1
            assert dups[0].mission_id == mission_id
            assert dups[0].detail["conflict"] is False
            stats = chunk_ingest.mission_stats(mission_id)
            assert stats.acked == 1
            assert stats.duplicates == 1

    def test_out_of_order_chunks_stored_and_acked(
        self, dialer_env, db, user, client
    ):
        """Buffered retries may arrive out of order (§4): seq 1 then 0 —
        both stored, both acked (ordering is milestone B's job)."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, chunk_plan=[1, 0]) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")

            wait_until(
                lambda: len(_chunk_acks(agent)) >= 2,
                timeout=15,
                message="out-of-order chunks not both acked",
            )
            assert [a["seq"] for a in _chunk_acks(agent)] == [1, 0]
            rows = _chunk_rows(mission_id)
            assert [row.seq for row in rows] == [0, 1]  # stored regardless of order
            for seq in (0, 1):
                path = Path(chunk_ingest.chunk_file_path(mission_id, cn, seq))
                assert path.exists()

    def test_reconnect_replays_chunk_reacked_no_second_row(
        self, dialer_env, db, user, client
    ):
        """RE-ACK AFTER RECONNECT (mandatory, §4): chunk delivered+acked,
        connection killed, reconnect, identical chunk re-sent -> re-acked,
        nothing double-stored."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, chunk_after_accept=True) as agent1:
            _make_dial_agent(db, cn, agent1.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")
            wait_until(
                lambda: len(_chunk_acks(agent1)) >= 1,
                timeout=15,
                message="first chunk never acked",
            )
            original_bytes = agent1.sent_chunks[0]["gzip_data"]

        # The mission is still "running" (the agent vanished without a
        # terminal frame), so NV reconnects; agent2 replays the parked
        # chunk right after hello (the agent unparks on reconnect).
        with FakeAgent(cn, chunks_on_connect=[(mission_id, 0)]) as agent2:
            with SessionLocal() as session:
                agent_registry.upsert_agent(
                    session, cn, listen_addr="127.0.0.1", listen_port=agent2.port
                )
                session.commit()
            wait_until(
                lambda: len(_chunk_acks(agent2)) >= 1,
                timeout=25,
                message="replayed chunk not re-acked after reconnect",
            )
            assert _chunk_acks(agent2)[0]["seq"] == 0
            # Identical bytes re-delivered: still exactly one row, and
            # the stored file is the ORIGINAL capture (no overwrite).
            rows = _chunk_rows(mission_id)
            assert len(rows) == 1
            path = Path(chunk_ingest.chunk_file_path(mission_id, cn, 0))
            assert path.read_bytes() == original_bytes
            dup = _agent_audit_rows(cn, "chunk_duplicate")
            assert len(dup) == 1
            assert dup[0].detail["conflict"] is False

    def test_unknown_mission_chunk_not_acked_connection_stays_up(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """A chunk for an unknown mission_id (e.g. after NV DB loss): NOT
        acked, audit row written, connection stays up (the agent retries
        then parks; §4)."""
        # A 1 s heartbeat keeps the aliveness proof (ping arrival) quick.
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        cn = _unique_cn()
        ghost_mission = "f0000000-0000-0000-0000-00000000000f"
        with FakeAgent(cn, chunks_on_connect=[(ghost_mission, 3)]) as agent:
            _make_dial_agent(db, cn, agent.port)
            dialer_module._get_dialer().ensure_agent_connection(cn)
            wait_until(
                lambda: agent.chunks_sent >= 1,
                timeout=15,
                message="chunk never sent",
            )
            # The chunk_unknown_mission audit row is committed INSIDE
            # ingest_chunk, before its no-ack return: once it exists the
            # delivery was fully processed, so no ack can ever follow
            # (this event replaces the old fixed sleep).
            wait_until(
                lambda: len(_agent_audit_rows(cn, "chunk_unknown_mission")) >= 1,
                timeout=15,
                message="unknown-mission chunk never audited",
            )
            audits = _agent_audit_rows(cn, "chunk_unknown_mission")
            assert audits[0].mission_id == ghost_mission
            assert audits[0].detail["seq"] == 3
            assert _chunk_rows(ghost_mission) == []  # nothing stored
            stats = chunk_ingest.mission_stats(ghost_mission)
            assert stats.unknown == 1
            # The connection is alive: NV pings on the same connection.
            wait_until(
                lambda: any(m.get("type") == "ping" for m in agent.received),
                timeout=15,
                message="connection did not survive the unknown-mission chunk",
            )
            assert _chunk_acks(agent) == []  # never acked
            assert len(agent.connection_starts) == 1  # no reconnect

    def test_malformed_chunk_not_acked_connection_stays_up(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """A chunk failing the pre-persist sanity checks (bad gzip magic):
        NOT acked, audit + log, connection stays up."""
        # A 1 s heartbeat keeps the aliveness proof (ping arrival) quick.
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, chunk_malformed="bad_gzip_magic") as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")
            wait_until(
                lambda: agent.chunks_sent >= 1,
                timeout=15,
                message="malformed chunk never sent",
            )
            # record_malformed_chunk commits the audit row BEFORE the
            # no-ack return: once it exists the delivery was fully
            # processed, so no ack can ever follow (this event replaces
            # the old fixed sleep).
            wait_until(
                lambda: len(_agent_audit_rows(cn, "chunk_malformed")) >= 1,
                timeout=15,
                message="malformed chunk never audited",
            )
            assert "gzip" in _agent_audit_rows(cn, "chunk_malformed")[0].detail["reason"]
            assert _chunk_rows(mission_id) == []  # nothing stored
            # The connection is alive: NV pings on the same connection.
            wait_until(
                lambda: any(m.get("type") == "ping" for m in agent.received),
                timeout=15,
                message="connection did not survive the malformed chunk",
            )
            assert _chunk_acks(agent) == []  # never acked
            assert len(agent.connection_starts) == 1  # no reconnect
            assert _latest_task(cn).state == "running"

    def test_truncated_header_chunk_not_acked(self, dialer_env, db, user, client):
        """Truncated chunk header (seq cut off): not acked, audited,
        connection up."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, chunk_malformed="truncated_header") as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            wait_task_state(cn, "running")
            wait_until(
                lambda: agent.chunks_sent >= 1,
                timeout=15,
                message="truncated chunk never sent",
            )
            # The chunk_malformed audit row is the processing-complete
            # marker (committed before the no-ack return): once it exists
            # no ack can ever follow (this event replaces the old fixed
            # sleep).
            wait_until(
                lambda: len(_agent_audit_rows(cn, "chunk_malformed")) >= 1,
                timeout=15,
                message="truncated chunk never audited",
            )
            assert _chunk_acks(agent) == []
            assert len(agent.connection_starts) == 1

    def test_chunk_after_stop_still_stored_and_acked(
        self, dialer_env, db, user, client
    ):
        """§3 graceful stop: the agent flushes the partial chunk and
        delivers buffered chunks AFTER the stop — such chunks are still
        stored + acked even though the mission is already terminal."""
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, chunk_after_stop=True) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")

            resp = client.post(
                f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
            )
            assert resp.status_code == 200
            wait_task_state(cn, "stopped")

            # The post-stop flush chunk: still stored + acked.
            wait_until(
                lambda: len(_chunk_acks(agent)) >= 1,
                timeout=15,
                message="post-stop flush chunk never acked",
            )
            assert _chunk_acks(agent)[0]["seq"] == 0
            rows = _chunk_rows(mission_id)
            assert len(rows) == 1
            assert rows[0].agent_cn == cn
            path = Path(chunk_ingest.chunk_file_path(mission_id, cn, 0))
            assert path.exists()


# ── Status downgrade guard ─────────────────────────────────────────────


class TestStatusDowngradeGuard:
    def test_starting_after_running_is_ignored(
        self, dialer_env, db, user, client, caplog
    ):
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, bogus_starting=True) as agent:
            _make_dial_agent(db, cn, agent.port)
            with caplog.at_level("WARNING", logger="netvisor.dialer"):
                resp = client.post(
                    "/api/capture/missions",
                    json=_mission_body(cn),
                    cookies=_auth_cookie(token),
                )
                assert resp.status_code == 201
                mission_id = resp.json()["id"]
                wait_task_state(cn, "running")
                # The bogus status(starting) was sent right after
                # status(running): the guard's own log line proves the
                # bogus frame was processed AND swallowed — no audit row
                # can ever follow it (this event replaces the old fixed
                # sleep).
                wait_until(
                    lambda: any(
                        "bogus downgrade to starting" in r.getMessage()
                        for r in caplog.records
                    ),
                    timeout=15,
                    message="downgrade guard never logged the bogus starting",
                )
            # The task stays running and no bogus audit transition exists.
            assert _latest_task(cn).state == "running"
            assert _latest_mission(cn).state == "running"

            def status_audits():
                return _db_read(
                    lambda session: session.query(CaptureAudit)
                    .filter_by(mission_id=mission_id, action="mission_status")
                    .all()
                )

            # NOTE: exactly ONE "running" status audit row is expected —
            # mission_accept leaves the task "starting", so the legit
            # status(running) frame is the REAL starting -> running
            # promotion (one audit row). The guard must have ALSO
            # swallowed the bogus starting frame: no audit row may carry
            # state=starting.
            assert len(status_audits()) == 1
            assert status_audits()[0].detail["state"] == "running"
            assert all(
                row.detail.get("state") != "starting" for row in status_audits()
            ), "bogus starting downgrade was applied/audited"


# ── Session loop unit checks (fed frames + stub writer) ────────────────


class _StubWriter:
    """Minimal writer stand-in for _session_loop unit checks: records
    every written frame (the frame type is byte 4 of an encoded frame)."""

    def __init__(self):
        self.written: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        return None


def _frame_types(writer: _StubWriter) -> list[int]:
    return [data[4] for data in writer.written]


async def _run_session_briefly(conn, reader, writer, seconds: float) -> None:
    task = asyncio.create_task(conn._session_loop(reader, writer))
    await asyncio.sleep(seconds)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


class TestSessionLoop:
    def test_pending_read_survives_ping_and_shuts_down_cleanly(self, monkeypatch):
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        conn = dialer_module.AgentConnection("agent-x")

        async def scenario():
            ping_sent = asyncio.Event()
            next_read_started = asyncio.Event()
            read_calls = 0
            cancelled_reads = 0

            class TrackingReader(asyncio.StreamReader):
                async def readexactly(self, count):
                    nonlocal read_calls, cancelled_reads
                    read_calls += 1
                    # The normal pong uses two reads: length and body.
                    if read_calls == 3:
                        next_read_started.set()
                    try:
                        if read_calls == 2:
                            await ping_sent.wait()
                        return await super().readexactly(count)
                    except asyncio.CancelledError:
                        cancelled_reads += 1
                        raise

            reader = TrackingReader()
            reader.feed_data(
                frame_codec.encode_frame(
                    frame_codec.PONG, _json_bytes({"type": "pong", "seq": 1})
                )
            )

            async def signal_ping():
                ping_sent.set()

            writer = _StubWriter()
            monkeypatch.setattr(writer, "drain", signal_ping)
            task = asyncio.create_task(conn._session_loop(reader, writer))
            try:
                await asyncio.wait_for(next_read_started.wait(), timeout=5.0)
                assert _frame_types(writer) == [frame_codec.PING]
                assert conn._pings_outstanding == {}
                assert conn._pong_mismatches == 0
                assert cancelled_reads == 0
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            assert cancelled_reads == 1

        asyncio.run(scenario())

    def test_ping_fires_on_fixed_interval_despite_traffic(self, monkeypatch):
        """Unit-level regression for the fixed-interval cadence: buffered
        agent frames are consumed instantly while pings still fire every
        heartbeat interval."""
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        # The fed payloads are not valid chunks; stub the malformed-chunk
        # audit so this unit test stays hermetic (no DB writes).
        malformed: list[tuple] = []
        monkeypatch.setattr(
            chunk_ingest,
            "record_malformed_chunk",
            lambda cn, size, reason: malformed.append((cn, size, reason)),
        )
        conn = dialer_module.AgentConnection("agent-x")

        async def scenario():
            reader = asyncio.StreamReader()
            for _ in range(30):
                reader.feed_data(frame_codec.encode_frame(frame_codec.CHUNK, b"x" * 16))
            writer = _StubWriter()
            await _run_session_briefly(conn, reader, writer, 2.5)
            return writer, malformed

        writer, malformed = asyncio.run(scenario())
        pings = _frame_types(writer).count(frame_codec.PING)
        assert pings >= 2, f"expected >=2 fixed-interval pings in 2.5s, got {pings}"
        assert conn._chunks_seen == 30  # every chunk consumed, none acked
        assert len(malformed) == 30  # every chunk routed through ingest

    def test_pong_with_matching_seq_is_consumed(self, monkeypatch):
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        conn = dialer_module.AgentConnection("agent-x")

        async def scenario():
            reader = asyncio.StreamReader()
            writer = _StubWriter()
            loop = asyncio.get_running_loop()
            loop.call_later(
                1.8,
                reader.feed_data,
                frame_codec.encode_frame(
                    frame_codec.PONG, _json_bytes({"type": "pong", "seq": 1})
                ),
            )
            await _run_session_briefly(conn, reader, writer, 2.5)
            # Ping seq 1 (sent at ~1s) was answered by the pong at ~1.8s:
            # consumed by SEQ (the pong frame itself never clears the
            # outstanding set) and no mismatch was counted. A second ping
            # may still be outstanding at cancellation time.
            assert 1 not in conn._pings_outstanding
            assert conn._pong_mismatches == 0

        asyncio.run(scenario())

    def test_unsolicited_pong_is_counted_not_fatal(self):
        conn = dialer_module.AgentConnection("agent-x")

        async def scenario():
            reader = asyncio.StreamReader()
            reader.feed_data(
                frame_codec.encode_frame(
                    frame_codec.PONG, _json_bytes({"type": "pong", "seq": 99})
                )
            )
            writer = _StubWriter()
            await _run_session_briefly(conn, reader, writer, 0.5)
            return writer

        writer = asyncio.run(scenario())
        assert conn._pong_mismatches == 1
        # The connection stayed up (no pings sent in the short window).
        assert _frame_types(writer).count(frame_codec.PING) == 0

    def test_stale_pong_after_other_frames_is_counted_not_fatal(self, monkeypatch):
        conn = dialer_module.AgentConnection("agent-x")
        # An outstanding ping whose answer was preempted by a chunk (the
        # chunk clears the outstanding set): the late pong is stale —
        # counted, but not fatal.
        conn._pings_outstanding[7] = time.monotonic() + 30.0
        # The chunk payload is not a valid chunk; stub the malformed-chunk
        # audit (hermetic unit test, no DB writes).
        monkeypatch.setattr(
            chunk_ingest, "record_malformed_chunk", lambda cn, size, reason: None
        )

        async def scenario():
            reader = asyncio.StreamReader()
            reader.feed_data(frame_codec.encode_frame(frame_codec.CHUNK, b"x" * 8))
            reader.feed_data(
                frame_codec.encode_frame(
                    frame_codec.PONG, _json_bytes({"type": "pong", "seq": 7})
                )
            )
            writer = _StubWriter()
            await _run_session_briefly(conn, reader, writer, 0.5)

        asyncio.run(scenario())
        assert conn._pings_outstanding == {}  # cleared by the chunk frame
        assert conn._pong_mismatches == 1

    def test_pong_timeout_ends_session_as_failed(self, monkeypatch):
        monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 1)
        monkeypatch.setattr(dialer_module, "PONG_TIMEOUT_SEC", 0.5)
        conn = dialer_module.AgentConnection("agent-x")

        async def scenario():
            reader = asyncio.StreamReader()  # stays empty: no pong ever
            writer = _StubWriter()
            with pytest.raises(dialer_module._SessionFailed):
                await asyncio.wait_for(conn._session_loop(reader, writer), timeout=5.0)

        asyncio.run(scenario())
        assert conn._ping_seq >= 1  # at least one ping went out first

    def test_error_frame_ends_session_as_failed(self):
        conn = dialer_module.AgentConnection("agent-x")

        async def scenario():
            reader = asyncio.StreamReader()
            reader.feed_data(
                frame_codec.encode_frame(
                    frame_codec.ERROR,
                    _json_bytes({"type": "error", "code": "busy", "detail": "x"}),
                )
            )
            writer = _StubWriter()
            with pytest.raises(dialer_module._SessionFailed):
                await conn._session_loop(reader, writer)

        asyncio.run(scenario())

    def test_unknown_frame_type_sends_error_and_ends_session_as_failed(self):
        conn = dialer_module.AgentConnection("agent-x")

        async def scenario():
            reader = asyncio.StreamReader()
            reader.feed_data(
                frame_codec.encode_frame(0x7F, _json_bytes({"type": "mystery"}))
            )
            writer = _StubWriter()
            with pytest.raises(dialer_module._SessionFailed):
                await conn._session_loop(reader, writer)
            return writer

        writer = asyncio.run(scenario())
        errors = [d for d in writer.written if d[4] == frame_codec.ERROR]
        assert len(errors) == 1

    def test_malformed_json_ends_session_as_failed(self):
        conn = dialer_module.AgentConnection("agent-x")

        async def scenario():
            reader = asyncio.StreamReader()
            reader.feed_data(
                frame_codec.encode_frame(frame_codec.MISSION_STATUS, b"not-json")
            )
            writer = _StubWriter()
            with pytest.raises(dialer_module._SessionFailed):
                await conn._session_loop(reader, writer)

        asyncio.run(scenario())

    def test_transport_eof_ends_session_cleanly(self):
        conn = dialer_module.AgentConnection("agent-x")

        async def scenario():
            reader = asyncio.StreamReader()
            reader.feed_eof()
            writer = _StubWriter()
            # No exception: a CLEAN session end (the backoff resets).
            await asyncio.wait_for(conn._session_loop(reader, writer), timeout=5.0)
            return writer

        writer = asyncio.run(scenario())
        assert _frame_types(writer).count(frame_codec.PING) == 0


# ── Slice 3 milestone B: live topology through the real ingest path ────


def make_ip_pcap_gz(
    flows: list[tuple[str, str]], base_ts: float = 1764800000.0
) -> bytes:
    """A gzipped classic pcap of REAL IP/UDP frames: the live-topology
    tests need packets the parser turns into actual nodes/edges (the
    raw-Ethernet frames of make_classic_pcap_gz dissect to nothing)."""
    buf = io.BytesIO()
    writer = PcapWriter(buf, linktype=1, sync=True)
    ts = base_ts
    for src, dst in flows:
        pkt = (
            Ether(src="aa:bb:cc:00:00:01", dst="00:0c:29:00:00:09")
            / IP(src=src, dst=dst)
            / UDP(sport=50000, dport=443)
            / Raw(b"payload")
        )
        pkt.time = ts
        writer.write(pkt)
        ts += 0.1
    writer.flush()
    return gzip.compress(buf.getvalue(), mtime=0)


class TestChunkLiveTopology:
    """Milestone B wiring through the REAL ingest path: dialer ack ->
    schedule_apply -> background worker -> ONE merged growing graph."""

    def test_chunk_stream_builds_merged_live_graph(
        self, dialer_env, db, user, client
    ):
        """Chunks delivered 2,0,1 over TLS are folded strictly by seq into
        the mission's merged graph, and bundled_bytes carries the
        UNCOMPRESSED pcap size."""
        _, token = user
        cn = _unique_cn()
        body0 = make_ip_pcap_gz([("10.0.0.5", "10.0.0.9"), ("10.0.0.5", "10.0.0.9")])
        body1 = make_ip_pcap_gz([("10.0.0.9", "10.0.0.7")])
        body2 = make_ip_pcap_gz([("10.0.0.5", "10.0.0.7")])
        with FakeAgent(
            cn, chunk_bodies={0: body0, 1: body1, 2: body2}, chunk_plan=[2, 0, 1]
        ) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions",
                json=_mission_body(cn),
                cookies=_auth_cookie(token),
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "running")

            wait_until(
                lambda: sum(1 for row in _chunk_rows(mission_id) if row.applied) == 3,
                timeout=15,
                message="apply worker never folded all 3 chunks in",
            )
            snapshot = mission_live.mission_snapshot(mission_id)
            nodes = sorted(
                n["data"]["id"] for n in snapshot["topology"]["elements"]["nodes"]
            )
            assert nodes == ["10.0.0.5", "10.0.0.7", "10.0.0.9"]
            edges = {
                e["data"]["id"]: e["data"]["totalPackets"]
                for e in snapshot["topology"]["elements"]["edges"]
            }
            assert edges == {
                "10.0.0.5-10.0.0.9": 2,
                "10.0.0.7-10.0.0.9": 1,
                "10.0.0.5-10.0.0.7": 1,
            }
            assert snapshot["topology"]["stats"]["totalPackets"] == 4
            assert snapshot["counters"]["bundled_bytes"] == sum(
                len(gzip.decompress(body)) for body in (body0, body1, body2)
            )

    def test_mission_frames_publish_status_events(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """Every mission-state transition the dialer commits reaches the
        SSE event bus (publish_status) — accept -> running, complete ->
        terminal."""
        published: list[tuple[str, str]] = []
        monkeypatch.setattr(
            mission_live,
            "publish_status",
            lambda mission_id, state, detail=None: published.append(
                (mission_id, state)
            ),
        )
        _, token = user
        cn = _unique_cn()
        with FakeAgent(cn, auto_complete=True) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions",
                json=_mission_body(cn),
                cookies=_auth_cookie(token),
            )
            assert resp.status_code == 201
            mission_id = resp.json()["id"]
            wait_task_state(cn, "completed")
        states = [state for mid, state in published if mid == mission_id]
        assert states, "no status events published"
        assert states[0] == "running"
        # The terminal publish happens AFTER the BLOCKING finalization
        # inside the complete handler (commit -> finalize -> publish), so
        # wait_task_state alone races it under load — wait for the event
        # explicitly (pre-existing flake, reproduced on plain main).
        wait_until(
            lambda: (
                states := [state for mid, state in published if mid == mission_id]
            )
            and states[-1] == "completed",
            message="terminal status event never published",
        )
        states = [state for mid, state in published if mid == mission_id]
        assert states[-1] == "completed"
