/**
 * Live mission view (milestone B) — the ONE merged, growing topology graph
 * across all selected hosts, fed by the mission's SSE stream
 * (hooks/use-mission-live.ts + lib/mission-topology.ts).
 *
 * The graph reuses the session NetworkGraph component unchanged: the live
 * merged topology is a plain TopologyResponse (sessionId = mission id, so
 * the Cytoscape instance is created once per mission) and element updates
 * ride the same debounced element swap the session view uses for topology
 * changes — delta bursts coalesce into one re-layout, count-only deltas
 * are no-ops for the layout.
 */
import { useEffect, useRef } from "react";
import { NetworkGraph } from "@/components/graph/NetworkGraph";
import { StateChip, formatBytes } from "@/components/capture/capture-status";
import { useMissionLive } from "@/hooks/use-mission-live";
import { isTerminalMissionState } from "@/lib/mission-topology";
import { useI18n } from "@/i18n";
import { useUiStore } from "@/stores/ui.store";
import type { MissionOut } from "@/types/capture.types";
import {
  Activity,
  AlertTriangle,
  Clock,
  ExternalLink,
  Loader2,
  RefreshCw,
} from "lucide-react";

interface MissionLiveViewProps {
  mission: MissionOut;
  /** Open the session the mission finalized into (normal session UI). */
  onOpenSession: (sessionId: string) => void;
  /**
   * Fired once when the stream observes a terminal state — the parent
   * refreshes so the mission row/detail pick up the final state, session
   * id and per-host counters.
   */
  onTerminal?: () => void;
}

export function MissionLiveView({
  mission,
  onOpenSession,
  onTerminal,
}: MissionLiveViewProps) {
  const { t } = useI18n();
  // Terminal missions never connect — the stream is component-scoped state
  // that persists after the parent's refresh flips the prop terminal.
  const enabled = !isTerminalMissionState(mission.state);
  const { live, status, retry } = useMissionLive(mission.id, enabled);

  // Report the stream-observed terminal transition once (parent refresh).
  const terminalReportedRef = useRef(false);
  useEffect(() => {
    if (!live.terminal || terminalReportedRef.current) return;
    terminalReportedRef.current = true;
    onTerminal?.();
  }, [live.terminal, onTerminal]);

  // Selections made on the live graph belong to this view — clear them on
  // unmount so they never leak into a session view's details panels.
  useEffect(
    () => () => {
      const ui = useUiStore.getState();
      ui.setSelectedNode(null);
      ui.setSelectedEdge(null);
    },
    [],
  );

  const topology = live.topology;

  // ── Terminal summary (terminal mission, stream never connected) ────────
  if (!enabled && topology === null) {
    return (
      <div className="rounded-lg border border-zinc-800 bg-zinc-900 p-5 space-y-3">
        <div className="flex items-center gap-3">
          <StateChip state={mission.state} />
          <span className="text-sm font-medium text-zinc-300">
            {t("captureLiveTitle")}
          </span>
        </div>
        <p className="text-xs text-zinc-500">{t("captureLiveTerminalSummary")}</p>
        {mission.session_id && (
          <button
            type="button"
            onClick={() => onOpenSession(mission.session_id as string)}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-blue-600 hover:bg-blue-500 text-white rounded-lg transition-colors"
          >
            <ExternalLink className="h-3.5 w-3.5" />
            {t("openSession")}
          </button>
        )}
      </div>
    );
  }

  // ── Not started yet (stream connected, mission still pending) ──────────
  if (enabled && topology === null && live.state === "pending") {
    return (
      <div className="flex items-center gap-3 rounded-lg border border-dashed border-zinc-700 bg-zinc-900/50 p-5 opacity-70">
        <Clock className="h-5 w-5 text-zinc-600 shrink-0" />
        <p className="text-sm text-zinc-400">{t("captureLiveNotStarted")}</p>
      </div>
    );
  }

  // ── Stream error (nothing to show yet) ──────────────────────────────────
  if (enabled && topology === null && status === "error") {
    return (
      <div className="flex items-center justify-between gap-3 rounded-lg border border-rose-900/60 bg-rose-950/40 p-5">
        <div className="flex items-center gap-3 min-w-0">
          <AlertTriangle className="h-5 w-5 text-rose-400 shrink-0" />
          <p className="text-sm text-rose-300">{t("captureLiveStreamError")}</p>
        </div>
        <button
          type="button"
          onClick={retry}
          className="flex items-center gap-1.5 px-3 py-1.5 bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs rounded-lg transition-colors shrink-0"
        >
          <RefreshCw className="h-3 w-3" />
          {t("retry")}
        </button>
      </div>
    );
  }

  // ── Connecting (waiting for the first snapshot) ─────────────────────────
  if (topology === null) {
    return (
      <div className="flex items-center gap-3 rounded-lg border border-dashed border-zinc-700 bg-zinc-900/50 p-5 opacity-70">
        <Loader2 className="h-5 w-5 animate-spin text-zinc-500 shrink-0" />
        <p className="text-sm text-zinc-400">{t("captureLiveConnecting")}</p>
      </div>
    );
  }

  const stats = topology.stats;
  const counters = live.counters;

  return (
    <div className="bg-zinc-900 border border-zinc-800 rounded-lg p-4 space-y-3">
      {/* Header + connection state */}
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2 min-w-0">
          <Activity className="h-4 w-4 text-blue-500 shrink-0" />
          <p className="text-sm font-medium text-zinc-200 truncate">
            {t("captureLiveTitle")}
          </p>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {live.terminal && live.state ? (
            <StateChip state={live.state} />
          ) : status === "reconnecting" ? (
            <span className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium bg-amber-950/70 text-amber-300">
              <AlertTriangle className="h-3 w-3" />
              {t("captureLiveReconnecting")}
            </span>
          ) : status === "error" ? (
            <>
              <span className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium bg-rose-950/70 text-rose-300">
                <AlertTriangle className="h-3 w-3" />
                {t("captureLiveStreamError")}
              </span>
              <button
                type="button"
                onClick={retry}
                title={t("retry")}
                className="p-1.5 text-zinc-500 hover:text-zinc-200 transition-colors"
              >
                <RefreshCw className="h-3.5 w-3.5" />
              </button>
            </>
          ) : (
            <span className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium bg-emerald-950/70 text-emerald-300">
              <span className="relative flex h-1.5 w-1.5">
                <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-current opacity-60" />
                <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-current" />
              </span>
              {t("captureLive")}
            </span>
          )}
        </div>
      </div>

      {/* Terminal banner — prominent after the final snapshot */}
      {live.terminal && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-zinc-800 bg-zinc-800/40 px-4 py-3">
          {live.state && <StateChip state={live.state} />}
          <span className="text-xs text-zinc-400">
            {t("captureLiveTerminalHint")}
          </span>
          {live.statusDetail && (
            <span className="font-mono text-[11px] text-zinc-600 truncate">
              {live.statusDetail}
            </span>
          )}
          {live.mission?.session_id && (
            <button
              type="button"
              onClick={() => onOpenSession(live.mission!.session_id as string)}
              className="flex items-center gap-1.5 px-3 py-1.5 bg-blue-600 hover:bg-blue-500 text-white rounded-lg transition-colors ml-auto"
            >
              <ExternalLink className="h-3.5 w-3.5" />
              {t("openSession")}
            </button>
          )}
        </div>
      )}

      {/* The merged, growing graph */}
      <div className="relative h-[420px] rounded-lg overflow-hidden border border-zinc-800 bg-zinc-950/40">
        <NetworkGraph
          topology={topology}
          elements={
            topology.elements as unknown as {
              nodes: Array<{ data: Record<string, unknown> }>;
              edges: Array<{ data: Record<string, unknown> }>;
            }
          }
        />
      </div>

      {/* Live capture stats + NV-side mission counters */}
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-zinc-500">
        <span>
          {t("packets")}:{" "}
          <span className="text-zinc-300">{stats.totalPackets.toLocaleString()}</span>
        </span>
        <span>
          {t("captureHostsWord")}:{" "}
          <span className="text-zinc-300">{stats.uniqueHosts.toLocaleString()}</span>
        </span>
        <span>
          {t("counterBytes")}:{" "}
          <span className="text-zinc-300">{formatBytes(stats.totalBytes)}</span>
        </span>
        {counters && (
          <>
            <span>
              {t("counterChunksStored")}:{" "}
              <span className="text-zinc-300">{counters.chunks_stored}</span>
            </span>
            <span>
              {t("counterChunksApplied")}:{" "}
              <span className="text-zinc-300">{counters.chunks_applied}</span>
            </span>
            <span>
              {t("counterBytesCompressed")}:{" "}
              <span className="text-zinc-300">{formatBytes(counters.chunk_bytes)}</span>
            </span>
            <span>
              {t("counterBytesUncompressed")}:{" "}
              <span className="text-zinc-300">
                {formatBytes(counters.bundled_bytes)}
              </span>
            </span>
          </>
        )}
      </div>
    </div>
  );
}
