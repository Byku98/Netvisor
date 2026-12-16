"""Unit tests for the ASGI -> WSGI bridge (prod Passenger deployment path).

src/wsgi_bridge.py runs the FastAPI app under LiteSpeed/lswsgi via
passenger_wsgi.py — previously ZERO test coverage, yet it carries a
prod-critical normalization: WSGI environ HTTP_* headers must map to
lowercase dashed ASGI header names (the 2026-10-19 fix: without the
prefix strip, cookie auth silently 401'd on prod).

No network, no real ASGI server: the bridge is driven with a minimal
async ASGI application and a plain WSGI environ dict.
"""

import io
import json

from src.wsgi_bridge import asgi_to_wsgi


class _PartialReader:
    """A wsgi.input stand-in that returns SHORTER reads than requested —
    lswsgi's documented behavior the chunked body read must survive."""

    def __init__(self, data: bytes, max_chunk: int = 3):
        self._buf = io.BytesIO(data)
        self._max_chunk = max_chunk

    def read(self, size: int) -> bytes:
        return self._buf.read(min(size, self._max_chunk))


def _environ(
    method: str = "GET",
    path: str = "/api/sessions",
    body: bytes = b"",
    extra: dict | None = None,
    input_stream=None,
) -> dict:
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "SERVER_NAME": "netvisor.test",
        "SERVER_PORT": "443",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "wsgi.url_scheme": "https",
        "wsgi.input": input_stream if input_stream is not None else io.BytesIO(body),
        "QUERY_STRING": "a=1",
        "REMOTE_ADDR": "127.0.0.1",
        "REMOTE_PORT": "51000",
    }
    if body:
        environ["CONTENT_LENGTH"] = str(len(body))
    if extra:
        environ.update(extra)
    return environ


def _echo_app():
    """A minimal ASGI app that reads the request body and echoes the
    scope details the bridge is responsible for building."""

    async def app(scope, receive, send):
        body = b""
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break
        headers = {
            key.decode("latin-1"): value.decode("latin-1")
            for key, value in scope["headers"]
        }
        payload = json.dumps(
            {
                "method": scope["method"],
                "path": scope["path"],
                "query": scope["query_string"].decode("ascii"),
                "headers": headers,
                "body": body.decode("utf-8"),
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 201,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": payload})

    return app


def _call(application, environ):
    captured = {}

    def start_response(status, headers):
        captured["status"] = status
        captured["headers"] = headers

    chunks = application(environ, start_response)
    return captured["status"], captured["headers"], b"".join(chunks)


def _header(headers, name: str) -> str:
    return dict(headers)[name]


class TestAsgiToWsgi:
    def test_request_scope_headers_and_body_roundtrip(self):
        """The prod-critical environ -> scope mapping: HTTP_* headers lose
        their prefix and normalize to lowercase dashed ASGI names (the
        2026-10-19 cookie-auth fix), the body is read from wsgi.input,
        and method/path/query land in the scope."""
        app = asgi_to_wsgi(_echo_app())
        body = b'{"hello": "world"}'
        status, headers, resp_body = _call(
            app,
            _environ(
                method="post",  # uppercased into the scope
                path="/api/sessions",
                body=body,
                extra={
                    "HTTP_COOKIE": "access_token=tok-123",
                    "HTTP_X_REQUEST_ID": "req-9",
                    "CONTENT_TYPE": "application/json",
                },
            ),
        )
        assert status == "201 Created"
        echoed = json.loads(resp_body)
        assert echoed["method"] == "POST"
        assert echoed["path"] == "/api/sessions"
        assert echoed["query"] == "a=1"
        # The bug fix pinned: NOT "http_cookie", and dashes not underscores.
        assert echoed["headers"]["cookie"] == "access_token=tok-123"
        assert echoed["headers"]["x-request-id"] == "req-9"
        assert echoed["headers"]["content-type"] == "application/json"
        assert echoed["body"] == body.decode("utf-8")
        # The bridge ensures a content-length so lswsgi cannot buffer forever.
        assert _header(headers, "Content-Length") == str(len(resp_body))
        assert _header(headers, "content-type") == "application/json"

    def test_body_short_reads_are_looped_until_complete(self):
        """lswsgi returns partial reads from a single read() call — the
        chunked read loop must keep pulling until CONTENT_LENGTH bytes
        arrived (a single-read implementation would truncate the body)."""
        app = asgi_to_wsgi(_echo_app())
        body = b"0123456789"  # 10 bytes via 3-byte reads
        status, _headers, resp_body = _call(
            app,
            _environ(
                method="POST",
                body=body,
                input_stream=_PartialReader(body, max_chunk=3),
            ),
        )
        assert status == "201 Created"
        assert json.loads(resp_body)["body"] == body.decode("utf-8")

    def test_invalid_content_length_is_treated_as_zero(self):
        app = asgi_to_wsgi(_echo_app())
        status, _headers, resp_body = _call(
            app,
            _environ(method="POST", extra={"CONTENT_LENGTH": "not-a-number"}),
        )
        assert status == "201 Created"
        assert json.loads(resp_body)["body"] == ""

    def test_app_crash_returns_bridge_500(self):
        async def crashing_app(scope, receive, send):
            raise RuntimeError("boom")

        app = asgi_to_wsgi(crashing_app)
        status, headers, resp_body = _call(app, _environ())
        assert status == "500 Internal Server Error"
        assert resp_body == b"Internal Server Error (bridge)"
        assert _header(headers, "Content-Length") == str(len(resp_body))

    def test_app_without_response_start_returns_bridge_500(self):
        async def silent_app(scope, receive, send):
            await receive()  # consume the body, then never respond

        app = asgi_to_wsgi(silent_app)
        status, _headers, resp_body = _call(app, _environ())
        assert status == "500 Internal Server Error"
        assert resp_body == b"Internal Server Error (bridge: no response start)"

    def test_streaming_response_body_chunks_are_concatenated(self):
        async def streaming_app(scope, receive, send):
            await receive()
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/plain")],
                }
            )
            await send({"type": "http.response.body", "body": b"chunk-1", "more_body": True})
            await send({"type": "http.response.body", "body": b"chunk-2"})

        app = asgi_to_wsgi(streaming_app)
        status, _headers, resp_body = _call(app, _environ())
        assert status == "200 OK"
        assert resp_body == b"chunk-1chunk-2"
