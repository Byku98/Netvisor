/**
 * AI assistant contract types — mirrors netvisor-backend/src/api/routes/ai.py.
 *
 * The Insight machinery (ADR-0001: Graph Highlight + Filter Intents) and the
 * one-click analyze / packet-explain response shapes (issue #45) live here so
 * the API contract stays mirrored in src/types/. The API client
 * (src/api/ai.api.ts) re-exports the shared Insight types for backward
 * compatibility.
 */

/** Side of a directed Filter Intent. */
export type IntentSide = "either" | "src" | "dst";

/**
 * One AI-proposed filter change (Filter Intent). Typed vocabulary — never a
 * raw store patch; applied only on explicit user consent (one-click card).
 */
export type FilterIntent =
  | { type: "ip"; side: IntentSide; value: string }
  | { type: "port"; side: IntentSide; value: string }
  | { type: "protocol"; mode: "include" | "exclude"; names: string[] }
  | { type: "scope"; value: "all" | "local" | "external" }
  | { type: "search"; value: string }
  | { type: "syn_only" }
  | { type: "rst_only" }
  /** Time window (anchor = ISO 8601 UTC): from/to set one bound, around a symmetric ±window_s. */
  | { type: "time"; mode: "from" | "to"; anchor: string }
  | { type: "time"; mode: "around"; anchor: string; window_s: number };

/** Graph Highlight section: node ids (IPs) + edges as IP pairs (FE normalizes). */
export interface InsightsHighlight {
  nodes: string[];
  edges: [string, string][];
}

/** One intent the backend could not map — surfaced to the user, never fatal. */
export interface DroppedIntent {
  /** Raw intent as emitted by the model (usually an object, echoed by the backend). */
  intent: unknown;
  reason: string;
}

/** Structured Insight accompanying an AI answer (may carry either section). */
export interface Insights {
  highlight: InsightsHighlight;
  filter_intents: FilterIntent[];
  dropped: DroppedIntent[];
}

/** Token usage reported for one successful AI call. */
export interface AiTokenUsage {
  prompt_tokens: number;
  completion_tokens: number;
}

/** Post-call enterprise rate-limit window state (null in personal mode). */
export interface AiRateLimitState {
  limit: number;
  remaining: number;
}

/**
 * One-click AI briefing of the whole capture, one TCP stream, or one node
 * (issue #45). Since issue #99 an analyze call is a chat turn: the user
 * action line + assistant answer are persisted in `chat_id` (existing or
 * newly created); `insights` carries the same Graph Highlight / Filter
 * Intent payload as /ask.
 */
export interface AnalyzeResponse {
  answer_md: string;
  insights: Insights | null;
  usage: AiTokenUsage;
  rate_limit: AiRateLimitState | null;
  /** Chat the exchange was appended to (created on the fly when omitted). */
  chat_id?: string | null;
}

/**
 * Plain-English explanation of one packet, built from its protocol
 * dissection (tshark -V raw text or the scapy layer tree — `source`
 * reports which engine produced it).
 */
export interface ExplainResponse {
  packet_index: number;
  source: "tshark" | "scapy";
  explanation_md: string;
  usage: AiTokenUsage;
  rate_limit: AiRateLimitState | null;
}
