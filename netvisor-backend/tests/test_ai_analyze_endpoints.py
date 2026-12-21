"""One-click analyze + explain endpoints (issue #45).

Fixture-free: the capture is a deterministic synthetic PCAP generated at
runtime with scapy (test data is never committed). The LLM layer is
mocked exactly like test_ai_endpoints.py (no network calls).

Engine parity (hard rule): the analyze endpoints consume the packet
engine for their focus-scoped samples and the explain endpoint consumes
it for the dissection — the happy paths run against BOTH engines via
the NETVISOR_PACKET_SOURCE env switch, and the scapy explain path is
exercised on every frame of the capture (scapy fallback must never 500).
"""

import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from scapy.all import ARP, DNS, DNSQR, IP, TCP, UDP, Ether, wrpcap

from src.config import settings
from src.db.models import AiChat, AiChatMessage, AiUsage
from src.db.models import Session as SessionModel
from src.services.llm import key_resolution
from src.services.tshark import check_tshark_available
from tests.conftest import auth_cookie

_TSHARK_AVAILABLE = check_tshark_available()

# ── deterministic synthetic capture (13 frames) ─────────────────────────
#
# frames 1-2   ARP request + reply                       (10.0.0.5 <-> 192.168.1.1)
# frames 3-4   DNS query + response                      (UDP 53)
# frames 5-10  TCP stream 0: 10.0.0.5:51000 <-> 93.184.216.34:443
#              SYN, SYN-ACK, ACK, GET payload, 200 payload, FIN
# frames 11-13 TCP stream 1: 10.0.0.5:51001 <-> 192.168.1.1:80
#              SYN, SYN-ACK, RST (rejected connection)
#
# Both engines number these streams 0 and 1 (first appearance) — the
# agreement the parity harness pins.

_BASE_TS = Decimal("1700000000.0")

_GET = (
    b"GET / HTTP/1.1\r\n"
    b"Host: parity-host.example\r\n"
    b"User-Agent: NetVisorSynthetic/1.0\r\n\r\n"
)
_RESP = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi"

DNS_Q = DNS(rd=1, qd=DNSQR(qname=b"parity-host.example"))


def _t(k: int) -> float:
    """Timestamp of frame k (1-based), exact via Decimal (parity style)."""
    return float(_BASE_TS + Decimal("0.1") * (k - 1))


def _build_frames():
    def tcp(sport, dport, flags, src="10.0.0.5", dst="93.184.216.34", payload=b""):
        pkt = Ether() / IP(src=src, dst=dst) / TCP(
            sport=sport, dport=dport, flags=flags, seq=1000, ack=1001
        )
        if payload:
            pkt = pkt / payload
        return pkt

    frames = [
        # 1-2: ARP
        Ether() / ARP(op=1, psrc="10.0.0.5", pdst="192.168.1.1",
                      hwsrc="aa:bb:cc:dd:ee:01"),
        Ether() / ARP(op=2, psrc="192.168.1.1", pdst="10.0.0.5",
                      hwsrc="aa:bb:cc:dd:ee:02"),
        # 3-4: DNS
        Ether() / IP(src="10.0.0.5", dst="192.168.1.1") / UDP(sport=40000, dport=53) / DNS_Q,
        Ether() / IP(src="192.168.1.1", dst="10.0.0.5") / UDP(sport=53, dport=40000)
        / DNS(rd=1, qr=1, qd=DNSQR(qname=b"parity-host.example")),
        # 5-10: stream 0 (443)
        tcp(51000, 443, "S"),
        tcp(443, 51000, "SA", src="93.184.216.34", dst="10.0.0.5"),
        tcp(51000, 443, "A"),
        tcp(51000, 443, "PA", payload=_GET),
        tcp(443, 51000, "PA", src="93.184.216.34", dst="10.0.0.5", payload=_RESP),
        tcp(51000, 443, "FA"),
        # 11-13: stream 1 (80, rejected)
        tcp(51001, 80, "S", dst="192.168.1.1"),
        tcp(80, 51001, "SA", src="192.168.1.1", dst="10.0.0.5"),
        tcp(51001, 80, "R", dst="192.168.1.1"),
    ]
    return frames


def _write_pcap(path: Path) -> None:
    wrpcap(str(path), _build_frames())


# ── fixtures ─────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def clean_llm_settings(monkeypatch):
    """No enterprise key by default; AI enabled, personal keys allowed."""
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "llm_allow_personal_keys", True)
    monkeypatch.setattr(settings, "llm_enabled", True)
    monkeypatch.setattr(settings, "llm_rate_limit_15min", 20)
    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "llm_base_url", "")
    monkeypatch.setattr(settings, "llm_model", "")


@pytest.fixture()
def mock_adapter(monkeypatch):
    """Patch call_provider to a canned success; captures the calls."""
    captured = {}

    def fake_call(resolved, messages):
        captured["resolved"] = resolved
        captured["messages"] = messages
        return {"text": "**Briefing**", "prompt_tokens": 100, "completion_tokens": 20}

    monkeypatch.setattr(key_resolution, "call_provider", fake_call)
    return captured


def user_content(captured: dict) -> str:
    """The single user message of the captured call."""
    return [m for m in captured["messages"] if m["role"] == "user"][0]["content"]


@pytest.fixture()
def synthetic_session(db, user, tmp_path):
    """Session row + runtime-generated synthetic PCAP + topology JSON."""
    from src.services.parser import parse_pcap
    from src.services.topology import build_topology

    u, _ = user
    session_id = f"test-analyze-{uuid.uuid4().hex[:8]}"
    pcap_path = tmp_path / f"{session_id}.pcap"
    _write_pcap(pcap_path)

    packets = parse_pcap(pcap_path)
    topo = build_topology(packets, session_id)
    s = SessionModel(
        id=session_id,
        user_id=u.id,
        filename="synthetic.pcap",
        pcap_path=str(pcap_path),
        topology_json_path=str(settings.topology_dir / f"{session_id}.json"),
        total_packets=topo.stats.totalPackets,
        total_bytes=topo.stats.totalBytes,
        unique_hosts=topo.stats.uniqueHosts,
        duration_sec=topo.stats.duration,
    )
    db.add(s)
    db.commit()
    return s, pcap_path


def _post(client, url, token=None, body=None):
    cookies = auth_cookie(token) if token else None
    if body is None:
        return client.post(url, cookies=cookies)
    return client.post(url, json=body, cookies=cookies)


def _with_engine(monkeypatch, mode):
    monkeypatch.setenv("NETVISOR_PACKET_SOURCE", mode)


# ── session analyze ──────────────────────────────────────────────────────


class TestAnalyzeSession:
    def test_happy_path(
        self, client, user, synthetic_session, mock_adapter, monkeypatch, db
    ):
        u, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        resp = _post(client, f"/api/sessions/{session.id}/analyze", token)
        assert resp.status_code == 200
        data = resp.json()
        assert data["answer_md"] == "**Briefing**"
        assert data["insights"] is None
        assert data["usage"] == {"prompt_tokens": 100, "completion_tokens": 20}
        assert data["rate_limit"] == {"limit": 20, "remaining": 19}
        # issue #99: a chat is auto-created and the usage row is tagged
        chat = db.get(AiChat, data["chat_id"])
        assert chat is not None
        assert chat.user_id == u.id
        assert chat.session_id == session.id
        assert chat.title == "Analyze captured traffic"
        rows = db.query(AiUsage).filter(AiUsage.user_id == u.id).all()
        assert len(rows) == 1
        assert rows[0].tokens == 120
        assert rows[0].chat_id == chat.id

    def test_task_line_and_context(
        self, client, user, synthetic_session, mock_adapter, monkeypatch
    ):
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        resp = _post(client, f"/api/sessions/{session.id}/analyze", token)
        assert resp.status_code == 200
        content = user_content(mock_adapter)
        assert "Analyze the WHOLE capture" in content
        assert "Capture context:" in content
        # Filter-intent vocabulary injected (Insight machinery shared with /ask)
        assert "Filter-intent vocabulary" in content
        assert "## Packet sample" in content
        assert "## Hosts" in content

    def test_insight_block_extracted(self, client, user, synthetic_session, monkeypatch):
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        text = (
            "**Findings**\n\n```json\n"
            '{"highlight": {"nodes": ["10.0.0.5"]}, "filter_intents": '
            '[{"type": "ip", "side": "src", "value": "10.0.0.5"}]}\n'
            "```"
        )

        def fake(resolved, messages):
            return {"text": text, "prompt_tokens": 10, "completion_tokens": 5}

        monkeypatch.setattr(key_resolution, "call_provider", fake)
        resp = _post(client, f"/api/sessions/{session.id}/analyze", token)
        assert resp.status_code == 200
        data = resp.json()
        assert data["answer_md"] == "**Findings**"  # fenced block stripped
        assert data["insights"]["highlight"]["nodes"] == ["10.0.0.5"]
        assert data["insights"]["filter_intents"] == [
            {"type": "ip", "side": "src", "value": "10.0.0.5"}
        ]

    def test_truncated_insight_block_stripped(self, client, user, synthetic_session, monkeypatch):
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        text = (
            "**Findings**\n\n```json\n"
            '{"highlight": {"nodes": ["10.0.0.5"], "filter_inten'
        )

        def fake(resolved, messages):
            return {"text": text, "prompt_tokens": 10, "completion_tokens": 5}

        monkeypatch.setattr(key_resolution, "call_provider", fake)
        resp = _post(client, f"/api/sessions/{session.id}/analyze", token)
        assert resp.status_code == 200
        data = resp.json()
        assert data["answer_md"] == "**Findings**"
        assert data["insights"] is None

    def test_unauthenticated_401(self, client, synthetic_session):
        session, _ = synthetic_session
        resp = _post(client, f"/api/sessions/{session.id}/analyze")
        assert resp.status_code == 401

    def test_unknown_session_404(self, client, user):
        _, token = user
        resp = _post(client, "/api/sessions/nope/analyze", token)
        assert resp.status_code == 404

    def test_no_key_403(self, client, user, synthetic_session):
        _, token = user
        session, _ = synthetic_session
        resp = _post(client, f"/api/sessions/{session.id}/analyze", token)
        assert resp.status_code == 403

    def test_no_capture_content_400(
        self, client, user, synthetic_session, mock_adapter, monkeypatch, db
    ):
        _, token = user
        session, _pcap_path = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        # PCAP on disk but the session claims zero packets -> content gate
        session.total_packets = 0
        db.commit()
        resp = _post(client, f"/api/sessions/{session.id}/analyze", token)
        assert resp.status_code == 400
        assert "No capture content" in resp.json()["detail"]

    def test_rate_limited_429(self, client, user, synthetic_session, mock_adapter, monkeypatch, db):
        u, token = user
        session, _ = synthetic_session
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        monkeypatch.setattr(settings, "llm_rate_limit_15min", 1)
        db.add(AiUsage(user_id=u.id, tokens=1))
        db.commit()
        resp = _post(client, f"/api/sessions/{session.id}/analyze", token)
        assert resp.status_code == 429
        assert resp.headers.get("retry-after")

    def test_provider_error_502(self, client, user, synthetic_session, monkeypatch):
        from fastapi import HTTPException

        _, token = user
        session, _ = synthetic_session
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        def boom(resolved, messages):
            raise HTTPException(status_code=502, detail="Provider returned HTTP 500")

        monkeypatch.setattr(key_resolution, "call_provider", boom)
        resp = _post(client, f"/api/sessions/{session.id}/analyze", token)
        assert resp.status_code == 502


# ── stream analyze ───────────────────────────────────────────────────────


class TestAnalyzeStream:
    def test_happy_path_scoped_sample(
        self, client, user, synthetic_session, mock_adapter, monkeypatch
    ):
        """The packet sample is scoped to the stream (parity: the filter
        runs through the same engine on both sides)."""
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        resp = _post(client, f"/api/sessions/{session.id}/streams/0/analyze", token)
        assert resp.status_code == 200
        content = user_content(mock_adapter)
        assert "Analyze TCP stream 0 specifically" in content
        # Stream 0 owns frames 5-10 only: scoped sample excludes other frames.
        assert "#5" in content
        assert "#11" not in content  # stream 1 frame
        assert "#3" not in content  # DNS frame

    @pytest.mark.parametrize("mode", ["tshark", "scapy"])
    def test_engine_parity(self, client, user, synthetic_session, mock_adapter, monkeypatch, mode):
        if mode == "tshark" and not _TSHARK_AVAILABLE:
            pytest.skip("tshark not available")
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, mode)
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        resp = _post(client, f"/api/sessions/{session.id}/streams/0/analyze", token)
        assert resp.status_code == 200
        assert user_content(mock_adapter).count("stream=0") >= 1  # rows from stream 0

    def test_unknown_stream_404(self, client, user, synthetic_session, mock_adapter, monkeypatch):
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        resp = _post(client, f"/api/sessions/{session.id}/streams/99/analyze", token)
        assert resp.status_code == 404
        assert "Stream 99 not found" in resp.json()["detail"]

    def test_unauthenticated_401(self, client, synthetic_session):
        session, _ = synthetic_session
        resp = _post(client, f"/api/sessions/{session.id}/streams/0/analyze")
        assert resp.status_code == 401

    def test_no_key_403(self, client, user, synthetic_session):
        _, token = user
        session, _ = synthetic_session
        resp = _post(client, f"/api/sessions/{session.id}/streams/0/analyze", token)
        assert resp.status_code == 403


# ── node analyze ─────────────────────────────────────────────────────────


class TestAnalyzeNode:
    def test_happy_path_scoped_sample(
        self, client, user, synthetic_session, mock_adapter, monkeypatch
    ):
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        resp = _post(
            client, f"/api/sessions/{session.id}/nodes/93.184.216.34/analyze", token
        )
        assert resp.status_code == 200
        content = user_content(mock_adapter)
        assert "Analyze the node 93.184.216.34 specifically" in content
        # Scoped sample: only the node's own frames (5-10); summary is the canvas.
        assert "#5" in content
        assert "#11" not in content
        assert "192.168.1.1" in content  # canvas hosts remain visible

    def test_unknown_node_404(self, client, user, synthetic_session, mock_adapter, monkeypatch):
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        resp = _post(
            client, f"/api/sessions/{session.id}/nodes/203.0.113.9/analyze", token
        )
        assert resp.status_code == 404
        assert "Node 203.0.113.9 not found" in resp.json()["detail"]

    def test_unauthenticated_401(self, client, synthetic_session):
        session, _ = synthetic_session
        resp = _post(client, f"/api/sessions/{session.id}/nodes/10.0.0.5/analyze")
        assert resp.status_code == 401


# ── analyze appended to chat (issue #99) ─────────────────────────────────


def _other_user(db):
    from src.auth.jwt import create_access_token
    from src.db.models import User as UserModel

    suffix = uuid.uuid4().hex[:8]
    other = UserModel(
        username=f"other-{suffix}", email=f"other-{suffix}@example.com"
    )
    db.add(other)
    db.commit()
    return other, create_access_token(other.id)


def _chat_rows(db, chat_id):
    return (
        db.query(AiChatMessage)
        .filter(AiChatMessage.chat_id == chat_id)
        .order_by(AiChatMessage.created_at.asc(), AiChatMessage.id.asc())
        .all()
    )


class TestAnalyzeChatPersistence:
    def _new_chat(self, db, user_id, session_id, title="existing"):
        chat = AiChat(user_id=user_id, session_id=session_id, title=title)
        db.add(chat)
        db.commit()
        return chat

    @pytest.mark.parametrize(
        "path, user_line, title",
        [
            ("", "Analyze captured traffic", "Analyze captured traffic"),
            ("streams/0/analyze", "Analyze stream 0", "Analyze stream 0"),
            (
                "nodes/93.184.216.34/analyze",
                "Analyze node 93.184.216.34",
                "Analyze node 93.184.216.34",
            ),
        ],
    )
    def test_without_chat_id_creates_chat_with_two_messages(
        self, client, user, synthetic_session, mock_adapter, monkeypatch, db,
        path, user_line, title,
    ):
        u, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        url = f"/api/sessions/{session.id}/analyze" if not path else (
            f"/api/sessions/{session.id}/{path}"
        )

        resp = _post(client, url, token)
        assert resp.status_code == 200
        data = resp.json()
        chat_id = data["chat_id"]
        assert chat_id

        chat = db.get(AiChat, chat_id)
        assert chat is not None
        assert chat.user_id == u.id
        assert chat.session_id == session.id
        assert chat.title == title

        rows = _chat_rows(db, chat_id)
        assert [(r.role, r.content) for r in rows] == [
            ("user", user_line),
            ("assistant", "**Briefing**"),
        ]
        assert all(r.user_id == u.id and r.session_id == session.id for r in rows)

        usage = db.query(AiUsage).filter(AiUsage.user_id == u.id).all()
        assert len(usage) == 1
        assert usage[0].chat_id == chat_id

    def test_with_existing_chat_id_appends_in_order(
        self, client, user, synthetic_session, mock_adapter, monkeypatch, db
    ):
        from datetime import UTC, datetime, timedelta

        u, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        chat = self._new_chat(db, u.id, session.id, title="My chat")
        other_chat = self._new_chat(db, u.id, session.id, title="Other chat")
        base = datetime.now(UTC) - timedelta(minutes=5)
        db.add_all(
            [
                AiChatMessage(
                    user_id=u.id, session_id=session.id, chat_id=chat.id,
                    role="user", content="earlier question", created_at=base,
                ),
                AiChatMessage(
                    user_id=u.id, session_id=session.id, chat_id=chat.id,
                    role="assistant", content="earlier answer",
                    created_at=base + timedelta(seconds=1),
                ),
                AiChatMessage(
                    user_id=u.id, session_id=session.id, chat_id=other_chat.id,
                    role="user", content="untouched", created_at=base,
                ),
            ]
        )
        db.commit()

        resp = _post(
            client,
            f"/api/sessions/{session.id}/nodes/93.184.216.34/analyze",
            token,
            body={"chat_id": chat.id},
        )
        assert resp.status_code == 200
        assert resp.json()["chat_id"] == chat.id

        db.expire_all()
        assert db.get(AiChat, chat.id).title == "My chat"  # title kept
        rows = _chat_rows(db, chat.id)
        assert [(r.role, r.content) for r in rows] == [
            ("user", "earlier question"),
            ("assistant", "earlier answer"),
            ("user", "Analyze node 93.184.216.34"),
            ("assistant", "**Briefing**"),
        ]
        assert [r.content for r in _chat_rows(db, other_chat.id)] == ["untouched"]
        assert db.query(AiChat).filter(AiChat.session_id == session.id).count() == 2
        usage = db.query(AiUsage).filter(AiUsage.user_id == u.id).one()
        assert usage.chat_id == chat.id

    def test_stream_and_session_append_to_same_chat(
        self, client, user, synthetic_session, mock_adapter, monkeypatch, db
    ):
        u, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        first = _post(client, f"/api/sessions/{session.id}/analyze", token)
        assert first.status_code == 200
        chat_id = first.json()["chat_id"]

        second = _post(
            client,
            f"/api/sessions/{session.id}/streams/0/analyze",
            token,
            body={"chat_id": chat_id},
        )
        assert second.status_code == 200
        assert second.json()["chat_id"] == chat_id

        rows = _chat_rows(db, chat_id)
        assert [(r.role, r.content) for r in rows] == [
            ("user", "Analyze captured traffic"),
            ("assistant", "**Briefing**"),
            ("user", "Analyze stream 0"),
            ("assistant", "**Briefing**"),
        ]
        usage = (
            db.query(AiUsage)
            .filter(AiUsage.user_id == u.id)
            .order_by(AiUsage.id.asc())
            .all()
        )
        assert [r.chat_id for r in usage] == [chat_id, chat_id]

    def test_blank_chat_id_starts_new_chat(
        self, client, user, synthetic_session, mock_adapter, monkeypatch, db
    ):
        u, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        existing = self._new_chat(db, u.id, session.id)
        resp = _post(
            client,
            f"/api/sessions/{session.id}/analyze",
            token,
            body={"chat_id": "   "},
        )
        assert resp.status_code == 200
        assert resp.json()["chat_id"] != existing.id
        assert _chat_rows(db, existing.id) == []

    def test_foreign_chat_403_and_no_llm_call(
        self, client, user, synthetic_session, monkeypatch, db
    ):
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        other, _ = _other_user(db)
        foreign = self._new_chat(db, other.id, session.id, title="theirs")

        calls = []

        def fake(resolved, messages):
            calls.append(messages)
            return {"text": "should not run", "prompt_tokens": 1, "completion_tokens": 1}

        monkeypatch.setattr(key_resolution, "call_provider", fake)
        resp = _post(
            client,
            f"/api/sessions/{session.id}/analyze",
            token,
            body={"chat_id": foreign.id},
        )
        assert resp.status_code == 403
        assert calls == []
        assert _chat_rows(db, foreign.id) == []

    def test_chat_from_other_session_404(self, client, user, synthetic_session, monkeypatch, db):
        u, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        other_session = SessionModel(
            id=f"other-{uuid.uuid4().hex[:8]}",
            user_id=u.id,
            filename="other.pcapng",
            pcap_path="nonexistent.pcapng",
            topology_json_path="",
        )
        db.add(other_session)
        db.commit()
        chat = self._new_chat(db, u.id, other_session.id)
        resp = _post(
            client,
            f"/api/sessions/{session.id}/analyze",
            token,
            body={"chat_id": chat.id},
        )
        assert resp.status_code == 404

    def test_unknown_chat_404(self, client, user, synthetic_session, mock_adapter, monkeypatch):
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        resp = _post(
            client,
            f"/api/sessions/{session.id}/nodes/93.184.216.34/analyze",
            token,
            body={"chat_id": "nope"},
        )
        assert resp.status_code == 404

    def test_llm_failure_creates_no_chat(self, client, user, synthetic_session, monkeypatch, db):
        from fastapi import HTTPException

        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        def boom(resolved, messages):
            raise HTTPException(status_code=502, detail="Provider returned HTTP 500")

        monkeypatch.setattr(key_resolution, "call_provider", boom)
        resp = _post(client, f"/api/sessions/{session.id}/analyze", token)
        assert resp.status_code == 502
        assert db.query(AiChat).filter(AiChat.session_id == session.id).count() == 0
        assert (
            db.query(AiChatMessage)
            .filter(AiChatMessage.session_id == session.id)
            .count()
            == 0
        )
        assert db.query(AiUsage).filter(AiUsage.user_id == user[0].id).count() == 0

    def test_chat_list_and_export_include_analysis(
        self, client, user, synthetic_session, mock_adapter, monkeypatch, db
    ):
        u, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        resp = _post(
            client, f"/api/sessions/{session.id}/nodes/93.184.216.34/analyze", token
        )
        assert resp.status_code == 200
        chat_id = resp.json()["chat_id"]

        listing = client.get("/api/ai/chats", cookies=auth_cookie(token))
        assert listing.status_code == 200
        chats = listing.json()["chats"]
        mine = [c for c in chats if c["id"] == chat_id]
        assert len(mine) == 1
        assert mine[0]["title"] == "Analyze node 93.184.216.34"
        assert mine[0]["message_count"] == 2
        assert mine[0]["tokens"] == 120

        export = client.get(
            f"/api/ai/chats/{chat_id}/export", cookies=auth_cookie(token)
        )
        assert export.status_code == 200
        assert "# Analyze node 93.184.216.34" in export.text
        assert "Analyze node 93.184.216.34" in export.text
        assert "**Briefing**" in export.text


# ── explain packet ───────────────────────────────────────────────────────


class TestExplainPacket:
    @pytest.mark.parametrize("mode", ["tshark", "scapy"])
    def test_happy_path_engine_shape(
        self, client, user, synthetic_session, mock_adapter, monkeypatch, mode
    ):
        if mode == "tshark" and not _TSHARK_AVAILABLE:
            pytest.skip("tshark not available")
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, mode)
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")

        resp = _post(client, f"/api/sessions/{session.id}/packets/8/explain", token)
        assert resp.status_code == 200
        data = resp.json()
        assert data["packet_index"] == 8
        assert data["source"] == mode
        assert data["explanation_md"] == "**Briefing**"
        assert data["usage"] == {"prompt_tokens": 100, "completion_tokens": 20}
        content = user_content(mock_adapter)
        assert "protocol dissection" in content
        if mode == "tshark":
            # tshark -V raw text (stable marker across 3.x/4.x)
            assert "Transmission Control Protocol" in content
            assert "10.0.0.5" in content
        else:
            # scapy serialized layer tree
            assert "Layer: " in content

    def test_scapy_never_500_all_frames(
        self, client, user, synthetic_session, mock_adapter, monkeypatch
    ):
        """Hard rule: the scapy fallback explains EVERY frame cleanly."""
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        for index in range(1, 14):
            resp = _post(
                client, f"/api/sessions/{session.id}/packets/{index}/explain", token
            )
            assert resp.status_code == 200, f"frame {index}: {resp.text}"
            assert resp.json()["source"] == "scapy"

    @pytest.mark.parametrize("mode", ["tshark", "scapy"])
    def test_unknown_packet_404(
        self, client, user, synthetic_session, mock_adapter, monkeypatch, mode
    ):
        if mode == "tshark" and not _TSHARK_AVAILABLE:
            pytest.skip("tshark not available")
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, mode)
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        resp = _post(client, f"/api/sessions/{session.id}/packets/99/explain", token)
        assert resp.status_code == 404
        assert "Packet index 99 not found" in resp.json()["detail"]

    def test_unknown_session_404(self, client, user):
        _, token = user
        resp = _post(client, "/api/sessions/nope/packets/1/explain", token)
        assert resp.status_code == 404

    def test_pcap_missing_410(self, client, user, synthetic_session, monkeypatch, db):
        _, token = user
        session, pcap_path = synthetic_session
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        pcap_path.unlink()
        resp = _post(client, f"/api/sessions/{session.id}/packets/1/explain", token)
        assert resp.status_code == 410

    def test_unauthenticated_401(self, client, synthetic_session, monkeypatch):
        session, _ = synthetic_session
        resp = _post(client, f"/api/sessions/{session.id}/packets/8/explain")
        assert resp.status_code == 401

    def test_no_key_403(self, client, user, synthetic_session, monkeypatch):
        _, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        resp = _post(client, f"/api/sessions/{session.id}/packets/8/explain", token)
        assert resp.status_code == 403

    def test_rate_limited_429(
        self, client, user, synthetic_session, mock_adapter, monkeypatch, db
    ):
        u, token = user
        session, _ = synthetic_session
        _with_engine(monkeypatch, "scapy")
        monkeypatch.setattr(settings, "llm_api_key", "sk-enterprise")
        monkeypatch.setattr(settings, "llm_rate_limit_15min", 1)
        db.add(AiUsage(user_id=u.id, tokens=1))
        db.commit()
        resp = _post(client, f"/api/sessions/{session.id}/packets/8/explain", token)
        assert resp.status_code == 429
        assert resp.headers.get("retry-after")