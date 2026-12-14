"""DELETE /api/sessions/{id} — auth tests (issue #5, branch fix/session-delete-auth).

Covers: unauthenticated 401 (no credentials, foreign cookie — no
existence leak), the anonymous cookie owner's happy path, the
authenticated owner's happy path (row + blob + topology JSON gone),
cross-user 404 (no existence leak), a logged-in caller against an
anonymous cookie-only session (404) and against a missing id (404).

Auth tests build session rows directly (no PCAP fixture needed — delete
tolerates missing files); the end-to-end test uploads the real fixture
through the standard pipeline (guarded by require_fixture_pcap()).
"""

import uuid

from src.auth.jwt import create_access_token
from src.config import settings
from src.db.models import Session as SessionModel
from src.db.models import User
from tests.conftest import FIXTURE_PCAP, auth_cookie, require_fixture_pcap


def _make_session(
    db,
    user_id: str | None = None,
    cookie_id: str | None = None,
) -> SessionModel:
    """A session row with fake on-disk paths (the cleanup path tolerates
    missing files — no PCAP fixture needed for the auth matrix)."""
    session_id = f"test-delete-{uuid.uuid4().hex[:8]}"
    s = SessionModel(
        id=session_id,
        user_id=user_id,
        cookie_id=cookie_id,
        filename="doomed.pcapng",
        file_checksum="b" * 64,
        pcap_path=str(settings.pcap_dir / f"{session_id}.pcapng"),
        topology_json_path=str(settings.topology_dir / f"{session_id}.json"),
    )
    db.add(s)
    db.commit()
    return s


def _second_user(db) -> tuple[User, str]:
    """A second, real account (a token for a nonexistent user id would
    resolve to "not logged in" -> 401, not the 404 paths under test)."""
    suffix = uuid.uuid4().hex[:8]
    other = User(username=f"other-{suffix}", email=f"other-{suffix}@example.com")
    db.add(other)
    db.commit()
    return other, create_access_token(other.id)


class TestDeleteUnauthorized:
    def test_not_logged_in_401(self, client, user, db):
        u, _ = user
        session = _make_session(db, user_id=u.id)
        resp = client.delete(f"/api/sessions/{session.id}")
        assert resp.status_code == 401
        db.refresh(session)
        assert db.query(SessionModel).filter(SessionModel.id == session.id).first() is not None

    def test_foreign_cookie_401(self, client, db):
        """A wrong anonymous cookie must not learn the session exists."""
        session = _make_session(db, cookie_id="anon-cookie-123")
        resp = client.delete(
            f"/api/sessions/{session.id}",
            cookies={"netvisor_session": "other-cookie"},
        )
        assert resp.status_code == 401
        assert db.query(SessionModel).filter(SessionModel.id == session.id).first() is not None

    def test_missing_session_anonymous_401(self, client):
        """401 (not 404) for an unauthenticated caller on a random id —
        same no-existence-leak rule as the rename endpoint."""
        resp = client.delete(f"/api/sessions/{uuid.uuid4()}")
        assert resp.status_code == 401

    def test_cookie_never_grants_user_session_401(self, client, user, db):
        """A matching cookie on a logged-in-owned session is not
        ownership — only the account (or its own cookie sessions)."""
        u, _ = user
        session = _make_session(db, user_id=u.id, cookie_id="legacy-cookie")
        resp = client.delete(
            f"/api/sessions/{session.id}",
            cookies={"netvisor_session": "legacy-cookie"},
        )
        assert resp.status_code == 401
        assert db.query(SessionModel).filter(SessionModel.id == session.id).first() is not None


class TestDeleteCookieOwner:
    def test_cookie_owner_deletes_own_session(self, client, db):
        """The anonymous netvisor_session cookie holder of a cookie-owned
        session may delete it (owner scoping shared with GET /sessions)."""
        session = _make_session(db, cookie_id="anon-cookie-123")
        resp = client.delete(
            f"/api/sessions/{session.id}",
            cookies={"netvisor_session": "anon-cookie-123"},
        )
        assert resp.status_code == 200
        assert resp.json() == {"detail": "Session deleted", "sessionId": session.id}
        assert db.query(SessionModel).filter(SessionModel.id == session.id).first() is None


class TestDeleteAuthenticated:
    def test_owner_delete_removes_row_blob_and_topology_json(self, client, user, db):
        """Owner delete: row gone, the referenced blob unlinked (last
        reference), topology JSON unlinked."""
        u, token = user
        settings.pcapstore_dir.mkdir(parents=True, exist_ok=True)
        settings.topology_dir.mkdir(parents=True, exist_ok=True)
        blob = settings.pcapstore_dir / f"delete-{uuid.uuid4().hex}.pcapng"
        blob.write_bytes(b"blob bytes")
        topo = settings.topology_dir / f"delete-{uuid.uuid4().hex}.json"
        topo.write_text("{}", encoding="utf-8")
        s = SessionModel(
            id=f"test-delete-{uuid.uuid4().hex[:8]}",
            user_id=u.id,
            filename="own.pcapng",
            file_checksum="c" * 64,
            pcap_path=str(blob),
            topology_json_path=str(topo),
        )
        db.add(s)
        db.commit()

        resp = client.delete(f"/api/sessions/{s.id}", cookies=auth_cookie(token))
        assert resp.status_code == 200
        assert resp.json()["sessionId"] == s.id
        assert db.query(SessionModel).filter(SessionModel.id == s.id).first() is None
        assert not blob.exists()
        assert not topo.exists()

    def test_other_users_session_404(self, client, user, db):
        """Another user's session is indistinguishable from a missing one."""
        owner, _ = user
        session = _make_session(db, user_id=owner.id)
        _, other_token = _second_user(db)

        resp = client.delete(
            f"/api/sessions/{session.id}",
            cookies=auth_cookie(other_token),
        )
        assert resp.status_code == 404
        assert db.query(SessionModel).filter(SessionModel.id == session.id).first() is not None

    def test_logged_in_cannot_see_cookie_owned_session_404(self, client, user, db):
        """A logged-in caller gets the same 404 for an anonymous
        cookie-only session as for a foreign one (export semantics)."""
        session = _make_session(db, cookie_id="anon-cookie-123")
        _, token = user
        resp = client.delete(
            f"/api/sessions/{session.id}",
            cookies=auth_cookie(token),
        )
        assert resp.status_code == 404
        assert db.query(SessionModel).filter(SessionModel.id == session.id).first() is not None

    def test_missing_session_authenticated_404(self, client, user):
        _, token = user
        resp = client.delete(
            f"/api/sessions/{uuid.uuid4()}",
            cookies=auth_cookie(token),
        )
        assert resp.status_code == 404


class TestDeleteEndToEnd:
    def test_owner_upload_then_delete(self, client, user, db):
        """Real pipeline: upload as the owner, delete, row gone and the
        session disappears from the owner's list."""
        _, token = user
        require_fixture_pcap()
        with open(FIXTURE_PCAP, "rb") as f:
            upload = client.post(
                "/api/pcap/upload",
                files={"files": ("test_drop.pcapng", f, "application/octet-stream")},
                cookies=auth_cookie(token),
            )
        assert upload.status_code == 200
        session_id = upload.json()["sessionId"]

        resp = client.delete(f"/api/sessions/{session_id}", cookies=auth_cookie(token))
        assert resp.status_code == 200
        assert resp.json()["sessionId"] == session_id
        assert db.query(SessionModel).filter(SessionModel.id == session_id).first() is None

        listing = client.get("/api/sessions", cookies=auth_cookie(token))
        assert listing.status_code == 200
        assert all(s["id"] != session_id for s in listing.json())
