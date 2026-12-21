/**
 * Mission detail view — per-host tasks (each row carries its own stop
 * control) plus the live merged topology graph fed by the mission's SSE
 * stream (milestone B: MissionLiveView). The mission status card renders
 * only once the mission is terminal: while it is live the user needs just
 * the graph and the host rows, the timestamps/session link matter after.
 * Terminal missions also show the capture summary and the post-completion
 * actions (issue #53): show captured traffic, export, start new capture.
 */

import type { MissionOut } from "@/types/capture.types";
import { useI18n } from "@/i18n";
import { formatBytes } from "@/lib/format";
import {
  formatDateTime,
  StateChip,
  TaskRow,
} from "@/components/capture/capture-status";
import { MissionLiveView } from "@/components/capture/MissionLiveView";
import { SessionCta } from "@/components/capture/capture-status";
import { isTerminalMissionState } from "@/lib/mission-topology";
import { ArrowLeft, Download, Plus, Radio } from "lucide-react";

const API_BASE = import.meta.env.VITE_API_URL ?? "/api";

interface MissionDetailProps {
  mission: MissionOut;
  /** CNs of THIS mission's tasks with a per-host stop in flight (#32). */
  stoppingTaskCns: ReadonlySet<string>;
  /** Request a stop for ONE host's task only (issue #32). */
  onStopTask: (missionId: string, agentCn: string) => void;
  /** Open the session the mission finalized into (normal session UI). */
  onOpenSession: (sessionId: string) => void;
  /** Discard the detail view and return to a fresh mission composer. */
  onNewMission: () => void;
  /** The stream observed a terminal state — refresh the parent's data. */
  onTerminal?: () => void;
  onBack: () => void;
}

/** Actual capture duration in seconds (ended - started), falling back to the
 *  requested duration when timestamps are missing/unusable. */
function captureDurationSec(mission: MissionOut): number | null {
  if (mission.started_at && mission.ended_at) {
    const started = Date.parse(mission.started_at);
    const ended = Date.parse(mission.ended_at);
    if (Number.isFinite(started) && Number.isFinite(ended) && ended >= started) {
      return (ended - started) / 1000;
    }
  }
  if (typeof mission.requested_duration_sec === "number") {
    return mission.requested_duration_sec;
  }
  return null;
}

/** Human-readable duration: "45 s", "2 min", "2 min 5 s". */
function formatDurationSec(totalSec: number | null): string {
  if (totalSec == null) return "—";
  const sec = Math.max(0, Math.round(totalSec));
  if (sec < 60) return `${sec} s`;
  const min = Math.floor(sec / 60);
  const rem = sec % 60;
  return rem === 0 ? `${min} min` : `${min} min ${rem} s`;
}

/** Sum over the per-host task counters (undefined when no host reported). */
function sumTaskCounter(
  mission: MissionOut,
  key: "packets" | "chunks_dropped",
): number | null {
  let total: number | null = null;
  for (const task of mission.tasks) {
    const value = task.detail?.[key];
    if (typeof value === "number") total = (total ?? 0) + value;
  }
  return total;
}

export function MissionDetail({
  mission,
  stoppingTaskCns,
  onStopTask,
  onOpenSession,
  onNewMission,
  onTerminal,
  onBack,
}: MissionDetailProps) {
  const { t } = useI18n();
  const terminal = isTerminalMissionState(mission.state);
  const packets = sumTaskCounter(mission, "packets");
  const droppedChunks = sumTaskCounter(mission, "chunks_dropped");
  const durationSec = captureDurationSec(mission);
  const canExport = Boolean(mission.session_id && mission.session_filename);

  return (
    <div className="space-y-4">
      <button
        type="button"
        onClick={onBack}
        className="flex items-center gap-1.5 text-sm text-zinc-500 hover:text-zinc-300 transition-colors"
      >
        <ArrowLeft className="h-4 w-4" />
        {t("aiBack")}
      </button>

      {/* Mission status card — terminal states only: while the mission is
          live the top section is noise (user feedback), so it stays hidden
          until the stream reaches a terminal state and the card returns. */}
      {terminal && (
      <div className="bg-zinc-900 border border-zinc-800 rounded-lg p-5 space-y-4">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Radio className="h-5 w-5 text-blue-500 shrink-0" />
              <p className="text-lg font-semibold text-zinc-100 truncate">
                {mission.reason}
              </p>
            </div>
            <p className="font-mono text-xs text-zinc-600 mt-1">{mission.id}</p>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <StateChip state={mission.state} />
          </div>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
          <div>
            <p className="text-zinc-600">{t("captureCreated")}</p>
            <p className="text-zinc-300 mt-0.5">{formatDateTime(mission.created_at)}</p>
          </div>
          <div>
            <p className="text-zinc-600">{t("captureStarted")}</p>
            <p className="text-zinc-300 mt-0.5">{formatDateTime(mission.started_at)}</p>
          </div>
          <div>
            <p className="text-zinc-600">{t("captureEnded")}</p>
            <p className="text-zinc-300 mt-0.5">{formatDateTime(mission.ended_at)}</p>
          </div>
          <div>
            <p className="text-zinc-600">{t("captureDurationRequested")}</p>
            <p className="text-zinc-300 mt-0.5">
              {mission.requested_duration_sec != null
                ? t("captureDurationMinutes").replace(
                    "{n}",
                    String(Math.round(mission.requested_duration_sec / 60)),
                  )
                : "—"}
            </p>
          </div>
        </div>

        {/* Capture summary (issue #53) — what the mission actually captured. */}
        <div className="border-t border-zinc-800 pt-4 space-y-2">
          <p className="text-sm font-medium text-zinc-300">
            {t("captureSummaryTitle")}
          </p>
          {mission.session_filename && (
            <p className="text-xs text-zinc-500">
              {t("captureSummarySession")}:{" "}
              <span className="text-zinc-300">{mission.session_filename}</span>
            </p>
          )}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
            <div>
              <p className="text-zinc-600">{t("captureTasksTitle")}</p>
              <p className="text-zinc-300 mt-0.5">{mission.tasks.length}</p>
            </div>
            <div>
              <p className="text-zinc-600">{t("captureDurationActual")}</p>
              <p className="text-zinc-300 mt-0.5">
                {formatDurationSec(durationSec)}
              </p>
            </div>
            <div>
              <p className="text-zinc-600">{t("counterPackets")}</p>
              <p className="text-zinc-300 mt-0.5">
                {packets != null ? packets.toLocaleString() : "—"}
              </p>
            </div>
            <div title={t("counterBytesMissionHint")}>
              <p className="text-zinc-600">{t("counterBytes")}</p>
              <p className="text-zinc-300 mt-0.5">
                {formatBytes(mission.bundled_bytes)}
              </p>
            </div>
            {droppedChunks != null && droppedChunks > 0 && (
              <div>
                <p className="text-zinc-600">{t("counterChunksDropped")}</p>
                <p className="text-zinc-300 mt-0.5">
                  {droppedChunks.toLocaleString()}
                </p>
              </div>
            )}
          </div>
        </div>

        {/* Post-completion actions (issue #53): the finished capture's next
            steps — browse it, export it, or start a new capture. */}
        <div className="flex flex-wrap items-center gap-2 border-t border-zinc-800 pt-4">
          {mission.session_id && (
            <SessionCta
              sessionId={mission.session_id}
              onOpen={onOpenSession}
            />
          )}
          {canExport && (
            <a
              href={`${API_BASE}/sessions/${mission.session_id}/export`}
              download
              title={t("captureExport")}
              className="flex items-center gap-2 px-4 py-2.5 bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 text-zinc-200 text-sm font-medium rounded-lg transition-colors"
            >
              <Download className="h-4 w-4 shrink-0" />
              {t("captureExport")}
            </a>
          )}
          <button
            type="button"
            onClick={onNewMission}
            title={t("captureStartNew")}
            className="flex items-center gap-2 px-4 py-2.5 bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 text-zinc-200 text-sm font-medium rounded-lg transition-colors"
          >
            <Plus className="h-4 w-4 shrink-0" />
            {t("captureStartNew")}
          </button>
        </div>
      </div>
      )}

      {/* Live merged topology — SSE stream (milestone B). Keyed by mission
          id so switching missions starts from a fresh stream state. */}
      <MissionLiveView
        key={mission.id}
        mission={mission}
        onTerminal={onTerminal}
      />

      {/* Per-host tasks — each row carries its own stop control while
          the task can still be stopped (issue #32). */}
      <div className="space-y-2">
        <p className="text-sm font-medium text-zinc-300">{t("captureTasksTitle")}</p>
        {mission.tasks.map((task) => (
          <TaskRow
            key={task.id}
            task={task}
            stopping={stoppingTaskCns.has(task.agent_cn)}
            onStopTask={(agentCn) => onStopTask(mission.id, agentCn)}
          />
        ))}
      </div>
    </div>
  );
}
