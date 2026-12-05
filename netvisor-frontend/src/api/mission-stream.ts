/**
 * Mission live-stream factory — the EventSource behind the live merged
 * topology view (GET /capture/missions/{id}/stream, see capture.api.ts for
 * the URL/auth conventions; keepalive comments are ignored by EventSource
 * natively and the hook closes the source on the terminal snapshot so a
 * clean server close cannot trigger an endless reconnect loop).
 *
 * Dev-only fixture replay: with VITE_MOCK_MISSION_STREAM=1 the factory
 * returns a deterministic fake stream (snapshot -> deltas -> terminal
 * status -> final snapshot -> clean close) so the live view can be
 * exercised without a backend with capture agents. The production path is
 * the plain native EventSource; the mock is inert otherwise (and hard-gated
 * on import.meta.env.DEV, so it can never ship in a prod build).
 */
import { missionStreamUrl } from "@/api/capture.api";
import type {
  MissionCounters,
  MissionDeltaEvent,
  MissionSnapshotEvent,
  MissionState,
  MissionStatusEvent,
} from "@/types/capture.types";
import type { SessionStats } from "@/types/network.types";

// import.meta.env.DEV keeps the mock unreachable in prod builds even if the
// env var leaks into the build environment.
const MOCK_STREAM =
  import.meta.env.DEV && import.meta.env.VITE_MOCK_MISSION_STREAM === "1";

/** Create the SSE source for one mission's live topology stream. */
export function createMissionStream(missionId: string): EventSource {
  if (MOCK_STREAM) {
    return new MockMissionStream(missionId) as unknown as EventSource;
  }
  return new EventSource(missionStreamUrl(missionId));
}

// ── Dev-only fixture replay (VITE_MOCK_MISSION_STREAM=1) ────────────────

const MOCK_HOSTS = [
  { ip: "10.0.0.1", type: "router" },
  { ip: "10.0.0.2", type: "client" },
  { ip: "10.0.0.3", type: "server" },
  { ip: "10.0.0.4", type: "client" },
  { ip: "10.0.0.5", type: "switch" },
  { ip: "10.0.0.6", type: "client" },
] as const;

/** Number of delta ticks before the mock goes terminal. */
const MOCK_DELTA_COUNT = 10;
/** Milliseconds between delta ticks (compressed vs the real 5 s cadence). */
const MOCK_DELTA_MS = 1000;

/** Active node count grows 3 -> 6 over the first three deltas. */
function activeNodeCount(seq: number): number {
  return Math.min(MOCK_HOSTS.length, 3 + Math.max(0, seq));
}

/** Active edge pairs (indices into MOCK_HOSTS); one new edge per early delta. */
function activeEdges(seq: number): Array<[number, number]> {
  const pairs: Array<[number, number]> = [
    [0, 1],
    [0, 2],
  ];
  if (seq >= 2) pairs.push([1, 2]);
  if (seq >= 3) pairs.push([2, 3]);
  if (seq >= 4) pairs.push([3, 4]);
  if (seq >= 5) pairs.push([4, 5]);
  if (seq >= 7) pairs.push([1, 4]);
  return pairs;
}

function mockNode(hostIndex: number, seq: number) {
  const host = MOCK_HOSTS[hostIndex];
  const packets = 120 + hostIndex * 37 + seq * (53 + hostIndex * 11);
  return {
    data: {
      id: host.ip,
      label: host.ip,
      type: host.type,
      totalPackets: packets,
      totalBytes: packets * 780,
      protocols: ["TCP", "UDP"],
    },
  };
}

function mockEdge(a: number, b: number, seq: number) {
  const lo = MOCK_HOSTS[a];
  const hi = MOCK_HOSTS[b];
  const packets = 60 + a * 13 + b * 29 + seq * (31 + (a + b) * 7);
  return {
    data: {
      id: `${lo.ip}-${hi.ip}`,
      source: lo.ip,
      target: hi.ip,
      weight: packets,
      protocols: ["TCP"],
      totalBytes: packets * 1400,
      totalPackets: packets,
    },
  };
}

function mockElements(seq: number) {
  const count = activeNodeCount(seq);
  const nodes = Array.from({ length: count }, (_, i) => mockNode(i, seq));
  const edges = activeEdges(seq)
    .filter(([a, b]) => a < count && b < count)
    .map(([a, b]) => mockEdge(a, b, seq));
  return { nodes, edges };
}

/** Backend zero-state: no packets yet (startTime/endTime empty, duration 0). */
const MOCK_ZERO_STATS: SessionStats = {
  totalPackets: 0,
  totalBytes: 0,
  uniqueHosts: 0,
  protocols: {},
  duration: 0,
  startTime: "",
  endTime: "",
};

const MOCK_ZERO_COUNTERS: MissionCounters = {
  chunks_stored: 0,
  chunks_applied: 0,
  chunk_bytes: 0,
  bundled_bytes: 0,
};

function mockStats(seq: number): SessionStats {
  if (seq <= 0) return MOCK_ZERO_STATS;
  const elements = mockElements(seq);
  const totalPackets = elements.nodes.reduce(
    (sum, node) => sum + node.data.totalPackets,
    0,
  );
  const tcp = Math.round(totalPackets * 0.8);
  const startSec = Date.UTC(2026, 11, 5, 12, 0, 0) / 1000;
  return {
    totalPackets,
    totalBytes: totalPackets * 900,
    uniqueHosts: elements.nodes.length,
    protocols: { TCP: tcp, UDP: totalPackets - tcp },
    duration: seq * 5,
    startTime: new Date((startSec - seq * 5) * 1000).toISOString(),
    endTime: new Date(startSec * 1000).toISOString(),
  };
}

function mockCounters(seq: number): MissionCounters {
  if (seq <= 0) return MOCK_ZERO_COUNTERS;
  return {
    chunks_stored: seq,
    chunks_applied: seq,
    chunk_bytes: seq * 48_000,
    bundled_bytes: seq * 182_000,
  };
}

function mockSnapshot(
  missionId: string,
  seq: number,
  state: MissionState,
  endedAt: string | null = null,
  sessionId: string | null = null,
): MissionSnapshotEvent {
  return {
    mission: {
      id: missionId,
      state,
      started_at: seq > 0 ? new Date(Date.UTC(2026, 11, 5, 11, 59, 55)).toISOString() : null,
      ended_at: endedAt,
      bundled_bytes: Math.max(0, seq) * 182_000,
      session_id: sessionId,
    },
    topology: {
      sessionId: missionId,
      filename: "",
      elements: seq > 0 ? mockElements(seq) : { nodes: [], edges: [] },
      stats: mockStats(seq),
    },
    counters: mockCounters(seq),
  };
}

function mockDelta(seq: number): MissionDeltaEvent {
  return {
    seq,
    agent_cn: "mock-host-01",
    elements: mockElements(seq),
    stats: mockStats(seq),
    counters: mockCounters(seq),
  };
}

/**
 * Fixture-driven EventSource stand-in (dev only). Emits the same named
 * events with the same payload shapes as the backend stream and closes
 * cleanly after the terminal final snapshot — the exact lifecycle the UI
 * must handle, including the pending -> running promotion.
 */
class MockMissionStream extends EventTarget {
  readyState = 0; // CONNECTING (1 OPEN, 2 CLOSED — EventSource constants)

  private missionId: string;
  private timers: ReturnType<typeof setTimeout>[] = [];

  constructor(missionId: string) {
    super();
    this.missionId = missionId;
    this.timers.push(
      setTimeout(() => {
        this.readyState = 1;
        this.dispatchEvent(new Event("open"));
      }, 150),
      setTimeout(() => {
        this.send("snapshot", mockSnapshot(this.missionId, 0, "pending"));
      }, 300),
      setTimeout(() => {
        this.send("status", { state: "running" } satisfies MissionStatusEvent);
      }, 1300),
    );
    let seq = 0;
    const tick = () => {
      seq += 1;
      this.send("delta", mockDelta(seq));
      if (seq >= MOCK_DELTA_COUNT) {
        this.timers.push(
          setTimeout(() => {
            this.send("status", { state: "stopped" } satisfies MissionStatusEvent);
            this.send(
              "snapshot",
              mockSnapshot(
                this.missionId,
                seq,
                "stopped",
                new Date(Date.UTC(2026, 11, 5, 12, 0, 50)).toISOString(),
                "mock-session-0001",
              ),
            );
            this.close();
          }, 300),
        );
      } else {
        this.timers.push(setTimeout(tick, MOCK_DELTA_MS));
      }
    };
    this.timers.push(setTimeout(tick, 1800));
  }

  /** Stop the replay (idempotent — mirrors EventSource.close()). */
  close(): void {
    for (const timer of this.timers) clearTimeout(timer);
    this.timers = [];
    this.readyState = 2;
  }

  private send(type: "snapshot" | "delta" | "status", payload: unknown): void {
    this.dispatchEvent(
      new MessageEvent(type, { data: JSON.stringify(payload) }),
    );
  }
}
