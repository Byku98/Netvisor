/**
 * Mission detail view — mission state + per-host tasks + stop control,
 * plus the live merged topology graph fed by the mission's SSE stream
 * (milestone B: MissionLiveView).
 */

import type { MissionOut } from "@/types/capture.types";
import { useI18n } from "@/i18n";
import {
  formatBytes,
  formatDateTime,
  isMissionStopRequested,
  isMissionStoppable,
  StateChip,
  TaskRow,
} from "@/components/capture/capture-status";
import { MissionLiveView } from "@/components/capture/MissionLiveView";
import {
  ArrowLeft,
  ExternalLink,
  Loader2,
  Radio,
  Square,
} from "lucide-react";

interface MissionDetailProps {
  mission: MissionOut;
  /** Stop request in flight for this mission. */
  stopping: boolean;
  onStop: (missionId: string) => void;
  /** Open the session the mission finalized into (normal session UI). */
  onOpenSession: (sessionId: string) => void;
  /** The stream observed a terminal state — refresh the parent's data. */
  onTerminal?: () => void;
  onBack: () => void;
}

export function MissionDetail({
  mission,
  stopping,
  onStop,
  onOpenSession,
  onTerminal,
  onBack,
}: MissionDetailProps) {
  const { t } = useI18n();
  const stoppable = isMissionStoppable(mission.state);
  const stopInFlight = stopping || isMissionStopRequested(mission);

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

      {/* Mission status card */}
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
            <button
              type="button"
              onClick={() => onStop(mission.id)}
              disabled={!stoppable || stopInFlight}
              title={stoppable ? t("captureStop") : t("captureStopTerminal")}
              className={
                stoppable
                  ? "flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg bg-rose-950/70 text-rose-300 hover:bg-rose-900/40 transition-colors"
                  : "flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg bg-zinc-800/60 text-zinc-600 cursor-not-allowed"
              }
            >
              {stopInFlight ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Square className="h-3 w-3" />
              )}
              {stopInFlight ? t("captureStopping") : t("captureStop")}
            </button>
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

        <div className="flex flex-wrap items-center gap-4 text-xs">
          <span className="text-zinc-500">
            {t("counterBytes")}:{" "}
            <span className="text-zinc-300">{formatBytes(mission.bundled_bytes)}</span>
          </span>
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
      </div>

      {/* Live merged topology — SSE stream (milestone B). Keyed by mission
          id so switching missions starts from a fresh stream state. */}
      <MissionLiveView
        key={mission.id}
        mission={mission}
        onOpenSession={onOpenSession}
        onTerminal={onTerminal}
      />

      {/* Per-host tasks */}
      <div className="space-y-2">
        <p className="text-sm font-medium text-zinc-300">{t("captureTasksTitle")}</p>
        {mission.tasks.map((task) => (
          <TaskRow key={task.id} task={task} />
        ))}
      </div>
    </div>
  );
}
