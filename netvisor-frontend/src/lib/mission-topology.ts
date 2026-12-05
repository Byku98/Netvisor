/**
 * Mission live-view state — pure merge/reduce logic for the mission SSE
 * stream (GET /capture/missions/{id}/stream). No React, no I/O: the stream
 * hook folds parsed events through applyMissionStreamEvent, so the merge
 * rules are verifiable in isolation (snapshot replaces, delta upserts by
 * element id, status only moves the state chips).
 *
 * Event payload shapes mirror netvisor-backend/src/api/routes/capture.py
 * (module docstring) and services/mission_live.py — keep in sync.
 */
import type {
  MissionCounters,
  MissionDeltaEvent,
  MissionLiveBrief,
  MissionSnapshotEvent,
  MissionState,
  MissionStatusEvent,
  MissionStreamEvent,
} from "@/types/capture.types";
import type { TopologyResponse } from "@/types/network.types";

/** Terminal mission aggregate states (backend mission state machine §3).
 *  Canonical set: tasks share the same terminal vocabulary, so the UI
 *  imports this directly instead of duplicating the values. */
export const TERMINAL_MISSION_STATES: ReadonlySet<string> = new Set([
  "completed",
  "stopped",
  "orphaned",
  "failed",
]);

export function isTerminalMissionState(state: string): boolean {
  return TERMINAL_MISSION_STATES.has(state);
}

/** Everything the live mission view renders, fed exclusively by SSE events. */
export interface MissionLiveState {
  /** Mission brief from the latest snapshot (session id appears on finalize). */
  mission: MissionLiveBrief | null;
  /** The ONE merged, growing graph (TopologyResponse, sessionId = mission id). */
  topology: TopologyResponse | null;
  /** NV-side mission counters from the latest snapshot/delta. */
  counters: MissionCounters | null;
  /** Latest mission state seen (snapshot mission.state or status event). */
  state: MissionState | null;
  /** Detail text from the latest status event (refuse code, session id...). */
  statusDetail: string | null;
  /** True once a terminal state was observed — the graph freezes (deltas ignored). */
  terminal: boolean;
}

export function initialMissionLiveState(): MissionLiveState {
  return {
    mission: null,
    topology: null,
    counters: null,
    state: null,
    statusDetail: null,
    terminal: false,
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/**
 * Parse one SSE frame into a typed stream event. EventSource dispatches
 * named events (`event: snapshot|delta|status`); the JSON body shape
 * differs per type (the backend strips its internal "kind" discriminator).
 * Unknown event types and malformed payloads return null — the caller
 * skips them (the stream is best-effort by design; the next snapshot or
 * reconnect resyncs the full state anyway).
 */
export function parseMissionStreamEvent(
  type: string,
  raw: string,
): MissionStreamEvent | null {
  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!isRecord(data)) return null;
  switch (type) {
    case "snapshot": {
      const { mission, topology, counters } = data;
      if (
        !isRecord(mission) ||
        typeof mission.id !== "string" ||
        typeof mission.state !== "string" ||
        !isRecord(topology) ||
        !isRecord(topology.elements) ||
        !isRecord(counters)
      ) {
        return null;
      }
      return { kind: "snapshot", payload: data as unknown as MissionSnapshotEvent };
    }
    case "delta": {
      const { seq, elements, stats, counters } = data;
      if (
        typeof seq !== "number" ||
        !isRecord(elements) ||
        !Array.isArray(elements.nodes) ||
        !Array.isArray(elements.edges) ||
        !isRecord(stats) ||
        !isRecord(counters)
      ) {
        return null;
      }
      return { kind: "delta", payload: data as unknown as MissionDeltaEvent };
    }
    case "status": {
      if (typeof data.state !== "string") return null;
      return { kind: "status", payload: data as unknown as MissionStatusEvent };
    }
    default:
      return null;
  }
}

/**
 * Merge delta elements into the current Cytoscape element set: upsert by
 * node/edge id — a carried element REPLACES its previous version in full
 * (the backend delta always carries complete elements for every touched
 * id, built from its aggregate state), unknown ids append. Elements the
 * delta does not mention are preserved untouched.
 */
export function mergeElements(
  current: TopologyResponse["elements"],
  delta: TopologyResponse["elements"],
): TopologyResponse["elements"] {
  return {
    nodes: upsertById(current.nodes, delta.nodes),
    edges: upsertById(current.edges, delta.edges),
  };
}

function upsertById<
  T extends { data: { id: string } },
>(
  current: T[],
  delta: T[],
): T[] {
  if (delta.length === 0) return current;
  const indexById = new Map(current.map((element, index) => [element.data.id, index]));
  const next = [...current];
  for (const element of delta) {
    const index = indexById.get(element.data.id);
    if (index === undefined) {
      indexById.set(element.data.id, next.length);
      next.push(element);
    } else {
      next[index] = element;
    }
  }
  return next;
}

/**
 * Fold one stream event into the live state (pure).
 *
 * - snapshot: REPLACE the whole graph — authoritative on connect, on the
 *   reconnect recovery path, and as the final snapshot on a terminal state
 *   (always applied, even after the terminal status froze the view).
 * - delta: UPSERT the carried nodes/edges into the current graph by element
 *   id and replace stats/counters. Ignored once terminal (frozen graph) or
 *   before the first snapshot (there is nothing to merge into; the server
 *   always sends a snapshot first anyway).
 * - status: move the mission state chips; terminal states freeze the view.
 */
export function applyMissionStreamEvent(
  prev: MissionLiveState,
  event: MissionStreamEvent,
): MissionLiveState {
  switch (event.kind) {
    case "snapshot": {
      const { mission, topology, counters } = event.payload;
      return {
        mission,
        topology,
        counters,
        state: mission.state,
        statusDetail: prev.statusDetail,
        terminal: isTerminalMissionState(mission.state),
      };
    }
    case "delta": {
      if (prev.terminal || prev.topology === null) return prev;
      const { elements, stats, counters } = event.payload;
      return {
        ...prev,
        topology: {
          ...prev.topology,
          elements: mergeElements(prev.topology.elements, elements),
          stats,
        },
        counters,
      };
    }
    case "status": {
      const { state, detail } = event.payload;
      return {
        ...prev,
        state,
        statusDetail: typeof detail === "string" && detail.length > 0 ? detail : null,
        terminal: prev.terminal || isTerminalMissionState(state),
      };
    }
  }
}
