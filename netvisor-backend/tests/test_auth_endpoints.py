"""Auth endpoints, JWT and cookie behavior — test-suite audit + fill (issue #44).

Audit-only slice (scope decision 2026-12-17): the refresh-token rotation
endpoint stays DROPPED — the 2026-10-19 cookie-auth fix removed the refresh
token deliberately (single 7-day httpOnly cookie; lswsgi collapses duplicate
Set-Cookie headers), so no second token is re-introduced. The #44 audit
slice was test-only; the later #85 bcrypt-limit fix did touch src/ (see
TestPasswordLengthLimit at the bottom of this module).

Coverage matrix (behavior -> covered by):

  Auth endpoints (this module — previously ZERO direct tests)
  ---------------------------------------------------------------------------
  register happy path: user row, AuthResponse shape, hasGoogle=false,
    auth cookie set (HttpOnly, SameSite=lax, Path=/)              TestRegister
  register duplicate username / duplicate email -> 409, no cookie TestRegister
  login by username / by email -> 200 + auth cookie               TestLogin
  login wrong password / unknown identifier -> 401, no cookie     TestLogin
  login on a Google-only account (no password hash) -> 401        TestLogin
  bcrypt 72-byte limit: register >72 UTF-8 bytes (ASCII and
    multibyte) -> 422, no row/cookie; exact 72-byte password
    registers and logs in; oversize login -> 401, never 500,
    and no silent-truncation match                               TestPasswordLengthLimit
  google login unconfigured (no client id) -> 503                 TestGoogleLogin
  google login: valid ID token -> new user (username sanitized
    from email) + auth cookie                                     TestGoogleLogin
  google login: repeat with same google sub -> same account,
    no duplicate row                                              TestGoogleLogin
  google login: email links to an existing local account
    (google_id set, local password still works)                   TestGoogleLogin
  google login: invalid ID token -> 401, no row created           TestGoogleLogin
  google login: email-less ID token (missing / "" / blank email
    claim) -> 401, no row, no cookie, never 500 (issue #89)       TestGoogleLogin
  logout: clears access_token AND the legacy refresh_token        TestLogout
  full cookie flow: register -> me 200 -> logout -> me 401        TestLogout
  me: 200 with valid cookie / 401 without                         TestMe

  JWT + cookie mechanics (this module)
  ---------------------------------------------------------------------------
  create_access_token/decode_token round-trip (sub, type=access)   TestJwtModule
  decode_token: expired / garbage / wrong-secret / alg=none -> None
                                                                   TestJwtModule
  cookie JWT rejected at the dependency: expired, wrong secret,
    type != "access", unknown sub                                 TestMe
  cookie Max-Age pins the 7-day token lifetime (604800 s)          TestCookieAttributes
  Secure flag auto-detect: absent over plain http, present via
    X-Forwarded-Proto: https (proxy deployment)                   TestCookieAttributes
  login and google cookies share the cookie attributes            TestCookieAttributes

  Auth-dependency enforcement on protected endpoints (other suites —
  listed for the audit; each already had 401/scoping tests, unchanged)
  ---------------------------------------------------------------------------
  DELETE /sessions/{id} 401/403/404 scoping       test_delete_session_auth.py
  PATCH /sessions/{id} 401/403/404 scoping        test_rename_session.py
  GET  /sessions/{id}/export 401/404 scoping      test_session_export.py
  AI endpoints (insights/models/usage/chats) 401  test_ai_endpoints.py,
                                                  test_chat_history.py
  capture missions + agents list/manifest 401     test_capture_missions.py,
                                                  test_manifest_approval.py
  mission SSE stream 401                          test_mission_live.py
  anonymous netvisor_session 24h max-age/expiry   test_multi_upload.py
  prod WSGI bridge passes the auth cookie         test_wsgi_bridge.py
  users/me/sessions: 401 + owner scoping          TestUsersMeSessions (was
                                                  uncovered — added here)

  Known BUGS found by this audit:
  ---------------------------------------------------------------------------
  1. FIXED by issue #85 (pinned by TestPasswordLengthLimit below):
     Passwords longer than 72 bytes used to hit bcrypt 5.x ValueError
     ("password cannot be longer than 72 bytes") -> POST /api/auth/register
     returned 500, and POST /api/auth/login against an existing account
     500ed for ANY 73+ byte password attempt. Now RegisterRequest rejects
     >72 UTF-8 byte passwords with 422 and _verify_password returns False
     (-> 401) for oversize login input (no silent truncation).
  2. FIXED by issue #89 (pinned by TestGoogleLogin below): Google login
     with an email-less ID token used to create the first account with
     email="", and the SECOND different google sub then violated
     users.email UNIQUE("") -> unhandled IntegrityError -> 500. Now a token
     whose email claim is missing, empty or blank is rejected with 401
     ("Google account has no email") before any DB access — no email-less
     Google accounts exist.
  3. Hardening notes (not bugs, not fixed): RegisterRequest/LoginRequest
     accept empty username/email/password (no min-length validation);
     register is not rate-limited; logout also clearing the legacy
     refresh_token cookie is intentional cleanup, not a bug.

Fixture-free: no PCAP data needed. Google OAuth is mocked at
id_token.verify_oauth2_token (no network). Settings fields that a local
.env could override (google_client_id, auth_token_expire_days) are
monkeypatched explicitly so the pinned contract values hold everywhere.
"""

import base64
import json
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from jose import jwt as jose_jwt

import src.api.routes.auth as auth_routes
from src.auth.jwt import create_access_token, decode_token
from src.config import settings
from src.db.models import Session as SessionModel
from src.db.models import User
from tests.conftest import auth_cookie

# One shared fixture password for the register/login/_make_user defaults —
# a drift here would break the hash cross-check in TestRegister.
_FIXTURE_PASSWORD = "s3cret-pass"


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _register(client, username: str, email: str, headers: dict | None = None):
    return client.post(
        "/api/auth/register",
        json={"username": username, "email": email, "password": _FIXTURE_PASSWORD},
        headers=headers or {},
    )


def _login(client, identifier: str, password: str = _FIXTURE_PASSWORD):
    return client.post(
        "/api/auth/login",
        json={"usernameOrEmail": identifier, "password": password},
    )


def _mock_google_verify(monkeypatch, claims: dict, error: Exception | None = None):
    """Replace id_token.verify_oauth2_token with an identity fake (no network).

    The route module imported google.oauth2.id_token directly, so patching
    the attribute on that imported module object intercepts the call.
    """

    def fake_verify(token, request, audience):
        if error is not None:
            raise error
        return claims

    monkeypatch.setattr(auth_routes.id_token, "verify_oauth2_token", fake_verify)


def _make_user(db, prefix: str, with_password: str | None = _FIXTURE_PASSWORD) -> User:
    """A real user row (unique per test) so DB uniqueness checks apply.

    Re-implements the conftest ``user`` fixture on purpose (fixtures cannot
    take arguments): callers here need custom prefixes and password-less
    (Google-only) accounts.
    """
    u = User(
        username=_unique(prefix),
        email=f"{_unique(prefix)}@example.com",
        password_hash=(
            auth_routes._hash_password(with_password) if with_password else None
        ),
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _craft_token(payload: dict, secret: str) -> str:
    return jose_jwt.encode(payload, secret, algorithm="HS256")


def _alg_none_token(payload: dict) -> str:
    """Hand-built alg=none token (classic algorithm-confusion probe)."""

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    header = b64(json.dumps({"alg": "none", "typ": "JWT"}).encode("ascii"))
    body = b64(json.dumps(payload).encode("ascii"))
    return f"{header}.{body}."


class TestRegister:
    def test_register_creates_user_and_sets_auth_cookie(self, client, db, monkeypatch):
        monkeypatch.setattr(settings, "auth_token_expire_days", 7)
        username, email = _unique("reg"), f"{_unique('reg')}@example.com"
        resp = _register(client, username, email)
        assert resp.status_code == 200

        body = resp.json()
        assert body["user"]["username"] == username
        assert body["user"]["email"] == email
        assert body["user"]["hasGoogle"] is False
        assert body["user"]["id"]
        assert "createdAt" in body["user"]

        row = db.query(User).filter(User.username == username).first()
        assert row is not None
        assert row.email == email
        assert row.password_hash and row.password_hash != _FIXTURE_PASSWORD

        # Cookie: httpOnly auth cookie carrying a usable JWT for the new id
        header = resp.headers.get("set-cookie", "").lower()
        assert header.startswith("access_token=")
        assert "httponly" in header
        assert "samesite=lax" in header
        assert "path=/" in header
        assert "max-age=604800" in header  # 7 days, the pinned token lifetime
        cookie_value = resp.cookies.get("access_token")
        assert cookie_value is not None
        payload = decode_token(cookie_value)
        assert payload is not None
        assert payload["sub"] == row.id
        assert payload["type"] == "access"

    def test_register_duplicate_username_409(self, client, db):
        existing = _make_user(db, "regdup")
        resp = _register(client, existing.username, f"{_unique('regdup')}@example.com")
        assert resp.status_code == 409
        assert "Username" in resp.json()["detail"]
        assert resp.headers.get("set-cookie") is None

    def test_register_duplicate_email_409(self, client, db):
        existing = _make_user(db, "regdup")
        resp = _register(client, _unique("regdup"), existing.email)
        assert resp.status_code == 409
        assert "Email" in resp.json()["detail"]
        assert resp.headers.get("set-cookie") is None


class TestLogin:
    def test_login_by_username(self, client, db):
        u = _make_user(db, "login")
        resp = _login(client, u.username)
        assert resp.status_code == 200
        assert resp.json()["user"]["id"] == u.id
        assert resp.headers.get("set-cookie", "").lower().startswith("access_token=")

    def test_login_by_email(self, client, db):
        u = _make_user(db, "login")
        resp = _login(client, u.email)
        assert resp.status_code == 200
        assert resp.json()["user"]["id"] == u.id

    def test_login_wrong_password_401_no_cookie(self, client, db):
        u = _make_user(db, "login")
        resp = _login(client, u.username, password="totally-wrong")
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Invalid credentials"
        assert resp.headers.get("set-cookie") is None

    def test_login_unknown_identifier_401(self, client):
        resp = _login(client, f"ghost-{uuid.uuid4().hex[:8]}")
        assert resp.status_code == 401
        assert resp.headers.get("set-cookie") is None

    def test_login_google_only_account_401(self, client, db):
        """A Google-linked account without a local password cannot log in."""
        u = _make_user(db, "gonly", with_password=None)
        resp = _login(client, u.username)
        assert resp.status_code == 401


class TestPasswordLengthLimit:
    """bcrypt 5.x hard limit: 72 UTF-8 bytes (issue #85)."""

    def test_register_73_byte_password_422_no_user_no_cookie(self, client, db):
        username = _unique("oversize")
        email = f"{_unique('oversize')}@example.com"
        password = "a" * 73
        resp = client.post(
            "/api/auth/register",
            json={"username": username, "email": email, "password": password},
        )
        assert resp.status_code == 422
        assert "72" in resp.text
        assert resp.headers.get("set-cookie") is None
        assert db.query(User).filter(User.username == username).first() is None

    def test_exact_72_byte_password_registers_and_logs_in(self, client, db):
        username = _unique("bound")
        email = f"{_unique('bound')}@example.com"
        password = "a" * 72
        resp = client.post(
            "/api/auth/register",
            json={"username": username, "email": email, "password": password},
        )
        assert resp.status_code == 200

        assert _login(client, username, password=password).status_code == 200

        # 72 bytes + extra suffix must NOT authenticate (no silent truncation)
        extra = _login(client, username, password=password + "x")
        assert extra.status_code == 401
        assert extra.json()["detail"] == "Invalid credentials"
        assert extra.headers.get("set-cookie") is None

    def test_register_multibyte_password_over_72_bytes_422(self, client, db):
        username = _unique("multi")
        email = f"{_unique('multi')}@example.com"
        password = "\u0105" * 40  # 40 chars but 80 UTF-8 bytes
        assert len(password) == 40
        assert len(password.encode("utf-8")) == 80
        resp = client.post(
            "/api/auth/register",
            json={"username": username, "email": email, "password": password},
        )
        assert resp.status_code == 422
        assert "72" in resp.text
        assert resp.headers.get("set-cookie") is None
        assert db.query(User).filter(User.username == username).first() is None

    def test_login_73_byte_password_401_not_500_short_account(self, client, db):
        u = _make_user(db, "shortpw")
        resp = _login(client, u.username, password="b" * 73)
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Invalid credentials"
        assert resp.headers.get("set-cookie") is None

    def test_login_73_byte_password_401_not_500_72_byte_account(self, client, db):
        u = _make_user(db, "longpw", with_password="c" * 72)
        resp = _login(client, u.username, password="c" * 73)
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Invalid credentials"
        assert resp.headers.get("set-cookie") is None

    def test_hash_password_guard_rejects_over_72_bytes(self):
        # Defense-in-depth guard never reached via the API (RegisterRequest
        # validates first), pinned directly here.
        with pytest.raises(ValueError, match="72"):
            auth_routes._hash_password("a" * 73)


class TestGoogleLogin:
    def test_google_not_configured_503(self, client, monkeypatch):
        monkeypatch.setattr(settings, "google_client_id", "")
        resp = client.post("/api/auth/google", json={"idToken": "whatever"})
        assert resp.status_code == 503
        assert "not configured" in resp.json()["detail"]

    def test_google_new_user_created_and_cookie_set(self, client, db, monkeypatch):
        monkeypatch.setattr(settings, "google_client_id", "test-client-id")
        _mock_google_verify(
            monkeypatch,
            {"sub": "gid-new-1", "email": f"{_unique('guser')}@example.com"},
        )
        resp = client.post("/api/auth/google", json={"idToken": "token-1"})
        assert resp.status_code == 200

        body = resp.json()
        assert body["user"]["hasGoogle"] is True
        row = db.query(User).filter(User.id == body["user"]["id"]).first()
        assert row is not None
        assert row.google_id == "gid-new-1"
        assert row.email.endswith("@example.com")
        assert resp.headers.get("set-cookie", "").lower().startswith("access_token=")

    def test_google_username_sanitized_from_email(self, client, db, monkeypatch):
        monkeypatch.setattr(settings, "google_client_id", "test-client-id")
        suffix = uuid.uuid4().hex[:8]
        _mock_google_verify(
            monkeypatch,
            {"sub": "gid-sanitize-1", "email": f"john{suffix}.doe+tag@example.com"},
        )
        resp = client.post("/api/auth/google", json={"idToken": "token-1"})
        assert resp.status_code == 200
        username = resp.json()["user"]["username"]
        assert username.isalnum()  # dots/plus stripped by _generate_username
        assert username.startswith("john")

    def test_google_repeat_login_returns_same_user(self, client, db, monkeypatch):
        monkeypatch.setattr(settings, "google_client_id", "test-client-id")
        email = f"{_unique('rep')}@example.com"
        _mock_google_verify(monkeypatch, {"sub": "gid-repeat-1", "email": email})
        first = client.post("/api/auth/google", json={"idToken": "token-1"})
        assert first.status_code == 200
        second = client.post("/api/auth/google", json={"idToken": "token-1"})
        assert second.status_code == 200
        assert second.json()["user"]["id"] == first.json()["user"]["id"]
        gid_rows = db.query(User).filter(User.google_id == "gid-repeat-1").all()
        assert len(gid_rows) == 1

    def test_google_links_existing_local_account_by_email(self, client, db, monkeypatch):
        monkeypatch.setattr(settings, "google_client_id", "test-client-id")
        u = _make_user(db, "link")
        _mock_google_verify(monkeypatch, {"sub": "gid-link-1", "email": u.email})
        resp = client.post("/api/auth/google", json={"idToken": "token-1"})
        assert resp.status_code == 200

        body = resp.json()
        assert body["user"]["id"] == u.id  # SAME account, not a new row
        assert body["user"]["hasGoogle"] is True
        db.refresh(u)
        assert u.google_id == "gid-link-1"
        # Linking must not destroy the local credential
        assert _login(client, u.username).status_code == 200

    def test_google_invalid_token_401_no_user(self, client, db, monkeypatch):
        monkeypatch.setattr(settings, "google_client_id", "test-client-id")
        _mock_google_verify(monkeypatch, {}, error=ValueError("bad token"))
        resp = client.post("/api/auth/google", json={"idToken": "forged"})
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Invalid Google token"
        assert resp.headers.get("set-cookie") is None

    def test_google_emailless_token_401_no_user_no_cookie(
        self, client, db, monkeypatch
    ):
        """Issue #89: an ID token with no email claim is rejected before any
        DB access — 401, no user row, no auth cookie."""
        monkeypatch.setattr(settings, "google_client_id", "test-client-id")
        before = db.query(User).count()
        _mock_google_verify(monkeypatch, {"sub": "gid-noemail-1"})
        resp = client.post("/api/auth/google", json={"idToken": "token-1"})
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Google account has no email"
        assert resp.headers.get("set-cookie") is None
        assert db.query(User).count() == before
        assert (
            db.query(User).filter(User.google_id == "gid-noemail-1").first() is None
        )

    def test_google_emailless_tokens_two_subs_both_401_no_500(
        self, client, db, monkeypatch
    ):
        """Pins the former UNIQUE("") IntegrityError: two different google subs
        with a missing / empty / blank email claim must both get 401, never
        500, and create no user row."""
        monkeypatch.setattr(settings, "google_client_id", "test-client-id")
        before = db.query(User).count()
        cases = (
            ("gid-noemail-a", {"sub": "gid-noemail-a"}),
            ("gid-noemail-b", {"sub": "gid-noemail-b", "email": ""}),
            ("gid-noemail-c", {"sub": "gid-noemail-c", "email": "   "}),
        )
        for sub, claims in cases:
            _mock_google_verify(monkeypatch, claims)
            resp = client.post("/api/auth/google", json={"idToken": "token-1"})
            assert resp.status_code == 401
            assert resp.json()["detail"] == "Google account has no email"
            assert resp.headers.get("set-cookie") is None
            assert db.query(User).filter(User.google_id == sub).first() is None
        assert db.query(User).count() == before
        assert db.query(User).filter(User.email == "").first() is None


class TestLogout:
    def test_logout_clears_both_cookies(self, client):
        resp = client.post("/api/auth/logout")
        assert resp.status_code == 200
        assert resp.json() == {"detail": "Logged out"}
        header = resp.headers.get("set-cookie", "").lower()
        assert "access_token=" in header
        assert "refresh_token=" in header  # legacy cleanup, deliberate
        assert "max-age=0" in header

    def test_full_cookie_flow_register_me_logout_me(self, client):
        """The cookie the endpoint sets actually authenticates, and logout
        ends the session (client cookie jar carries it end to end)."""
        username, email = _unique("flow"), f"{_unique('flow')}@example.com"
        assert _register(client, username, email).status_code == 200

        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["user"]["username"] == username

        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/auth/me").status_code == 401


class TestMe:
    def test_me_unauthenticated_401(self, client):
        resp = client.get("/api/auth/me")
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Not authenticated"

    def test_me_with_valid_cookie_200(self, client, user):
        u, token = user
        resp = client.get("/api/auth/me", cookies=auth_cookie(token))
        assert resp.status_code == 200
        assert resp.json()["user"]["id"] == u.id
        assert resp.json()["user"]["username"] == u.username

    def test_me_garbage_token_401(self, client):
        resp = client.get("/api/auth/me", cookies=auth_cookie("not-a-jwt"))
        assert resp.status_code == 401

    def test_me_expired_token_401(self, client, user):
        u, _ = user
        expired = _craft_token(
            {"sub": u.id, "exp": datetime.now(UTC) - timedelta(days=1), "type": "access"},
            settings.jwt_secret,
        )
        resp = client.get("/api/auth/me", cookies=auth_cookie(expired))
        assert resp.status_code == 401

    def test_me_wrong_secret_token_401(self, client, user):
        u, _ = user
        forged = _craft_token(
            {"sub": u.id, "exp": datetime.now(UTC) + timedelta(days=1), "type": "access"},
            "attacker-secret",
        )
        resp = client.get("/api/auth/me", cookies=auth_cookie(forged))
        assert resp.status_code == 401

    def test_me_wrong_type_token_401(self, client, user):
        """A validly signed token with type != access must not authenticate
        (only access tokens are accepted by the dependency)."""
        u, _ = user
        token = _craft_token(
            {"sub": u.id, "exp": datetime.now(UTC) + timedelta(days=1), "type": "refresh"},
            settings.jwt_secret,
        )
        resp = client.get("/api/auth/me", cookies=auth_cookie(token))
        assert resp.status_code == 401

    def test_me_alg_none_token_401(self, client, user):
        """alg=none confusion: unsigned token must be rejected."""
        u, _ = user
        token = _alg_none_token(
            {"sub": u.id, "exp": int(time.time()) + 86400, "type": "access"}
        )
        resp = client.get("/api/auth/me", cookies=auth_cookie(token))
        assert resp.status_code == 401

    def test_me_token_for_unknown_user_401(self, client):
        """A signed token naming a nonexistent user id resolves to None."""
        token = create_access_token(str(uuid.uuid4()))
        resp = client.get("/api/auth/me", cookies=auth_cookie(token))
        assert resp.status_code == 401


class TestCookieAttributes:
    def test_cookie_max_age_matches_7_day_lifetime(self, client, monkeypatch):
        monkeypatch.setattr(settings, "auth_token_expire_days", 7)
        resp = _register(client, _unique("cookie"), f"{_unique('cookie')}@example.com")
        header = resp.headers.get("set-cookie", "").lower()
        assert "max-age=604800" in header  # 7 * 86400

    def test_cookie_max_age_uses_the_shipped_default(self, client):
        """Unpatched guard: the tests above only pin the days * 86400 math,
        so a src/config.py default change (7 -> anything else) must fail
        HERE, on the shipped setting itself."""
        assert settings.auth_token_expire_days == 7
        resp = _register(client, _unique("cookie"), f"{_unique('cookie')}@example.com")
        header = resp.headers.get("set-cookie", "").lower()
        assert f"max-age={settings.auth_token_expire_days * 86400}" in header

    def test_cookie_not_secure_over_plain_http(self, client):
        resp = _register(client, _unique("cookie"), f"{_unique('cookie')}@example.com")
        header = resp.headers.get("set-cookie", "").lower()
        assert "httponly" in header  # sanity: reading the right header
        assert "secure" not in header

    def test_cookie_secure_via_forwarded_proto_https(self, client, monkeypatch):
        """Production sits behind a proxy: X-Forwarded-Proto: https must
        flip the Secure flag on (tech-stack: "Secure auto-detected")."""
        monkeypatch.setattr(settings, "auth_token_expire_days", 7)
        resp = _register(
            client,
            _unique("cookie"),
            f"{_unique('cookie')}@example.com",
            headers={"X-Forwarded-Proto": "https"},
        )
        header = resp.headers.get("set-cookie", "").lower()
        assert "httponly" in header
        assert "secure" in header

    def test_login_and_google_cookies_share_attributes(self, client, monkeypatch):
        monkeypatch.setattr(settings, "auth_token_expire_days", 7)
        monkeypatch.setattr(settings, "google_client_id", "test-client-id")
        _mock_google_verify(
            monkeypatch,
            {"sub": "gid-cookie-1", "email": f"{_unique('ck')}@example.com"},
        )
        for resp in (
            _register(client, _unique("cookie"), f"{_unique('cookie')}@example.com"),
            client.post("/api/auth/google", json={"idToken": "token-1"}),
        ):
            header = resp.headers.get("set-cookie", "").lower()
            assert "httponly" in header
            assert "samesite=lax" in header


class TestJwtModule:
    def test_round_trip(self):
        token = create_access_token("user-123")
        payload = decode_token(token)
        assert payload is not None
        assert payload["sub"] == "user-123"
        assert payload["type"] == "access"
        assert payload["exp"] > datetime.now(UTC).timestamp()

    def test_expired_token_returns_none(self):
        token = _craft_token(
            {"sub": "u", "exp": datetime.now(UTC) - timedelta(seconds=1), "type": "access"},
            settings.jwt_secret,
        )
        assert decode_token(token) is None

    def test_garbage_token_returns_none(self):
        assert decode_token("garbage") is None
        assert decode_token("") is None

    def test_wrong_secret_returns_none(self):
        token = _craft_token(
            {"sub": "u", "exp": datetime.now(UTC) + timedelta(days=1), "type": "access"},
            "not-the-secret",
        )
        assert decode_token(token) is None

    def test_alg_none_token_returns_none(self):
        token = _alg_none_token(
            {"sub": "u", "exp": int(time.time()) + 86400, "type": "access"}
        )
        assert decode_token(token) is None


class TestUsersMeSessions:
    def test_unauthenticated_401(self, client):
        assert client.get("/api/users/me/sessions").status_code == 401

    def test_owner_scoped_listing(self, client, user, db):
        u, token = user
        mine = [_make_session_row(db, u.id) for _ in range(2)]
        other = _make_user(db, "other")
        _make_session_row(db, other.id)
        _make_anon_session_row(db)

        resp = client.get("/api/users/me/sessions", cookies=auth_cookie(token))
        assert resp.status_code == 200
        items = resp.json()
        assert {item["id"] for item in items} == {s.id for s in mine}
        assert all(item["filename"] == "mine.pcapng" for item in items)


# --- row helpers (fake on-disk paths; no PCAP fixture needed) ---------------


def _make_session_row(db, user_id: str) -> SessionModel:
    sid = _unique("sess")
    s = SessionModel(
        id=sid,
        user_id=user_id,
        filename="mine.pcapng",
        file_checksum="a" * 64,
        pcap_path=str(settings.pcap_dir / f"{sid}.pcapng"),
        topology_json_path=str(settings.topology_dir / f"{sid}.json"),
    )
    db.add(s)
    db.commit()
    return s


def _make_anon_session_row(db) -> SessionModel:
    sid = _unique("anon")
    s = SessionModel(
        id=sid,
        cookie_id=f"anon-cookie-{uuid.uuid4().hex[:8]}",
        filename="anon.pcapng",
        file_checksum="b" * 64,
        pcap_path=str(settings.pcap_dir / f"{sid}.pcapng"),
        topology_json_path=str(settings.topology_dir / f"{sid}.json"),
    )
    db.add(s)
    db.commit()
    return s
