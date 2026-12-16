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
import { SessionCta, StopButton } from "@/components/capture/capture-status";
import { isTerminalMissionState } from "@/lib/mission-topology";
import { ArrowLeft, Plus, Radio } from "lucide-react";

interface MissionDetailProps {
  mission: MissionOut;
  /** Whole-mission stop request in flight. */
  stopping: boolean;
  /** Request a whole-mission stop (every non-terminal task). */
  onStop: (missionId: string) => void;
  /** CNs of THIS mission's tasks with a per-host stop in flight (#32). */
  stoppingTaskCns: ReadonlySet<string>;
  /** Request a stop for ONE host's task only (issue #32). */
  onStopTask: (missionId: string, agentCn: string) => void;
  /** Open the session the mission finalized into (normal session UI). */
  onOpenSession: (sessionId: string) => void;
  /** Discard the detail view and return to the mission composer. */
  onNewMission: () => void;
  /** The stream observed a terminal state — refresh the parent's data. */
  onTerminal?: () => void;
  onBack: () => void;
}

export function MissionDetail({
  mission,
  stopping,
  stoppingTaskCns,
  onStop,
  onStopTask,
  onOpenSession,
  onNewMission,
  onTerminal,
  onBack,
}: MissionDetailProps) {
  const { t } = useI18n();
  const stoppable = isMissionStoppable(mission.state);
  /**
   * Whole-mission stop in-flight state. A per-host stop request in
   * flight (issue #32) ALSO holds this button: firing the whole-mission
   * stop now would re-target the host whose stop is already being
   * requested — the backend tolerates the overlap (its flip re-sets an
   * already-"stopping" task idempotently), but a second confirm dialog
   * + request for the same host within one round-trip reads as a UI
   * bug, so the button shows its in-flight state for that window. The
   * page-level STOP ALL stays enabled regardless (see CapturePage).
   */
  const stopInFlight =
    stopping || stoppingTaskCns.size > 0 || isMissionStopRequested(mission);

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
            <StopButton
              stoppable={stoppable}
              inFlight={stopInFlight}
              onClick={() => onStop(mission.id)}
            />
            {/* Composing the next capture makes sense only once this one
                has reached a terminal state. */}
            {isTerminalMissionState(mission.state) && (
              <button
                type="button"
                onClick={onNewMission}
                title={t("captureNewMission")}
                className="flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 transition-colors"
              >
                <Plus className="h-3 w-3" />
                {t("captureNewMission")}
              </button>
            )}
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

        {/* Finished mission → its session is one obvious click away. */}
        {mission.session_id && (
          <SessionCta
            sessionId={mission.session_id}
            onOpen={onOpenSession}
            className="w-full"
          />
        )}

        <div className="flex flex-wrap items-center gap-4 text-xs">
          <span className="text-zinc-500">
            {t("counterBytes")}:{" "}
            <span className="text-zinc-300">{formatBytes(mission.bundled_bytes)}</span>
          </span>
        </div>
      </div>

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
