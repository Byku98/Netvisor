/**
 * Live capture types — mirror of netvisor-backend/src/schemas/capture.py
 * and the agent registry (PROTOCOL.md §2/§8/§9). KEEP IN SYNC with the
 * backend schemas (same rule as network.types.ts ↔ schemas/topology.py).
 *
 * Note: backend schemas stay snake_case on the wire (no camelCase aliases),
 * so these interfaces do too.
 */

import type { SessionStats, TopologyResponse } from "@/types/network.types";

/** Structured capture filter protocol literal (backend MissionFilter). */
export type MissionProto = "tcp" | "udp" | "any";

/**
 * Structured capture filter, exact agent shape (PROTOCOL.md §8).
 * An empty filter matches NOTHING — missions must constrain ports or set
 * capture_all (gated by the agent's allowlist manifest, PROTOCOL.md §9).
 */
export interface MissionFilter {
  proto: MissionProto;
  ports?: number[] | null;
  /** Bare IP addresses only, single address family. */
  hosts?: string[] | null;
  capture_all: boolean;
}

/** One per-host task of a create-mission request (backend MissionTaskIn). */
export interface MissionTaskIn {
  agent_cn: string;
  /** Requested interfaces must exist on the agent's capability sheet. */
  interfaces?: string[] | null;
  filter: MissionFilter;
}

/** Body of POST /api/capture/missions (owner comes from the JWT — never sent). */
export interface MissionCreateRequest {
  /** Mandatory, whitespace-stripped by the backend. */
  reason: string;
  /** Capped by the deployment's capture_max_mission_duration_sec (default 900). */
  duration_sec?: number | null;
  tasks: MissionTaskIn[];
}

/** Mission/task aggregate states (mission state machine, PROTOCOL.md §3). */
export type MissionState =
  | "pending"
  | "running"
  | "completed"
  | "stopped"
  | "orphaned"
  | "failed";

/** Per-host task states — superset of the mission states: the NV-internal
 *  "starting"/"stopping" states only ever appear on tasks. */
export type MissionTaskState = MissionState | "starting" | "stopping";

/**
 * Agent-reported per-host record the dialer persists: the mission_complete
 * closing counters and/or the mission_refuse code/detail — whichever the
 * frame carried (null until reported). Extra keys are tolerated.
 */
export interface MissionTaskDetail {
  packets?: number;
  bytes?: number;
  chunks_sent?: number;
  chunks_acked?: number;
  chunks_buffered?: number;
  chunks_dropped?: number;
  refuse_code?: string;
  refuse_detail?: string;
  /** Plain agent/dialer note alongside the counters — e.g. the arm-phase
   *  failure record "did not arm within {N}s" (issue #16). */
  detail?: string;
  [key: string]: unknown;
}

/** Per-host task as returned by the mission API (backend MissionTaskOut). */
export interface MissionTaskOut {
  id: number;
  agent_cn: string;
  state: MissionTaskState;
  filter_json: MissionFilter;
  interfaces?: string[] | null;
  detail?: MissionTaskDetail | null;
}

/**
 * One per-host failure of the create-mission pre-flight (backend
 * schemas.capture.PreFlightIssue, issue #16): when any task fails the
 * create-time hard block, POST /api/capture/missions answers 400 with a
 * LIST of these as the error detail. Mission-level failures (bad
 * reason/duration, duplicate CNs, hosts cap) keep plain string details.
 */
export interface PreFlightIssue {
  agent_cn: string;
  reason: string;
}

/**
 * Live-capture mission caps served by GET /api/config (issue #16/#29).
 * All fields optional: older backends omit them and the config store
 * keeps the backend's shipped defaults as fallbacks.
 */
export interface MissionCapsConfig {
  maxMissionDurationSec?: number;
  maxHostsPerMission?: number;
  maxMissionBytes?: number;
}

/** One mission as returned by the mission API (backend MissionOut). */
export interface MissionOut {
  id: string;
  reason: string;
  state: MissionState;
  created_at?: string | null;
  started_at?: string | null;
  ended_at?: string | null;
  requested_duration_sec?: number | null;
  /** UNCOMPRESSED pcap bytes (the protocol size-cap metric). */
  bundled_bytes: number;
  /** Id of the standard session the mission finalized into (null until then). */
  session_id?: string | null;
  /** The finalized session's ACTUAL display filename (dedupe suffix
   *  included); null while unfinalized. */
  session_filename?: string | null;
  tasks: MissionTaskOut[];
}

// ── Mission live SSE stream (GET /capture/missions/{id}/stream) ─────────
// Event payload mirrors netvisor-backend/src/api/routes/capture.py (module
// docstring) + services/mission_live.py — the authoritative event builder.

/** NV-side mission counters delivered with every snapshot/delta event. */
export interface MissionCounters {
  /** Chunks received from agents (stored on disk). */
  chunks_stored: number;
  /** Chunks folded into the live topology (contiguous seq prefix per agent). */
  chunks_applied: number;
  /** Compressed chunk bytes on disk. */
  chunk_bytes: number;
  /** UNCOMPRESSED pcap bytes folded in so far (the protocol size-cap metric). */
  bundled_bytes: number;
}

/** Mission brief carried by snapshot events (subset of MissionOut). */
export interface MissionLiveBrief {
  id: string;
  state: MissionState;
  started_at?: string | null;
  ended_at?: string | null;
  bundled_bytes: number;
  /** Standard session id once the mission finalized (null until then). */
  session_id?: string | null;
}

/**
 * `snapshot` event — the CURRENT full state: sent on connect, on the
 * reconnect recovery path, and as the FINAL event before the server's
 * clean close once the mission reaches a terminal state.
 */
export interface MissionSnapshotEvent {
  mission: MissionLiveBrief;
  /** TopologyResponse shape — paint it with the same renderer as a session. */
  topology: TopologyResponse;
  counters: MissionCounters;
}

/**
 * `delta` event — sent as chunks are applied; carries ONLY the new/updated
 * elements (the FE merges by element id). stats/counters are full
 * replacements, not patches.
 */
export interface MissionDeltaEvent {
  /** Agent chunk seq just applied. */
  seq: number;
  agent_cn: string;
  elements: TopologyResponse["elements"];
  /** Full SessionStats after the merge. */
  stats: SessionStats;
  counters: MissionCounters;
}

/** `status` event — mission state change (running/stopped/orphaned/failed/...). */
export interface MissionStatusEvent {
  state: MissionState;
  detail?: string;
}

/** One parsed SSE frame of the mission live stream. */
export type MissionStreamEvent =
  | { kind: "snapshot"; payload: MissionSnapshotEvent }
  | { kind: "delta"; payload: MissionDeltaEvent }
  | { kind: "status"; payload: MissionStatusEvent };

/** One reported interface of the agent capability sheet (PROTOCOL.md §2). */
export interface AgentInterface {
  name: string;
  ifindex?: number;
  mtu?: number;
  /** Agent-reported operational state ("up" / "down" / ...). */
  oper_state?: string;
  ips?: string[];
}

/** One reported listening port of the agent capability sheet. */
export interface AgentListener {
  proto: string;
  port: number;
}

/** Capability sheet from the agent hello (PROTOCOL.md §2 shape). */
export interface CapabilitySheet {
  protocol?: string;
  agent_id?: string;
  generated_at?: string;
  interfaces?: AgentInterface[];
  listeners?: AgentListener[];
}

/**
 * Allowlist manifest the deployment approved for a host (PROTOCOL.md §9).
 * The browser-facing agent list may or may not serve it — optional; when
 * absent the UI stays clickable and the backend validation errors surface.
 */
export interface ApprovedManifest {
  approved_ports?: number[];
  allow_unfiltered_capture?: boolean;
  approved_interfaces?: string[];
  notes?: string;
}

/**
 * Body of PUT /api/capture/agents/{cn}/manifest (mirror: backend
 * AgentManifestRequest, netvisor-backend/src/schemas/capture.py). The
 * approval is a FULL REPLACE of the stored manifest. `allow_unfiltered_capture`
 * is deliberately NOT part of the body: the backend always stores False and
 * the schema forbids extra keys (extra="forbid" → 422 on unknown fields).
 */
export interface AgentManifestRequest {
  /** Port numbers 1-65535, unique (backend also caps at 64 and sorts). */
  approved_ports: number[];
  /** Interface names, non-empty and unique (backend also caps at 32). */
  approved_interfaces: string[];
  /** Optional context, at most 500 chars after trim (backend). */
  notes?: string | null;
}

/** One registered capture agent (registry row + capability sheet). */
export interface CaptureAgentOut {
  /** Certificate CN = host identity. */
  cn: string;
  display_hostname?: string | null;
  /** unknown = cert issued but agent never connected; online/offline otherwise. */
  status: "unknown" | "online" | "offline";
  last_seen_at?: string | null;
  listen_addr?: string | null;
  listen_port?: number | null;
  capabilities?: CapabilitySheet | null;
  approved_manifest?: ApprovedManifest | null;
}
