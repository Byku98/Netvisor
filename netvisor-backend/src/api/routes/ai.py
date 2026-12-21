"""AI assistant endpoints: /ask + multi-chat management + key management.

One-click analysis (issue #45): /sessions/{id}/analyze (whole capture),
/streams/{n}/analyze and /nodes/{ip}/analyze produce a structured
briefing via the same key resolution, Insight machinery and usage
accounting as /ask; /packets/{index}/explain turns one packet's protocol
dissection into plain English. All four are authenticated (LLM key
resolution + per-user usage accounting need an identity). Since issue
#99 the three analyze endpoints behave like /ask chat turns: an optional
`chat_id` body field appends the exchange to that chat, or a new chat is
lazily created on success; /explain stays stateless. Session lookups
are UNSCOPED exactly like the packet-read endpoints (the strict
404-no-leak rule is decision #21 for rename/delete/export only): unknown
ids answer 404 identically to the packet reads; any EXISTING session is
readable — foreign sessions are NOT hidden.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session as DbSession

from src.auth.dependencies import require_auth
from src.config import settings
from src.db.engine import get_db
from src.db.models import AiChat, AiChatMessage, AiUsage, User, UserLlmKey
from src.db.models import Session as SessionModel
from src.services import crypto
from src.services.llm import key_resolution
from src.services.llm.context_builder import (
    ANALYZE_SESSION_TASK,
    ANALYZE_SYSTEM_PROMPT,
    EXPLAIN_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    ContextVocabulary,
    analyze_node_task,
    analyze_stream_task,
    build_context,
    packet_dissection_context,
)
from src.services.llm.exceptions import LLMError
from src.services.llm.insights import Insights, extract_insights
from src.services.packet_source import (
    get_mode,
    get_packet_detail,
    get_stream_endpoints,
)
from src.services.topology import load_topology

router = APIRouter()

VALID_PROVIDERS = ("openai", "anthropic")

# Chat titles come from the first 50 chars of the opening question.
CHAT_TITLE_MAX_LEN = 50

# Cap on the node-IP list injected into the prompt — keeps the ~4k token
# budget even for captures with very many hosts.
MAX_VOCAB_IPS = 100


# ── Request / response schemas ──────────────────────────────────────────

class FocusHints(BaseModel):
    node_id: str | None = None
    stream_id: int | None = None


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    focus: FocusHints | None = None
    # Optional: append to an existing chat; omit to start a new one.
    chat_id: str | None = None


class AskResponse(BaseModel):
    answer_md: str
    context: list[dict]
    usage: dict
    rate_limit: dict | None
    chat_id: str
    # Insight (glossary): optional structured Graph Highlight + Filter
    # Intents. Null/absent when the answer implies no actions.
    insights: Insights | None = None


class AnalyzeRequest(BaseModel):
    # Optional: append the analysis exchange to an existing chat; omit
    # (or blank) to start a new chat on success (issue #99).
    chat_id: str | None = None


class AnalyzeResponse(BaseModel):
    """One-click AI insight (whole session, one stream, or one node).

    Since issue #99 an analyze call is a chat turn: the user action line
    + assistant answer are persisted in `chat_id` (existing or newly
    created) and the usage row is tagged with it. `insights` carries the
    same Graph Highlight / Filter Intent payload as /ask so the FE can
    reuse the Apply card + highlight machinery."""

    answer_md: str
    insights: Insights | None = None
    usage: dict
    rate_limit: dict | None
    chat_id: str | None = None


class ExplainResponse(BaseModel):
    """Plain-English explanation of one packet (built from its
    dissection — tshark -V text or the scapy layer tree)."""

    packet_index: int
    # Packet engine that produced the dissection: "tshark" | "scapy"
    source: str
    explanation_md: str
    usage: dict
    rate_limit: dict | None


class KeyPayload(BaseModel):
    provider: str
    base_url: str = ""
    model: str = ""
    # Optional: omit/empty keeps the stored key (e.g. model-only updates).
    api_key: str = ""


class KeyResponse(BaseModel):
    provider: str
    base_url: str | None
    model: str
    keyMasked: str


class ConfigResponse(BaseModel):
    mode: str
    provider: str | None
    model: str | None
    allowPersonalKeys: bool
    rateLimit: dict | None
    reasons: list[str]


# ── POST /api/sessions/{id}/ask ─────────────────────────────────────────

def _resolve_chat_for_session(
    chat_id: str | None,
    session_id: str,
    db: DbSession,
    user: User,
) -> AiChat | None:
    """Validate an optional target chat for a session-scoped AI call.

    None/empty = start a new chat (returns None). An existing chat must
    belong to this session (404 otherwise — also for unknown ids) and to
    the caller (403). Shared by /ask and the analyze routes."""
    if not chat_id:
        return None
    chat = db.query(AiChat).filter(AiChat.id == chat_id).first()
    if not chat or chat.session_id != session_id:
        raise HTTPException(status_code=404, detail="Chat not found")
    if chat.user_id != user.id:
        raise HTTPException(status_code=403, detail="You do not have access to this chat")
    return chat


def _persist_exchange(
    db: DbSession,
    user: User,
    session_id: str,
    resolved,
    result: dict,
    chat: AiChat | None,
    user_content: str,
    answer_md: str,
    new_chat_title: str,
) -> AiChat:
    """Persist one successful AI chat turn (shared by /ask + analyze).

    Lazily creates the chat with `new_chat_title` (capped at 50 chars)
    when `chat` is None, records usage tagged with the chat id and adds
    the user line + assistant answer in order. The caller commits."""
    if chat is None:
        chat = AiChat(
            user_id=user.id,
            session_id=session_id,
            title=new_chat_title[:CHAT_TITLE_MAX_LEN],
        )
        db.add(chat)
        db.flush()  # assign chat.id before usage/messages reference it

    _record_usage(db, user, resolved, result, chat_id=chat.id)

    db.add_all(
        [
            AiChatMessage(
                user_id=user.id, session_id=session_id, chat_id=chat.id,
                role="user", content=user_content,
            ),
            # Persist the cleaned prose — what the user actually saw.
            AiChatMessage(
                user_id=user.id, session_id=session_id, chat_id=chat.id,
                role="assistant", content=answer_md,
            ),
        ]
    )
    return chat


@router.post("/sessions/{session_id}/ask", response_model=AskResponse)
def ask(
    session_id: str,
    body: AskRequest,
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """Answer a question about a session's capture via the LLM proxy."""
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    chat = _resolve_chat_for_session(body.chat_id, session_id, db, user)

    pcap_path = Path(session.pcap_path)
    if not pcap_path.exists() or session.total_packets == 0:
        raise HTTPException(status_code=400, detail="No capture content for this session")

    resolved = key_resolution.resolve(db, user.id)

    try:
        context_text, manifest, vocabulary = build_context(
            session_id,
            pcap_path,
            focus_node_id=body.focus.node_id if body.focus else None,
            focus_stream_id=body.focus.stream_id if body.focus else None,
        )
    except FileNotFoundError:
        raise HTTPException(
            status_code=400, detail="No capture content for this session"
        ) from None

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _user_content(context_text, vocabulary, body.question)},
    ]
    result = key_resolution.call_provider(resolved, messages)

    # Best-effort Insight extraction (ADR-0001): strip the fenced JSON
    # block from the prose; malformed/absent block leaves the text as-is.
    answer_md, insights = extract_insights(
        result["text"],
        vocabulary.protocols,
        capture_range=(vocabulary.capture_start, vocabulary.capture_end),
    )

    # Persist the conversation (only successful calls reach this point).
    chat = _persist_exchange(
        db, user, session_id, resolved, result, chat,
        body.question, answer_md, body.question,
    )
    db.commit()

    rate_limit = _enterprise_rate_limit(db, resolved, user.id)

    return AskResponse(
        answer_md=answer_md,
        context=manifest,
        usage={
            "prompt_tokens": result["prompt_tokens"],
            "completion_tokens": result["completion_tokens"],
        },
        rate_limit=rate_limit,
        chat_id=chat.id,
        insights=insights,
    )


def _vocab_ip_list(ips: list[str]) -> str:
    """Comma-joined node IPs, capped to keep the prompt budget."""
    if len(ips) <= MAX_VOCAB_IPS:
        return ", ".join(ips)
    return ", ".join(ips[:MAX_VOCAB_IPS]) + f" ... ({len(ips)} total)"


def _user_content(context_text: str, vocabulary: ContextVocabulary, question: str) -> str:
    """User message: capture context + explicit Filter Intent vocabulary."""
    protocols = ", ".join(vocabulary.protocols) or "(none)"
    return (
        f"Capture context:\n\n{context_text}\n\n"
        "## Filter-intent vocabulary (use EXACTLY these names)\n"
        f"Protocols: {protocols}\n"
        f"Node IPs: {_vocab_ip_list(vocabulary.node_ips)}\n\n"
        f"Question: {question}"
    )


# ── One-click analyze + explain (issue #45) ─────────────────────────────

def _enterprise_rate_limit(db: DbSession, resolved, user_id: str) -> dict | None:
    """Post-call enterprise-window state — same payload as /ask reports."""
    if resolved.mode != "enterprise":
        return None
    state = key_resolution.enterprise_rate_state(db, user_id)
    if not state:
        return None
    return {"limit": state[0], "remaining": state[1]}


def _analyzable_session(session_id: str, db: DbSession) -> Path:
    """Session lookup + capture-content gate shared by the analyze routes.

    UNSCOPED exactly like the packet-read endpoints: unknown ids answer
    the same 404 ("Session not found") — any EXISTING session passes,
    including another user's. Content gate mirrors /ask (400 when there
    is no capture content to analyze)."""
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    pcap_path = Path(session.pcap_path)
    if not pcap_path.exists() or session.total_packets == 0:
        raise HTTPException(
            status_code=400, detail="No capture content for this session"
        )
    return pcap_path


def _analysis_context(
    session_id: str,
    pcap_path: Path,
    focus_node_id: str | None = None,
    focus_stream_id: int | None = None,
) -> tuple[str, ContextVocabulary]:
    """build_context with the /ask-style 400 on missing topology JSON.
    Returns (context_text, vocabulary) — the manifest is /ask-only."""
    try:
        context_text, _manifest, vocabulary = build_context(
            session_id,
            pcap_path,
            focus_node_id=focus_node_id,
            focus_stream_id=focus_stream_id,
        )
    except FileNotFoundError:
        raise HTTPException(
            status_code=400, detail="No capture content for this session"
        ) from None
    return context_text, vocabulary


def _record_usage(
    db: DbSession,
    user: User,
    resolved,
    result: dict,
    chat_id: str | None = None,
) -> None:
    """Log one successful LLM call — the single usage accounting point
    shared by /ask, the analyze routes and /explain."""
    key_resolution.record_usage(
        db,
        user.id,
        tokens=result["prompt_tokens"] + result["completion_tokens"],
        model=resolved.model,
        prompt_tokens=result["prompt_tokens"],
        completion_tokens=result["completion_tokens"],
        chat_id=chat_id,
    )


# User chat-line wording for analyze turns (issue #99) — the persisted
# user message and the new-chat title derive from these deterministic
# labels; the FE renders the same wording for its optimistic bubble.
ANALYZE_SESSION_USER_LINE = "Analyze captured traffic"


def _analyze_stream_user_line(stream_id: int) -> str:
    return f"Analyze stream {stream_id}"


def _analyze_node_user_line(node_ip: str) -> str:
    return f"Analyze node {node_ip}"


def _requested_chat_id(body: AnalyzeRequest | None) -> str | None:
    """Optional analyze body chat_id — blank/whitespace means new chat."""
    if body is None or not body.chat_id:
        return None
    return body.chat_id.strip() or None


def _analyze(
    db: DbSession,
    user: User,
    session_id: str,
    context_text: str,
    vocabulary: ContextVocabulary,
    task: str,
    chat: AiChat | None,
    user_line: str,
) -> AnalyzeResponse:
    """Run one analyze LLM call: build the prompt (system persona +
    context/vocabulary + Task line), call the provider, extract the
    fenced Insight block, then persist the exchange (user action line +
    answer) into `chat` — lazily creating it after a successful call —
    and record usage tagged with the chat id (issue #99)."""
    resolved = key_resolution.resolve(db, user.id)
    messages = [
        {"role": "system", "content": ANALYZE_SYSTEM_PROMPT},
        {"role": "user", "content": _user_content(context_text, vocabulary, task)},
    ]
    result = key_resolution.call_provider(resolved, messages)

    answer_md, insights = extract_insights(
        result["text"],
        vocabulary.protocols,
        capture_range=(vocabulary.capture_start, vocabulary.capture_end),
    )

    chat = _persist_exchange(
        db, user, session_id, resolved, result, chat,
        user_line, answer_md, user_line,
    )
    db.commit()

    return AnalyzeResponse(
        answer_md=answer_md,
        insights=insights,
        usage={
            "prompt_tokens": result["prompt_tokens"],
            "completion_tokens": result["completion_tokens"],
        },
        rate_limit=_enterprise_rate_limit(db, resolved, user.id),
        chat_id=chat.id,
    )


@router.post("/sessions/{session_id}/analyze", response_model=AnalyzeResponse)
def analyze_session(
    session_id: str,
    body: AnalyzeRequest | None = None,
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """One-click AI briefing of the WHOLE session capture, appended to
    the chat in `body.chat_id` (or a new chat when omitted)."""
    pcap_path = _analyzable_session(session_id, db)
    chat = _resolve_chat_for_session(
        _requested_chat_id(body), session_id, db, user
    )
    context_text, vocabulary = _analysis_context(session_id, pcap_path)
    return _analyze(
        db, user, session_id, context_text, vocabulary, ANALYZE_SESSION_TASK,
        chat, ANALYZE_SESSION_USER_LINE,
    )


@router.post("/sessions/{session_id}/streams/{stream_id}/analyze", response_model=AnalyzeResponse)
def analyze_stream(
    session_id: str,
    stream_id: int,
    body: AnalyzeRequest | None = None,
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """One-click AI briefing of one TCP stream (`stream_id` is the
    tcp.stream / Follow TCP Stream index from the packet table),
    appended to the chat in `body.chat_id` (or a new chat when omitted)."""
    pcap_path = _analyzable_session(session_id, db)
    chat = _resolve_chat_for_session(
        _requested_chat_id(body), session_id, db, user
    )

    # Stream existence: an unknown stream number is a client error,
    # not an empty briefing. get_stream_endpoints is the cheapest
    # per-engine check (and both engines number streams consistently —
    # the parity harness pins that agreement).
    try:
        endpoints = get_stream_endpoints(pcap_path, stream_id)
    except TimeoutError:
        raise HTTPException(status_code=504, detail="tshark timed out") from None
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    if not endpoints.get("packetCount"):
        raise HTTPException(
            status_code=404, detail=f"Stream {stream_id} not found in this capture"
        )

    context_text, vocabulary = _analysis_context(
        session_id, pcap_path, focus_stream_id=stream_id
    )
    return _analyze(
        db, user, session_id, context_text, vocabulary,
        analyze_stream_task(stream_id), chat,
        _analyze_stream_user_line(stream_id),
    )


@router.post("/sessions/{session_id}/nodes/{node_ip}/analyze", response_model=AnalyzeResponse)
def analyze_node(
    session_id: str,
    node_ip: str,
    body: AnalyzeRequest | None = None,
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """One-click AI briefing of one node (`node_ip` is the topology
    node id — an IP address), appended to the chat in `body.chat_id`
    (or a new chat when omitted)."""
    pcap_path = _analyzable_session(session_id, db)
    chat = _resolve_chat_for_session(
        _requested_chat_id(body), session_id, db, user
    )

    # Node existence: validated against the CACHED TOPOLOGY (the same
    # node list the graph renders) — an unknown IP is a client error.
    try:
        topology = load_topology(session_id)
    except FileNotFoundError:
        raise HTTPException(
            status_code=400, detail="No capture content for this session"
        ) from None
    if node_ip not in {n.data.id for n in topology.elements.nodes}:
        raise HTTPException(
            status_code=404, detail=f"Node {node_ip} not found in this capture"
        )

    context_text, vocabulary = _analysis_context(
        session_id, pcap_path, focus_node_id=node_ip
    )
    return _analyze(
        db, user, session_id, context_text, vocabulary,
        analyze_node_task(node_ip), chat, _analyze_node_user_line(node_ip),
    )


@router.post(
    "/sessions/{session_id}/packets/{packet_index}/explain",
    response_model=ExplainResponse,
)
def explain_packet(
    session_id: str,
    packet_index: int,
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """Plain-English explanation of one packet, built from its protocol
    dissection (tshark -V text, or the scapy layer tree in scapy mode).

    Session lookup is UNSCOPED like the packet reads (unknown ids 404).
    Packet-engine error semantics mirror GET .../packets/{index}/detail:
    410 PCAP gone, 404 unknown packet, 504 tshark timeout, 500 tshark
    failure. LLM errors keep the /ask semantics (403/429 key issues,
    provider errors mapped by the adapter)."""
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    pcap_path = Path(session.pcap_path)
    if not pcap_path.exists():
        raise HTTPException(status_code=410, detail="PCAP file no longer exists on disk")

    try:
        detail = get_packet_detail(pcap_path, packet_index)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404, detail=f"Packet index {packet_index} not found"
        ) from None
    except TimeoutError:
        raise HTTPException(status_code=504, detail="tshark timed out dissecting packet") from None
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    resolved = key_resolution.resolve(db, user.id)
    messages = [
        {"role": "system", "content": EXPLAIN_SYSTEM_PROMPT},
        {"role": "user", "content": packet_dissection_context(detail)},
    ]
    result = key_resolution.call_provider(resolved, messages)
    _record_usage(db, user, resolved, result)

    return ExplainResponse(
        packet_index=packet_index,
        source=detail.get("source") or get_mode(),
        explanation_md=result["text"],
        usage={
            "prompt_tokens": result["prompt_tokens"],
            "completion_tokens": result["completion_tokens"],
        },
        rate_limit=_enterprise_rate_limit(db, resolved, user.id),
    )


# ── Chats (multiple conversations per session) ──────────────────────────

class ChatSummaryOut(BaseModel):
    id: str
    title: str | None
    created_at: str
    message_count: int
    # Sum of ai_usage.tokens for this chat (0 when nothing was recorded).
    tokens: int
    session_filename: str | None


class ChatListResponse(BaseModel):
    chats: list[ChatSummaryOut]


def _require_owned_chat(chat_id: str, db: DbSession, user: User) -> AiChat:
    """Chat lookup + owner check shared by the /ai/chats routes."""
    chat = db.query(AiChat).filter(AiChat.id == chat_id).first()
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")
    if chat.user_id != user.id:
        raise HTTPException(status_code=403, detail="You do not have access to this chat")
    return chat


def _chat_messages(chat_id: str, db: DbSession) -> list[AiChatMessage]:
    return (
        db.query(AiChatMessage)
        .filter(AiChatMessage.chat_id == chat_id)
        .order_by(AiChatMessage.created_at.asc(), AiChatMessage.id.asc())
        .all()
    )


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@router.get("/ai/chats", response_model=ChatListResponse)
def list_chats(
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """All of the user's chats across ALL sessions, newest first."""
    chats = (
        db.query(AiChat)
        .filter(AiChat.user_id == user.id)
        .order_by(AiChat.created_at.desc())
        .all()
    )
    counts: dict[str, int] = {}
    token_sums: dict[str, int] = {}
    if chats:
        chat_ids = [c.id for c in chats]
        counts = dict(
            db.query(AiChatMessage.chat_id, func.count(AiChatMessage.id))
            .filter(AiChatMessage.chat_id.in_(chat_ids))
            .group_by(AiChatMessage.chat_id)
            .all()
        )
        token_sums = dict(
            db.query(AiUsage.chat_id, func.coalesce(func.sum(AiUsage.tokens), 0))
            .filter(AiUsage.chat_id.in_(chat_ids))
            .group_by(AiUsage.chat_id)
            .all()
        )
    filenames: dict[str, str] = {}
    session_ids = {c.session_id for c in chats}
    if session_ids:
        filenames = dict(
            db.query(SessionModel.id, SessionModel.filename)
            .filter(SessionModel.id.in_(session_ids))
            .all()
        )
    return ChatListResponse(
        chats=[
            ChatSummaryOut(
                id=c.id,
                title=c.title,
                created_at=_as_utc(c.created_at).isoformat(),
                message_count=counts.get(c.id, 0),
                tokens=token_sums.get(c.id, 0),
                session_filename=filenames.get(c.session_id),
            )
            for c in chats
        ]
    )


@router.delete("/ai/chats/{chat_id}", status_code=204)
def delete_chat(
    chat_id: str,
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """Delete one chat and its messages."""
    _require_owned_chat(chat_id, db, user)
    # Explicit child cleanup (issue #2): on SQLite FKs are inert (no PRAGMA
    # foreign_keys), so this is the only cleanup; on external engines
    # (NETVISOR_DB_URL, e.g. PostgreSQL) the ondelete=CASCADE FK makes it a
    # no-op. Kept unconditionally: idempotent on every dialect and the
    # delete ordering stays dialect-independent.
    db.query(AiChatMessage).filter(AiChatMessage.chat_id == chat_id).delete()
    db.query(AiChat).filter(AiChat.id == chat_id).delete()
    db.commit()
    return Response(status_code=204)


@router.get("/ai/chats/{chat_id}/export")
def export_chat(
    chat_id: str,
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """Download one chat as a plain-text markdown file."""
    chat = _require_owned_chat(chat_id, db, user)
    lines = [f"# {chat.title or 'NetVisor chat'}", ""]
    for m in _chat_messages(chat_id, db):
        ts = _as_utc(m.created_at).strftime("%H:%M")
        lines += [f"**[{m.role}, {ts}]**", "", m.content, ""]
    body = "\n".join(lines).rstrip("\n") + "\n"
    return Response(
        content=body,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="netvisor-chat-{chat_id}.md"'
        },
    )


# ── GET /api/ai/config ──────────────────────────────────────────────────

@router.get("/ai/config", response_model=ConfigResponse)
def ai_config(
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """Which AI mode is active for this user and why."""
    return key_resolution.status_for_user(db, user.id)


# ── Personal key management ─────────────────────────────────────────────

def _require_personal_allowed():
    if not settings.llm_enabled:
        raise HTTPException(status_code=403, detail="AI assistant is disabled")
    if not settings.llm_allow_personal_keys:
        raise HTTPException(
            status_code=403,
            detail="Personal keys are disabled. AI is provided by the enterprise key.",
        )
    issue = crypto.encryption_issue()
    if issue:
        raise HTTPException(
            status_code=403,
            detail=f"Personal keys unavailable: server {issue}",
        )


@router.put("/ai/key", response_model=KeyResponse)
def save_key(
    body: KeyPayload,
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """Save (encrypt + upsert) the user's personal LLM key."""
    _require_personal_allowed()
    if body.provider not in VALID_PROVIDERS:
        raise HTTPException(status_code=400, detail="provider must be openai or anthropic")

    stored = db.get(UserLlmKey, user.id)
    if body.api_key:
        encrypted = crypto.encrypt_key(body.api_key)
        masked_plain = body.api_key
    elif stored:
        # Partial update: keep the stored key (user may be changing just the model).
        encrypted = stored.api_key_encrypted
        masked_plain = crypto.decrypt_key(encrypted) or ""
    else:
        raise HTTPException(
            status_code=400, detail="api_key is required when no key is stored yet"
        )

    if stored:
        stored.provider = body.provider
        stored.base_url = body.base_url
        stored.model = body.model
        stored.api_key_encrypted = encrypted
    else:
        stored = UserLlmKey(
            user_id=user.id,
            provider=body.provider,
            base_url=body.base_url,
            model=body.model,
            api_key_encrypted=encrypted,
        )
        db.add(stored)
    db.commit()

    return KeyResponse(
        provider=body.provider,
        base_url=body.base_url or None,
        model=body.model,
        keyMasked=crypto.mask_key(masked_plain),
    )


@router.get("/ai/key", response_model=KeyResponse)
def get_key(
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """Stored personal key metadata — NEVER the raw key."""
    stored = db.get(UserLlmKey, user.id)
    if not stored:
        raise HTTPException(status_code=404, detail="No personal key stored")
    plain = crypto.decrypt_key(stored.api_key_encrypted) or ""
    return KeyResponse(
        provider=stored.provider,
        base_url=stored.base_url or None,
        model=stored.model,
        keyMasked=crypto.mask_key(plain),
    )


@router.delete("/ai/key")
def delete_key(
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    stored = db.get(UserLlmKey, user.id)
    if not stored:
        raise HTTPException(status_code=404, detail="No personal key stored")
    db.delete(stored)
    db.commit()
    return {"detail": "Personal key removed"}


# ── POST /api/ai/test-key ───────────────────────────────────────────────

class TestKeyRequest(BaseModel):
    provider: str
    base_url: str = ""
    model: str = ""
    api_key: str = Field(min_length=1)


@router.post("/ai/test-key")
def test_key(body: TestKeyRequest):
    """Tiny provider ping to validate credentials. Saves nothing."""
    if body.provider not in VALID_PROVIDERS:
        raise HTTPException(status_code=400, detail="provider must be openai or anthropic")

    from src.services.llm import anthropic_adapter, openai_compat

    adapter = anthropic_adapter if body.provider == "anthropic" else openai_compat
    ping_messages = [
        {"role": "user", "content": "Reply with the single word: ok"},
    ]
    default_model = (
        "claude-3-5-haiku-latest" if body.provider == "anthropic" else "gpt-4o-mini"
    )
    try:
        result = adapter.ask(
            messages=ping_messages,
            model=body.model or default_model,
            base_url=body.base_url,
            api_key=body.api_key,
            max_tokens=8,
        )
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message) from e
    return {"ok": True, "reply": result.text[:50]}


# ── POST /api/ai/list-models ────────────────────────────────────────────

class ListModelsRequest(BaseModel):
    provider: str
    base_url: str = ""
    api_key: str = Field(min_length=1)


@router.post("/ai/list-models")
def list_models(body: ListModelsRequest):
    """List models available at the provider. Pure lookup — saves nothing."""
    if body.provider not in VALID_PROVIDERS:
        raise HTTPException(status_code=400, detail="provider must be openai or anthropic")

    from src.services.llm import anthropic_adapter, openai_compat

    adapter = anthropic_adapter if body.provider == "anthropic" else openai_compat
    try:
        models = adapter.list_models(base_url=body.base_url, api_key=body.api_key)
    except LLMError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message) from e
    return {"models": models}


# ── POST /api/ai/models ─────────────────────────────────────────────────

@router.post("/ai/models")
def list_stored_models(
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """List models using the user's STORED personal key; fall back to the
    enterprise config. Lets the UI refresh the model dropdown without
    re-entering the key. Never returns the key."""
    from src.services.llm import anthropic_adapter, openai_compat

    def _via(adapter, base_url: str, api_key: str) -> list[dict]:
        try:
            return adapter.list_models(base_url=base_url, api_key=api_key)
        except LLMError as e:
            raise HTTPException(status_code=e.status_code, detail=e.message) from e

    stored = db.get(UserLlmKey, user.id)
    if stored and settings.llm_allow_personal_keys:
        plain = crypto.decrypt_key(stored.api_key_encrypted)
        if plain and stored.provider in VALID_PROVIDERS:
            adapter = (
                anthropic_adapter if stored.provider == "anthropic" else openai_compat
            )
            return {
                "models": _via(adapter, stored.base_url, plain),
                "source": "personal",
            }

    if settings.llm_api_key:
        adapter = (
            anthropic_adapter if settings.llm_provider == "anthropic" else openai_compat
        )
        return {
            "models": _via(adapter, settings.llm_base_url, settings.llm_api_key),
            "source": "enterprise",
        }

    raise HTTPException(
        status_code=403,
        detail="No LLM key available. Save a personal key or configure the enterprise key.",
    )


# ── AI usage: aggregation, export, delete ───────────────────────────────

def _usage_aggregation(db: DbSession, user_id) -> tuple[list[dict], dict]:
    """30-day per-day aggregation + totals, shared by the usage endpoints."""
    since = datetime.now(UTC) - timedelta(days=30)
    rows = (
        db.query(AiUsage)
        .filter(AiUsage.user_id == user_id, AiUsage.ts >= since)
        .all()
    )

    days: dict[str, dict] = {}
    for r in rows:
        ts = r.ts if r.ts.tzinfo else r.ts.replace(tzinfo=UTC)
        day = ts.astimezone(UTC).strftime("%Y-%m-%d")
        d = days.setdefault(
            day,
            {
                "date": day,
                "messages": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cost_usd": None,
            },
        )
        d["messages"] += 1
        d["prompt_tokens"] += r.prompt_tokens or 0
        d["completion_tokens"] += r.completion_tokens or 0
        if r.cost_usd is not None:
            d["cost_usd"] = (d["cost_usd"] or 0.0) + r.cost_usd
    day_list = [days[k] for k in sorted(days, reverse=True)]

    costs = [r.cost_usd for r in rows if r.cost_usd is not None]
    totals = {
        "messages": len(rows),
        "prompt_tokens": sum(r.prompt_tokens or 0 for r in rows),
        "completion_tokens": sum(r.completion_tokens or 0 for r in rows),
        "cost_usd": sum(costs) if costs else None,
    }
    return day_list, totals


@router.get("/ai/usage")
def ai_usage(
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """Per-UTC-day usage aggregation for the AI settings page (last 30 days)."""
    day_list, totals = _usage_aggregation(db, user.id)

    status = key_resolution.status_for_user(db, user.id)
    current = {
        "mode": status["mode"],
        "provider": status["provider"],
        "model": status["model"],
    }
    return {"days": day_list, "totals": totals, "current": current}


@router.get("/ai/usage/export")
def export_ai_usage(
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """Download the 30-day usage aggregation as a plain-text markdown file."""
    day_list, totals = _usage_aggregation(db, user.id)
    lines = [
        "# NetVisor AI usage",
        "",
        f"_Generated: {datetime.now(UTC).strftime('%Y-%m-%d')}_",
        "",
        f"**Messages:** {totals['messages']}",
        f"**Tokens in:** {totals['prompt_tokens']}",
        f"**Tokens out:** {totals['completion_tokens']}",
        "",
        "| Date | Messages | Tokens in | Tokens out |",
        "| --- | --- | --- | --- |",
    ]
    for d in day_list:
        lines.append(
            f"| {d['date']} | {d['messages']} |"
            f" {d['prompt_tokens']} | {d['completion_tokens']} |"
        )
    body = "\n".join(lines).rstrip("\n") + "\n"
    return Response(
        content=body,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="netvisor-ai-usage.md"'},
    )


@router.delete("/ai/usage", status_code=204)
def delete_ai_usage(
    db: DbSession = Depends(get_db),
    user: User = Depends(require_auth),
):
    """Clear ALL recorded AI usage rows for the current user."""
    db.query(AiUsage).filter(AiUsage.user_id == user.id).delete()
    db.commit()
    return Response(status_code=204)
