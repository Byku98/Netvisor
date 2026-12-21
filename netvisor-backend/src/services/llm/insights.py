"""Insight extraction from LLM replies (ADR-0001).

The model is prompt-instructed to end its reply with one fenced JSON block
(```json ... ```) holding a single Insight object (glossary: Insight): a
Graph Highlight (nodes/edges) plus proposed Filter Intents. Parsing is
tolerant and best-effort per item:

- the fence is matched leniently (3+ backticks, optional spaces before the
  tag, any tag case, missing newline after the fence) and trailing commas
  in the JSON are tolerated;
- bare/unfenced Insight JSON is found by a balanced, string-aware brace
  scan (the LAST qualifying object wins);
- a malformed or truncated Insight block (e.g. the model hit max_tokens
  mid-JSON) is STRIPPED from the visible answer and yields insights=None;
  a truncated object gets a light repair attempt (close an open string
  and unbalanced brackets) before giving up. Raw JSON never leaks into
  the answer;
- absent block or unrelated code fences -> (text unchanged, None);
- valid block -> the block is stripped from the prose and the structured
  Insight is returned; invalid intents are dropped and reported with a
  short reason so the UI can show partial success.

Highlight targets are only shape-checked here — the frontend validates
that the ids exist in the topology. Filter Intent protocol names are
checked case-insensitively against the capture's protocol vocabulary
(engine-aware: scapy says HTTPS where tshark says TLS).
"""

import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from src.logging import get_logger
from src.services.tshark import parse_ip_filter

log = get_logger("insights")

# ── Typed Filter Intent vocabulary ──────────────────────────────────────

Side = Literal["either", "src", "dst"]


class Highlight(BaseModel):
    """Graph Highlight targets (shape-checked only; FE validates ids)."""

    nodes: list[str] = Field(default_factory=list)
    edges: list[list[str]] = Field(default_factory=list)  # IP pairs [a, b]


class IpIntent(BaseModel):
    type: Literal["ip"] = "ip"
    side: Side = "either"
    value: str

    @field_validator("value", mode="before")
    @classmethod
    def _valid_ip(cls, v: Any) -> str:
        # Shared classifier: dotted/octet-prefix/IPv6 shapes; None = garbage.
        if not isinstance(v, str) or parse_ip_filter(v) is None:
            raise ValueError(f"invalid IP value '{v}'")
        return v.strip()


class PortIntent(BaseModel):
    type: Literal["port"] = "port"
    side: Side = "either"
    value: str  # normalized numeric string

    @field_validator("value", mode="before")
    @classmethod
    def _numeric_port(cls, v: Any) -> str:
        if isinstance(v, bool) or not isinstance(v, (int, str)):
            raise ValueError(f"non-numeric port value '{v}'")
        text = str(v).strip()
        if not text.isdigit():
            raise ValueError(f"non-numeric port value '{v}'")
        if not 1 <= int(text) <= 65535:
            raise ValueError(f"port value out of range '{v}'")
        return text


class ProtocolIntent(BaseModel):
    type: Literal["protocol"] = "protocol"
    mode: Literal["include", "exclude"] = "include"
    names: list[str] = Field(min_length=1)


class ScopeIntent(BaseModel):
    type: Literal["scope"] = "scope"
    value: Literal["all", "local", "external"]


class SearchIntent(BaseModel):
    type: Literal["search"] = "search"
    value: str

    @field_validator("value", mode="before")
    @classmethod
    def _non_empty(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("search value must be a non-empty string")
        return v.strip()


class SynOnlyIntent(BaseModel):
    type: Literal["syn_only"] = "syn_only"


class RstOnlyIntent(BaseModel):
    type: Literal["rst_only"] = "rst_only"


class TimeIntent(BaseModel):
    type: Literal["time"] = "time"
    mode: Literal["from", "to", "around"]
    anchor: str  # ISO 8601 datetime
    window_s: float | None = None  # required iff mode == "around"

    @field_validator("anchor", mode="before")
    @classmethod
    def _iso_anchor(cls, v: Any) -> str:
        if not isinstance(v, str) or parse_iso_datetime(v) is None:
            raise ValueError(f"unparseable ISO 8601 anchor '{v}'")
        return v.strip()


def parse_iso_datetime(value: str) -> float | None:
    """Parse an ISO 8601 datetime to epoch seconds (UTC assumed when naive).

    Returns None for unparseable input.
    """
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


FilterIntent = Annotated[
    IpIntent | PortIntent | ProtocolIntent | ScopeIntent | SearchIntent
    | SynOnlyIntent | RstOnlyIntent | TimeIntent,
    Field(discriminator="type"),
]

_INTENT_MODELS: dict[str, type[BaseModel]] = {
    "ip": IpIntent,
    "port": PortIntent,
    "protocol": ProtocolIntent,
    "scope": ScopeIntent,
    "search": SearchIntent,
    "syn_only": SynOnlyIntent,
    "rst_only": RstOnlyIntent,
    "time": TimeIntent,
}


class DroppedIntent(BaseModel):
    """A Filter Intent that failed best-effort validation, with why."""

    intent: dict  # raw item as emitted ({"raw": ...} when not an object)
    reason: str


class Insights(BaseModel):
    """Structured output accompanying an AI answer (glossary: Insight)."""

    highlight: Highlight = Field(default_factory=Highlight)
    filter_intents: list[FilterIntent] = Field(default_factory=list)
    dropped: list[DroppedIntent] = Field(default_factory=list)


# ── Fenced-block extraction ─────────────────────────────────────────────

# Lenient fence: 3+ backticks (the closing fence must match the opening
# count so a 4-backtick fence can wrap triple-backtick content), an optional
# 'json' tag in any case with optional spaces/tabs around it, and an
# optional newline before the body (models sometimes omit it). The \Z
# alternative lets an UNTERMINATED fence (truncated reply) match the rest
# of the text so the broken block can be stripped from the answer.
_FENCE_RE = re.compile(
    r"(?P<fence>`{3,})[ \t]*(?:json)?[ \t]*\r?\n?(?P<body>.*?)(?:(?P=fence)|\Z)",
    re.DOTALL | re.IGNORECASE,
)

# A broken block only counts as an Insight block when it names one of the
# Insight keys — unrelated malformed code fences (generic JSON examples,
# python snippets) must stay untouched.
_INSIGHT_KEY_RE = re.compile(r'"(?:highlight|filter_intents|insights)"\s*:')


def extract_insights(
    text: str,
    protocol_vocab: Iterable[str] = (),
    capture_range: tuple[float | None, float | None] | None = None,
) -> tuple[str, Insights | None]:
    """Parse the Insight block from an LLM reply (ADR-0001).

    Returns (answer_md, insights). Tolerant and best-effort by design:

    - closed/truncated fenced blocks are tried last-first (relaxed fence);
    - bare/unfenced Insight JSON is found by a balanced-brace scan (the
      last qualifying object wins);
    - a malformed or truncated Insight block is stripped from the visible
      answer and yields insights=None — raw JSON never leaks into prose;
    - when no Insight block is present the text is returned UNCHANGED
      with insights=None; an Insight with nothing actionable collapses to
      (cleaned, None).

    capture_range is the capture's (start, end) in epoch seconds (either
    side may be None = unknown) — used to validate time-intent anchors.
    """
    vocab = {v.casefold(): v for v in protocol_vocab}
    fence_matches = list(_FENCE_RE.finditer(text))

    for match in reversed(fence_matches):
        kind, obj = _decode_insight_body(match.group("body"))
        if kind == "ignore":
            continue
        cleaned = _strip_span(text, match.start(), match.end())
        return _finish(cleaned, kind, obj, vocab, capture_range)

    # No fenced Insight block: look for bare/unfenced JSON objects. Spans
    # inside any fenced block are skipped so unrelated code fences stay
    # intact (e.g. an example snippet inside ```python ... ```).
    fence_spans = [(m.start(), m.end()) for m in fence_matches]
    for start, end in reversed(_iter_json_objects(text)):
        if any(s <= start < e for s, e in fence_spans):
            continue
        kind, obj = _decode_insight_body(text[start:end])
        if kind == "ignore":
            continue
        cleaned = _strip_span(text, start, end)
        return _finish(cleaned, kind, obj, vocab, capture_range)

    return text, None


def _finish(
    cleaned: str,
    kind: str,
    obj: dict | None,
    vocab: dict[str, str],
    capture_range: tuple[float | None, float | None] | None,
) -> tuple[str, Insights | None]:
    """Validate a decoded Insight object (or drop a broken block's payload)."""
    if kind == "malformed" or obj is None:
        log.warning("Stripped malformed/truncated Insight JSON from LLM reply")
        return cleaned, None
    try:
        insights = _parse_insight_object(obj, vocab, capture_range)
    except Exception as e:  # noqa: BLE001 — parsing must never be fatal
        log.warning("Insight block parse failed: %s", e)
        return cleaned, None
    if _is_empty(insights):
        return cleaned, None
    return cleaned, insights


def _decode_insight_body(body: str) -> tuple[str, dict | None]:
    """Classify a candidate block body as ('ignore'|'ok'|'malformed', obj).

    'ok' is a recognized Insight object (trailing commas and light
    truncation repair tolerated). 'malformed' is clearly an Insight JSON
    block that could not be salvaged and must be stripped from the prose.
    'ignore' is anything else — leave the prose untouched.
    """
    stripped = body.strip()
    if not stripped.startswith("{"):
        return "ignore", None
    parsed = _loads_tolerant(stripped)
    if parsed is not None:
        obj = _unwrap_insight(parsed)
        return ("ok", obj) if obj is not None else ("ignore", None)
    if not _INSIGHT_KEY_RE.search(stripped):
        return "ignore", None
    repaired = _repair_truncated_json(stripped)
    if repaired is not None:
        parsed = _loads_tolerant(repaired)
        obj = _unwrap_insight(parsed) if parsed is not None else None
        if obj is not None:
            return "ok", obj
    return "malformed", None


def _unwrap_insight(obj: dict | None) -> dict | None:
    """Unwrap {"insights": {...}} and require a recognizable Insight object."""
    if not isinstance(obj, dict):
        return None
    inner = obj.get("insights")
    if isinstance(inner, dict):  # tolerate an {"insights": {...}} wrapper
        obj = inner
    if "highlight" not in obj and "filter_intents" not in obj:
        return None
    return obj


def _loads_tolerant(text: str) -> dict | None:
    """json.loads with trailing-comma tolerance; None when unparseable."""
    for candidate in (text, _remove_trailing_commas(text)):
        try:
            obj = json.loads(candidate)
        except ValueError:  # includes json.JSONDecodeError
            continue
        return obj if isinstance(obj, dict) else None
    return None


def _remove_trailing_commas(text: str) -> str:
    """Drop commas directly before '}' or ']' outside JSON strings."""
    out: list[str] = []
    in_string = False
    escape = False
    n = len(text)
    for i, ch in enumerate(text):
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
        elif ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                continue  # trailing comma — drop it
            out.append(ch)
        else:
            out.append(ch)
    return "".join(out)


def _repair_truncated_json(text: str) -> str | None:
    """Light repair for JSON cut off mid-value (e.g. max_tokens truncation).

    Closes an open string, appends the missing closing brackets in reverse
    order, and strips trailing commas. Returns None when the text is not
    unbalanced in a repairable way (the caller still json.loads the result,
    so a failed repair can never produce invalid data).
    """
    if not text.startswith("{"):
        return None
    out: list[str] = []
    stack: list[str] = []
    in_string = False
    escape = False
    for ch in text:
        out.append(ch)
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in "}]" and stack:
            stack.pop()
    if not stack and not in_string:
        return None
    if in_string:
        if escape:
            out.pop()  # drop the dangling escape backslash
        out.append('"')
    out.extend(reversed(stack))
    return _remove_trailing_commas("".join(out))


def _iter_json_objects(text: str) -> list[tuple[int, int]]:
    """Balanced, string-aware top-level JSON object spans in free text.

    An unterminated trailing object (truncated reply) yields the span from
    its opening brace to the end of the text when Insight keys appear in
    it; prose braces that never close are skipped.
    """
    spans: list[tuple[int, int]] = []
    n = len(text)
    i = 0
    while i < n:
        start = text.find("{", i)
        if start == -1:
            break
        # A JSON object starts with '{' then optional whitespace then '"'
        # (a key) or '}' (an empty object).
        k = start + 1
        while k < n and text[k] in " \t\r\n":
            k += 1
        if k >= n or text[k] not in ('"', "}"):
            i = start + 1
            continue
        depth = 0
        in_string = False
        escape = False
        j = start
        closed = False
        while j < n:
            ch = text[j]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
            elif ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    closed = True
                    j += 1
                    break
            j += 1
        if closed:
            spans.append((start, j))
            i = j
        elif _INSIGHT_KEY_RE.search(text, start):
            spans.append((start, n))
            break
        else:
            i = start + 1
    return spans


def _parse_insight_object(
    obj: dict,
    vocab: dict[str, str],
    capture_range: tuple[float | None, float | None] | None,
) -> Insights:
    highlight = _validate_highlight(obj.get("highlight"))
    filter_intents: list[FilterIntent] = []
    dropped: list[DroppedIntent] = []
    raw_intents = obj.get("filter_intents")
    if isinstance(raw_intents, list):
        for raw in raw_intents:
            intent, reason = _validate_intent(raw, vocab, capture_range)
            if intent is None:
                dropped.append(DroppedIntent(intent=_echo(raw), reason=reason))
            else:
                filter_intents.append(intent)
    return Insights(highlight=highlight, filter_intents=filter_intents, dropped=dropped)


def _validate_intent(
    raw: Any,
    vocab: dict[str, str],
    capture_range: tuple[float | None, float | None] | None,
) -> tuple[FilterIntent | None, str | None]:
    """Validate one raw Filter Intent. Returns (intent, None) or (None, reason)."""
    if not isinstance(raw, dict):
        return None, "intent is not a JSON object"
    itype = raw.get("type")
    if not isinstance(itype, str):
        return None, "missing or non-string 'type'"
    model = _INTENT_MODELS.get(itype)
    if model is None:
        return None, f"unknown intent type '{itype}'"
    try:
        intent = model.model_validate(raw)
    except ValidationError as e:
        return None, f"could not map {itype} intent: {_first_error(e)}"
    if isinstance(intent, ProtocolIntent):
        bad = next((n for n in intent.names if n.casefold() not in vocab), None)
        if bad is not None:
            return None, f"unknown protocol name '{bad}'"
        # Canonicalize to the capture's exact casing (e.g. 'dns' -> 'DNS').
        intent.names = [vocab[n.casefold()] for n in intent.names]
    if isinstance(intent, TimeIntent):
        anchor_ts = parse_iso_datetime(intent.anchor)
        if intent.mode == "around":
            if intent.window_s is None:
                return None, "window_s is required for mode 'around'"
            if intent.window_s <= 0:
                return None, "window_s must be positive"
        start, end = capture_range or (None, None)
        if (start is not None and anchor_ts < start) or (
            end is not None and anchor_ts > end
        ):
            return None, (
                f"anchor '{intent.anchor}' lies outside the capture range"
            )
    return intent, None


def _validate_highlight(raw: Any) -> Highlight:
    """Shape-check Graph Highlight targets; invalid shapes are coerced away."""
    if not isinstance(raw, dict):
        return Highlight()
    nodes_raw = raw.get("nodes")
    nodes = (
        [n for n in nodes_raw if isinstance(n, str)] if isinstance(nodes_raw, list) else []
    )
    edges: list[list[str]] = []
    edges_raw = raw.get("edges")
    if isinstance(edges_raw, list):
        for e in edges_raw:
            if isinstance(e, (list, tuple)) and len(e) == 2 and all(
                isinstance(x, str) for x in e
            ):
                edges.append([e[0], e[1]])
    return Highlight(nodes=nodes, edges=edges)


def _echo(raw: Any) -> dict:
    """Raw intent as emitted, always as an object for the frontend."""
    if isinstance(raw, dict):
        return raw
    return {"raw": str(raw)[:200]}


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0] if exc.errors() else {}
    loc = ".".join(str(p) for p in err.get("loc", ()))
    msg = str(err.get("msg", "invalid intent")).removeprefix("Value error, ")
    return f"{loc}: {msg}" if loc else msg


def _strip_span(text: str, start: int, end: int) -> str:
    """Remove the fenced block and tidy the leftover whitespace."""
    cleaned = text[:start] + text[end:]
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _is_empty(insights: Insights) -> bool:
    return not (
        insights.highlight.nodes
        or insights.highlight.edges
        or insights.filter_intents
        or insights.dropped
    )
