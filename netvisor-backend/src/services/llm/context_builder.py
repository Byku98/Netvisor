"""Build the LLM prompt context for a session (design: option B).

Always includes the session summary (hosts, device types, top edges,
protocol breakdown, stream list, duration) read from the saved topology
JSON. Question-aware focus adds node/stream detail when hints are given.
Evidence is a protocol-spanning packet sample of 15-20 formatted one-line
rows — formatted rows only, NEVER raw dumps/hex.

Token budget ~4000 (chars/4 estimate). Truncation order when over budget:
packet sample -> stream details -> edge details. The summary is never
truncated.
"""

from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from src.logging import get_logger
from src.services.packet_source import filter_packets, get_stream_endpoints
from src.services.topology import load_topology

log = get_logger("context_builder")

TOKEN_BUDGET = 4000
CHARS_PER_TOKEN = 4
SAMPLE_SIZE = 18  # within the 15-20 row target
MAX_TOP_EDGES = 15
MAX_STREAMS = 10

_BASE_PROMPT = (
    "You are NetVisor's AI Traffic Assistant, a network-analysis expert. "
    "You answer ONLY questions about the packet capture and network "
    "topology provided in the context. Interpret protocols, flows, TCP "
    "streams, latency patterns, device roles and anomalies. If a question "
    "is off-topic (not about the capture or networking), refuse briefly in "
    "one sentence and offer a capture-related question instead. Answer in "
    "concise Markdown. Cite concrete evidence from the context (hosts, "
    "edges, streams, packet rows) when supporting a claim. If the context "
    "does not contain the answer, say so plainly instead of guessing."
)

# Insight emission rules (ADR-0001): prompt-instructed fenced JSON, parsed
# and validated backend-side. The model may only use names from the
# per-capture vocabulary injected into the user message.
INSIGHTS_PROMPT = (
    "When the answer concretely points at specific hosts or edges, or "
    "implies a packet filter the user could apply, end the reply with "
    "exactly one fenced JSON block (```json ... ```) holding a single JSON "
    'object with optional keys "highlight" and "filter_intents". '
    '"highlight" marks Graph Highlight elements: {"nodes": [<node IPs>], '
    '"edges": [[<ip>, <ip>]]} with edges as IP pairs. Each Filter Intent '
    'in "filter_intents" uses ONLY this vocabulary: '
    '{"type": "ip", "side": "either|src|dst", "value": "<ip or octet prefix>"}; '
    '{"type": "port", "side": "either|src|dst", "value": <1-65535>}; '
    '{"type": "protocol", "mode": "include|exclude", '
    '"names": [<exact protocol names>]}; '
    '{"type": "scope", "value": "all|local|external"}; '
    '{"type": "search", "value": "<keyword>"}; {"type": "syn_only"}; '
    '{"type": "rst_only"}; '
    '{"type": "time", "mode": "from|to|around", "anchor": '
    '"<ISO 8601 UTC datetime>", "window_s": <seconds>}. The time intent '
    "selects packets by capture time: mode 'from' / 'to' use the anchor as "
    "an inclusive start/end bound (window_s is ignored), mode 'around' "
    "covers anchor +/- window_s seconds and REQUIRES window_s. The anchor "
    "must lie within the capture time range shown in the capture context "
    "(it is known to you); anything else is dropped. Use ONLY protocol "
    "names and node IPs from the "
    "vocabulary listed in the capture context; never invent names. Never "
    "force claims that no intent can express (anomalies, behavior patterns "
    "such as beaconing) into the block - keep them in the prose. Omit the "
    "block entirely when nothing applies. Keep the block compact and place "
    "it last: list at most 10-15 of the most salient nodes/edges and "
    "intents (a shorter list is always preferred over a longer one). The "
    "block must be complete and strictly valid JSON on its own."
)

SYSTEM_PROMPT = _BASE_PROMPT + INSIGHTS_PROMPT

# ── One-click analyze + explain prompts (issue #45) ────────────────────
# The analyze endpoints share the /ask persona and the fenced Insight
# block rules (INSIGHTS_PROMPT) so the FE can reuse the Apply/highlight
# machinery; the briefing structure is analyze-specific.

ANALYZE_SYSTEM_PROMPT = (
    "You are NetVisor's AI Traffic Assistant, a network-analysis expert. "
    "The user triggered ONE-CLICK ANALYZE on the capture context provided "
    "in the user message (no question was typed). Write a concise "
    "network-analysis briefing in Markdown covering: what the capture (or "
    "the focused subset) is, the dominant hosts/flows/protocols, and "
    "notable observations (odd ports, scanning, retransmissions, plaintext "
    "credentials, failed connections) — only when the context actually "
    "shows them; say plainly 'no anomalies visible in the context' "
    "otherwise. When the context names a focused TCP stream or node, "
    "brief that focus and use the whole-capture summary only as canvas. "
    "Never invent data; if the context lacks an answer, say so plainly."
) + INSIGHTS_PROMPT

EXPLAIN_SYSTEM_PROMPT = (
    "You are NetVisor's AI Traffic Assistant. The user selected one packet "
    "in a capture and wants it explained in plain English. You receive the "
    "packet's protocol dissection. Answer in concise Markdown: one short "
    "paragraph saying what the packet is and what it does in the "
    "conversation, then a 'Key fields' bullet list translating the "
    "important technical values (ports, flags, opcodes, addresses) into "
    "plain English, then one sentence about what typically follows. Cite "
    "ONLY fields present in the dissection — never invent values. Keep the "
    "whole reply under about 200 words."
)

# One-click analyze task lines (append as the "Task:" line of the user
# message — the /ask "Question:" slot's analyze counterpart).

ANALYZE_SESSION_TASK = (
    "Analyze the WHOLE capture: its composition, dominant conversations "
    "and anything notable."
)

# Cap for the packet-dissection text fed to the explain prompt — the
# tshark -V tree of a large frame can be huge; ~4k tokens is the same
# budget the /ask context builder uses (chars/4 estimate).
MAX_DISSECTION_CHARS = 16000


class ContextVocabulary(NamedTuple):
    """Exact names the model may use in Filter Intents / highlights.

    Engine-aware: derived from the parsed capture (scapy says HTTPS where
    tshark says TLS), so emitted names always validate.

    capture_start/capture_end are the capture's time range in epoch
    seconds (None when unknown) — used to validate time-intent anchors.
    """

    protocols: list[str]
    node_ips: list[str]
    capture_start: float | None = None
    capture_end: float | None = None


def _fmt_row(row: dict) -> str:
    """One formatted packet row — no hex, no raw dumps."""
    ports = ""
    if row.get("srcPort") is not None and row.get("dstPort") is not None:
        ports = f":{row['srcPort']} -> {row['dstIp']}:{row['dstPort']}"
    stream = row.get("stream")
    stream_s = f" stream={stream}" if stream is not None else ""
    return (
        f"#{row['packetIndex']} {row['timestampFormatted']} "
        f"{row['srcIp']}{ports} [{row['protocol']}] "
        f"{row['length']}B {row['info']}{stream_s}"
    )


def _protocol_spanning_sample(packets: list[dict], size: int) -> list[dict]:
    """Pick rows spanning distinct protocols first, then fill by order."""
    by_proto: dict[str, dict] = {}
    rest: list[dict] = []
    for row in packets:
        proto = row.get("protocol", "?")
        if proto not in by_proto:
            by_proto[proto] = row
        else:
            rest.append(row)
    sample = list(by_proto.values())
    seen = {r["packetIndex"] for r in sample}
    for row in rest:
        if len(sample) >= size:
            break
        if row["packetIndex"] not in seen:
            sample.append(row)
            seen.add(row["packetIndex"])
    return sample[:size]


def build_context(
    session_id: str,
    pcap_path: Path,
    focus_node_id: str | None = None,
    focus_stream_id: int | None = None,
) -> tuple[str, list[dict], ContextVocabulary]:
    """Build (context_text, context_manifest, vocabulary).

    The manifest lists each included block with its approximate token
    count (chars/4) — returned to the client as the context chip data.
    The vocabulary carries the capture's exact protocol names and node
    IPs for Filter Intent prompting + validation.
    """
    topology = load_topology(session_id)
    stats = topology.stats
    nodes = topology.elements.nodes
    edges = topology.elements.edges

    blocks: list[tuple[str, str]] = []  # (name, text)
    manifest: list[dict] = []

    # ── Summary (NEVER truncated) ────────────────────────────────────
    hosts = "\n".join(
        f"- {n.data.id} — type: {n.data.type}, packets: {n.data.totalPackets}, "
        f"bytes: {n.data.totalBytes}, protocols: {', '.join(n.data.protocols)}"
        for n in nodes
    )
    top_edges = sorted(edges, key=lambda e: e.data.totalPackets, reverse=True)[
        :MAX_TOP_EDGES
    ]
    edge_lines = "\n".join(
        f"- {e.data.source} -> {e.data.target}: {e.data.totalPackets} packets, "
        f"{e.data.totalBytes} bytes, protocols: {', '.join(e.data.protocols)}"
        for e in top_edges
    )
    protocols = "\n".join(f"- {k}: {v} packets" for k, v in stats.protocols.items())
    summary = (
        f"Capture file: {stats.startTime} to {stats.endTime} "
        f"(duration {stats.duration:.3f}s), {stats.totalPackets} packets, "
        f"{stats.totalBytes} bytes, {stats.uniqueHosts} unique hosts.\n\n"
        f"## Hosts\n{hosts}\n\n"
        f"## Top edges (by packets)\n{edge_lines}\n\n"
        f"## Protocol breakdown\n{protocols}"
    )
    blocks.append(("summary", summary))

    # ── Node focus ───────────────────────────────────────────────────
    if focus_node_id:
        node = next((n for n in nodes if n.data.id == focus_node_id), None)
        if node:
            node_edges = [
                e for e in edges if focus_node_id in (e.data.source, e.data.target)
            ]
            ne_lines = "\n".join(
                f"- {e.data.source} -> {e.data.target}: {e.data.totalPackets} packets, "
                f"{e.data.totalBytes} bytes, protocols: {', '.join(e.data.protocols)}"
                for e in node_edges
            )
            blocks.append((
                "node_detail",
                f"Focused node {node.data.id} (type: {node.data.type}, "
                f"packets: {node.data.totalPackets}, bytes: {node.data.totalBytes}, "
                f"protocols: {', '.join(node.data.protocols)})\n\n"
                f"Edges involving it:\n{ne_lines}",
            ))

    # ── Stream focus ─────────────────────────────────────────────────
    if focus_stream_id is not None:
        try:
            eps = get_stream_endpoints(pcap_path, focus_stream_id)
            blocks.append((
                "stream_detail",
                f"TCP stream {focus_stream_id}: {eps['packetCount']} packets "
                f"between {', '.join(eps['ips'])}",
            ))
        except Exception as e:  # noqa: BLE001 — stream detail is best-effort
            log.warning("Stream detail failed for stream %s: %s", focus_stream_id, e)

    # ── Packet sample (truncatable) ──────────────────────────────────
    # Focus-aware: with a node/stream focus the sample is scoped to that
    # focus (the summary block stays capture-wide as the canvas). When a
    # scoped sample would be empty, fall back to the capture-wide sample
    # so the model never sees an empty block.
    sample_filter: dict = {}
    scope_note = ""
    if focus_node_id:
        sample_filter = {"ip": focus_node_id, "ip_direction": "any"}
        scope_note = f"node {focus_node_id}"
    elif focus_stream_id is not None:
        sample_filter = {"stream": focus_stream_id}
        scope_note = f"TCP stream {focus_stream_id}"
    try:
        result = filter_packets(pcap_path, page=1, page_size=1000, **sample_filter)
        if focus_node_id or focus_stream_id is not None:
            rows = result["packets"]
            if not rows:
                result = filter_packets(pcap_path, page=1, page_size=1000)
                scope_note = ""
        sample = _protocol_spanning_sample(result["packets"], SAMPLE_SIZE)
        header = "## Packet sample (protocol-spanning)"
        if scope_note:
            header = f"## Packet sample (protocol-spanning, {scope_note})"
        sample_text = header + "\n" + "\n".join(
            _fmt_row(r) for r in sample
        )
        blocks.append(("packet_sample", sample_text))
    except Exception as e:  # noqa: BLE001 — sample is best-effort
        log.warning("Packet sample failed for session %s: %s", session_id, e)

    # ── Budget enforcement ───────────────────────────────────────────
    # Truncation order: packet_sample -> stream_detail -> node_detail
    # (edge details live inside node_detail/summary). Summary is never
    # truncated. Drop whole blocks while over budget; hard-trim the
    # packet sample as a last resort.
    drop_order = ["packet_sample", "stream_detail", "node_detail"]
    kept = list(blocks)
    while _total_chars(kept) > TOKEN_BUDGET * CHARS_PER_TOKEN and kept:
        for name in reversed(drop_order):
            idx = next((i for i, (n, _) in enumerate(kept) if n == name), None)
            if idx is not None:
                kept.pop(idx)
                break
        else:
            break  # only summary left — never truncated
    # If still over budget with only summary + non-droppable, hard-trim
    # the packet sample text as a last resort.
    if _total_chars(kept) > TOKEN_BUDGET * CHARS_PER_TOKEN:
        kept = [
            (n, t[: TOKEN_BUDGET * CHARS_PER_TOKEN] if n == "packet_sample" else t)
            for n, t in kept
        ]

    context_text = "\n\n".join(t for _, t in kept)
    for name, text in kept:
        manifest.append({"name": name, "approxTokens": len(text) // CHARS_PER_TOKEN})
    vocabulary = ContextVocabulary(
        protocols=list(stats.protocols),
        node_ips=[n.data.id for n in nodes],
        capture_start=_iso_to_epoch(stats.startTime),
        capture_end=_iso_to_epoch(stats.endTime),
    )
    return context_text, manifest, vocabulary


def _iso_to_epoch(iso: str) -> float | None:
    """ISO 8601 timestamp from the topology stats → epoch seconds (or None)."""
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return None


def _total_chars(blocks: list[tuple[str, str]]) -> int:
    return sum(len(t) for _, t in blocks)


# ── One-click analyze task lines + explain dissection text ─────────────

def analyze_stream_task(stream_id: int) -> str:
    """Task line for POST /sessions/{id}/streams/{n}/analyze."""
    return (
        f"Analyze TCP stream {stream_id} specifically: its endpoints, what "
        "was exchanged and anything notable. The packet sample is scoped "
        "to that stream; the summary is only the canvas."
    )


def analyze_node_task(node_ip: str) -> str:
    """Task line for POST /sessions/{id}/nodes/{ip}/analyze."""
    return (
        f"Analyze the node {node_ip} specifically: what it talks to, over "
        "which protocols, and anything notable about its behavior. The "
        "packet sample is scoped to that node; the summary is the canvas."
    )


def packet_dissection_context(detail: dict) -> str:
    """User-message text describing ONE packet for the explain prompt.

    Prefers the raw dissection text (tshark -V — the richest source);
    falls back to the structured layer tree (scapy engine) when
    rawDissection is empty. Both engines yield the same message shape,
    and overlong dissections are truncated (never fatal).
    """
    raw = (detail.get("rawDissection") or "").strip()
    if not raw:
        lines: list[str] = []
        for layer in detail.get("layers") or []:
            lines.append(f"Layer: {layer.get('name', '?')}")
            if layer.get("summary"):
                lines.append(f"Summary: {layer['summary']}")
            for field in layer.get("fields") or []:
                lines.append(f"- {field.get('key', '?')}: {field.get('value', '')}")
        raw = "\n".join(lines).strip()
    if not raw:
        raw = "(no dissection available for this packet)"
    if len(raw) > MAX_DISSECTION_CHARS:
        raw = raw[:MAX_DISSECTION_CHARS] + "\n... (dissection truncated)"
    return f"Packet #{detail.get('packetIndex')} protocol dissection:\n\n{raw}"
