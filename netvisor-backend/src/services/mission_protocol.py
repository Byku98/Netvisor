"""Signed mission-offer building (Branch 2, live capture) — pure, no DB.

Builds the wire shape of PROTOCOL.md §3: the MissionPayload dict and the
signed envelope {"type": "mission", "key_id", "sig", "payload"}. All
signing/canonicalization is delegated to capture_ca (canonical bytes are
pinned byte-for-byte by netvisor-agent/internal/signature/signature_test.go
— do NOT reimplement them here).

Timing: v1 has no scheduled windows, so window_start is "" (start
immediately) and window_end is a hard end computed from the CURRENT clock
at offer-build time — this is why the mission row keeps window_end NULL
until dispatch (a queued mission must never carry a stale window).
"""

import base64
import hashlib
from datetime import UTC, datetime, timedelta

from src.config import settings
from src.services import capture_ca

# Envelope key_id prefix (informational; agents pin the key itself —
# PROTOCOL.md §3). 12 hex chars of the public-key digest are enough to
# tell rotations apart without leaking the full key fingerprint.
_KEY_ID_PREFIX = "nv-ed25519-"


def rfc3339_utc(dt: datetime) -> str:
    """RFC3339 UTC timestamp at second precision (protocol `ts` format)."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_mission_payload(
    task_filter_json: dict,
    *,
    mission_id: str,
    host: str,
    owner: str,
    reason: str,
    interfaces: list[str] | None,
    duration_sec: int,
    host_count: int = 1,
) -> dict:
    """Build one MissionPayload for a per-host task.

    - host = the agent's cert CN (= its identity; the agent refuses
      missions whose host does not match).
    - owner = the requesting user's USERNAME (PROTOCOL.md: "NV user from
      JWT" — the hello example shows "alice").
    - filter is a CLEAN copy: ports ascending, hosts sorted, and keys
      dropped per Go omitempty semantics (canonical_mission_payload
      treats missing keys as zero values, so omitting is equivalent and
      keeps the payload identical to what a Go verifier re-serializes).
    - capture_all is DERIVED from an empty ports list (v1.14.3 deviation,
      user decision 2026-12-07): empty ports = no port filter = all
      traffic, so the wire filter always carries capture_all=true in that
      case (the agent's manifest gate then applies, PROTOCOL.md §9).
    - interfaces None -> Go nil slice -> canonical "null" (intended); the
      key is ALWAYS emitted (no omitempty on the Go struct) and null
      means "all approved interfaces" (agent resolves from its manifest).
    - max_bytes is the per-host slice of the mission's byte budget
      (issue #29, frozen decision #7): min(capture_max_mission_bytes,
      capture_max_mission_bytes_total // host_count) — the total budget
      splits evenly across the hosts and the per-agent cap stays the hard
      ceiling. host_count is the mission's host count (1 = a single-host
      mission, which keeps the historical per-agent max_bytes exactly).
    """
    now = datetime.now(UTC)
    flt: dict = {"proto": task_filter_json.get("proto", "any")}
    ports = task_filter_json.get("ports")
    if ports:
        flt["ports"] = sorted(int(port) for port in ports)
    hosts = task_filter_json.get("hosts")
    if hosts:
        flt["hosts"] = sorted(str(host) for host in hosts)
    if task_filter_json.get("capture_all") or not ports:
        # Derived capture_all: empty ports = all traffic (v1.14.3).
        flt["capture_all"] = True
    per_host_max_bytes = min(
        settings.capture_max_mission_bytes,
        settings.capture_max_mission_bytes_total // max(1, host_count),
    )
    return {
        "mission_id": mission_id,
        "host": host,
        "owner": owner,
        "reason": reason,
        "interfaces": list(interfaces) if interfaces is not None else None,
        "filter": flt,
        "window_start": "",
        "window_end": rfc3339_utc(now + timedelta(seconds=duration_sec)),
        "max_bytes": per_host_max_bytes,
        "chunk_seconds": settings.capture_chunk_seconds,
        "issued_at": rfc3339_utc(now),
    }


def build_mission_envelope(payload: dict) -> dict:
    """Wrap a payload in the signed mission envelope (PROTOCOL.md §3).

    The signature covers EXACTLY the canonical payload bytes (never the
    envelope); sig is the raw 64-byte ed25519 signature base64-encoded.
    """
    canonical = capture_ca.canonical_mission_payload(payload)
    sig = capture_ca.sign_mission_payload(canonical)
    return {
        "type": "mission",
        "key_id": _key_id(),
        "sig": base64.b64encode(sig).decode("ascii"),
        "payload": payload,
    }


def build_mission_release(mission_id: str) -> dict:
    """The mission_release frame payload (PROTOCOL.md §3b, issue #16):
    NV -> agent AFTER the arm phase — "open your packet sources now".

    mTLS-authenticated but deliberately NOT ed25519-signed: the signed
    offer already authorized the mission's window and limits; the release
    only picks the start moment, and the connection's peer-CN check
    (netvisor-mission-service) authenticates the sender. The agent answers
    nothing on the wire — its first mission_status frame (running) is the
    confirmation that the capture opened.
    """
    return {"type": "mission_release", "mission_id": mission_id}


def _key_id() -> str:
    """nv-ed25519-<12 hex of sha256(raw 32-byte public key)>."""
    raw_public = base64.b64decode(capture_ca.get_signing_public_key_base64())
    digest = hashlib.sha256(raw_public).hexdigest()
    return _KEY_ID_PREFIX + digest[:12]
