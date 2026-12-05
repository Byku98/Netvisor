/**
 * Mission live stream hook — owns the EventSource lifecycle for one
 * mission's SSE merged-topology stream and folds parsed events through the
 * pure MissionLiveState reducer (lib/mission-topology.ts).
 *
 * Lifecycle:
 * - enabled=false (terminal mission) -> no connection; state stays empty.
 * - connect: the first `snapshot` event is the authoritative full state —
 *   also the recovery path after a transient reconnect.
 * - terminal close: the server closes cleanly right after the FINAL
 *   snapshot once the mission goes terminal. EventSource would reconnect
 *   forever after that clean close, so the hook closes the source itself
 *   as soon as the terminal snapshot is applied (a terminal `status` event
 *   alone never closes — the final snapshot always follows it and carries
 *   the complete frozen topology).
 * - errors: a permanently-closed EventSource (HTTP 401/404/... response)
 *   surfaces as status "error"; a transient drop surfaces as
 *   "reconnecting" while EventSource retries on its own. Retry() rebuilds
 *   the connection; the next snapshot replaces the whole state.
 */
import { useCallback, useEffect, useState } from "react";
import { createMissionStream } from "@/api/mission-stream";
import {
  applyMissionStreamEvent,
  initialMissionLiveState,
  isTerminalMissionState,
  parseMissionStreamEvent,
  type MissionLiveState,
} from "@/lib/mission-topology";

export type MissionStreamStatus = "connecting" | "live" | "reconnecting" | "error";

export function useMissionLive(missionId: string, enabled: boolean) {
  const [live, setLive] = useState<MissionLiveState>(initialMissionLiveState);
  const [status, setStatus] = useState<MissionStreamStatus>("connecting");
  const [retryToken, setRetryToken] = useState(0);

  useEffect(() => {
    if (!enabled) return;
    let disposed = false;
    // Set when the terminal final snapshot is seen — all later frames are
    // ignored and the source is closed (the server closes right after it).
    let terminalSeen = false;
    const source = createMissionStream(missionId);
    setStatus("connecting");

    const makeListener = (type: string) => (evt: Event) => {
      if (disposed || terminalSeen) return;
      const data = (evt as MessageEvent).data;
      const event = parseMissionStreamEvent(type, typeof data === "string" ? data : "");
      if (!event) return;
      if (
        event.kind === "snapshot" &&
        isTerminalMissionState(event.payload.mission.state)
      ) {
        terminalSeen = true;
      }
      setLive((prev) => applyMissionStreamEvent(prev, event));
      if (terminalSeen) source.close();
    };

    source.addEventListener("snapshot", makeListener("snapshot"));
    source.addEventListener("delta", makeListener("delta"));
    source.addEventListener("status", makeListener("status"));
    source.addEventListener("open", () => {
      if (!disposed) setStatus("live");
    });
    source.addEventListener("error", () => {
      if (disposed) return;
      // CLOSED = the connection failed permanently (non-200 response, e.g.
      // 401/404 — EventSource gives up); CONNECTING = transient drop, the
      // browser retries on its own and `open` clears the state.
      if (source.readyState === EventSource.CLOSED) {
        setStatus("error");
      } else {
        setStatus("reconnecting");
      }
    });

    return () => {
      disposed = true;
      source.close();
    };
  }, [missionId, enabled, retryToken]);

  /** Manual reconnect after a permanent stream error. */
  const retry = useCallback(() => setRetryToken((token) => token + 1), []);

  return { live, status, retry };
}
