"""GET /api/sessions/{id}/export — PCAP download tests (branch feat/session-pcap-export).

Covers: unauthenticated 401, unknown-session 404, cross-user 404 (no
existence leak), anonymous cookie-only session 404 for a logged-in
caller, owner happy path (content-type, attachment Content-Disposition,
body == blob bytes), missing-file 404 (row alive, blob gone), the
filename-extension edge case (stored name without the blob's extension
gets the blob's extension appended) and path-separator sanitization of
the Content-Disposition filename.

No PCAP fixture needed — every test writes a tiny fake blob file into the
tmp pcapstore and points a session row at it.
"""

import uuid
from pathlib import Path

from src.auth.jwt import create_access_token
from src.config import settings
from src.db.models import Session as SessionModel
from src.db.models import User
from tests.conftest import auth_cookie

DEFAULT_BLOB = b"\xd4\xc3\xb2\xa1fake-capture-bytes"


def _make_session(
    db,
    user_id: str | None = None,
    cookie_id: str | None = None,
    filename: str = "capture.pcapng",
    blob_name: str | None = None,
    blob_bytes: bytes = DEFAULT_BLOB,
) -> SessionModel:
    """A session row + a tiny real blob file in the tmp pcapstore dir."""
    session_id = f"test-export-{uuid.uuid4().hex[:8]}"
    settings.pcapstore_dir.mkdir(parents=True, exist_ok=True)
    pcap_path = settings.pcapstore_dir / (blob_name or f"{session_id}.pcapng")
    pcap_path.write_bytes(blob_bytes)
    s = SessionModel(
        id=session_id,
        user_id=user_id,
        cookie_id=cookie_id,
        filename=filename,
        file_checksum="a" * 64,
        pcap_path=str(pcap_path),
        topology_json_path=str(settings.topology_dir / f"{session_id}.json"),
    )
    db.add(s)
    db.commit()
    return s


def _disposition_filename(resp) -> str:
    """The filename part of the Content-Disposition header."""
    value = resp.headers["content-disposition"]
    prefix = 'attachment; filename="'
    assert value.startswith(prefix), value
    return value[len(prefix) : -1]


class TestExportAuthorization:
    def test_no_auth_cookie_401(self, client, user, db):
        u, _ = user
        session = _make_session(db, user_id=u.id)
        resp = client.get(f"/api/sessions/{session.id}/export")
        assert resp.status_code == 401

    def test_unknown_session_404(self, client, user):
        _, token = user
        resp = client.get(
            f"/api/sessions/{uuid.uuid4()}/export",
            cookies=auth_cookie(token),
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Session not found"

    def test_other_users_session_404(self, client, user, db):
        """A session owned by another user answers the same 404 as a
        missing one (no existence leak, decision #21)."""
        owner, _ = user
        session = _make_session(db, user_id=owner.id)

        # A second, real account (a token for a nonexistent user id would
        # resolve to "not logged in" -> 401, not the 403 under test here).
        suffix = uuid.uuid4().hex[:8]
        other = User(
            username=f"other-{suffix}", email=f"other-{suffix}@example.com"
        )
        db.add(other)
        db.commit()
        other_token = create_access_token(other.id)

        resp = client.get(
            f"/api/sessions/{session.id}/export",
            cookies=auth_cookie(other_token),
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Session not found"

    def test_anonymous_session_404_for_logged_in_user(self, client, user, db):
        """Cookie-only sessions have no logged-in owner — a logged-in
        caller gets the same owner-scoped 404 (no existence leak)."""
        session = _make_session(db, cookie_id="anon-cookie-123")
        _, token = user
        resp = client.get(
            f"/api/sessions/{session.id}/export",
            cookies=auth_cookie(token),
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Session not found"


class TestExportDownload:
    def test_owner_happy_path(self, client, user, db):
        """Owner download: 200, pcap media type, attachment named after the
        session, and the body equals the blob bytes."""
        u, token = user
        blob = b"\xd4\xc3\xb2\xa1owner-blob-bytes"
        session = _make_session(
            db,
            user_id=u.id,
            filename="capture.pcapng",
            blob_name=f"{uuid.uuid4().hex}.pcapng",
            blob_bytes=blob,
        )
        resp = client.get(
            f"/api/sessions/{session.id}/export",
            cookies=auth_cookie(token),
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/vnd.tcpdump.pcap"
        assert (
            resp.headers["content-disposition"]
            == 'attachment; filename="capture.pcapng"'
        )
        assert resp.content == blob

    def test_missing_file_404(self, client, user, db):
        """Row exists but the blob is gone from disk -> 404, not a 500."""
        u, token = user
        session = _make_session(db, user_id=u.id)
        Path(session.pcap_path).unlink()

        resp = client.get(
            f"/api/sessions/{session.id}/export",
            cookies=auth_cookie(token),
        )
        assert resp.status_code == 404
        assert "PCAP file" in resp.json()["detail"]

    def test_empty_pcap_path_404(self, client, user, db):
        u, token = user
        session = _make_session(db, user_id=u.id)
        session.pcap_path = ""
        db.commit()

        resp = client.get(
            f"/api/sessions/{session.id}/export",
            cookies=auth_cookie(token),
        )
        assert resp.status_code == 404

    def test_filename_without_extension_gets_blob_ext(self, client, user, db):
        """Stored name lacking the blob's extension gets it appended
        (mission sessions carry the reason-only naming)."""
        u, token = user
        session = _make_session(
            db,
            user_id=u.id,
            filename="mission-foo",
            blob_name="x.pcap",
        )
        resp = client.get(
            f"/api/sessions/{session.id}/export",
            cookies=auth_cookie(token),
        )
        assert resp.status_code == 200
        assert _disposition_filename(resp) == "mission-foo.pcap"

    def test_filename_path_separators_sanitized(self, client, user, db):
        """Path separators in the display name cannot smuggle a
        multi-segment (subdirectory) filename into Content-Disposition."""
        u, token = user
        session = _make_session(
            db,
            user_id=u.id,
            filename="a/b\\c",
            blob_name="x.pcapng",
        )
        resp = client.get(
            f"/api/sessions/{session.id}/export",
            cookies=auth_cookie(token),
        )
        assert resp.status_code == 200
        assert _disposition_filename(resp) == "a_b_c.pcapng"
