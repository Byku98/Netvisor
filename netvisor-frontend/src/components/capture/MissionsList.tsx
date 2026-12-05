/** The user's own capture missions: state rendering + expandable tasks + stop. */

import { useState } from "react";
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
import {
  Activity,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Loader2,
  Radio,
  RefreshCw,
  Square,
} from "lucide-react";

interface MissionsListProps {
  missions: MissionOut[];
  loading: boolean;
  error: string | null;
  /** Mission id with a stop request in flight (button spinner + disable). */
  stoppingId: string | null;
  onStop: (missionId: string) => void;
  /** Open the full mission detail view. */
  onOpen: (missionId: string) => void;
  /** Open the session the mission finalized into (normal session UI). */
  onOpenSession: (sessionId: string) => void;
  onRetry: () => void;
}

export function MissionsList({
  missions,
  loading,
  error,
  stoppingId,
  onStop,
  onOpen,
  onOpenSession,
  onRetry,
}: MissionsListProps) {
  const { t } = useI18n();
  const [expandedId, setExpandedId] = useState<string | null>(null);

  if (loading && missions.length === 0) {
    return (
      <div className="text-center py-8">
        <div className="h-6 w-6 animate-spin rounded-full border-2 border-zinc-400 border-t-transparent mx-auto" />
        <p className="text-zinc-500 mt-3">{t("captureLoadingMissions")}</p>
      </div>
    );
  }

  if (error) {
    return (
      <div className="text-center py-8 space-y-2">
        <p className="text-red-400">{error}</p>
        <button
          onClick={onRetry}
          className="px-3 py-1.5 bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs rounded-lg transition-colors"
        >
          {t("retry")}
        </button>
      </div>
    );
  }

  if (missions.length === 0) {
    return (
      <div className="text-center py-8">
        <Radio className="h-10 w-10 text-zinc-700 mx-auto mb-3" />
        <p className="text-zinc-500">{t("captureNoMissions")}</p>
        <p className="text-sm text-zinc-600 mt-1">{t("captureNoMissionsHint")}</p>
      </div>
    );
  }

  return (
    <div className="space-y-2">
      {missions.map((mission) => {
        const stoppable = isMissionStoppable(mission.state);
        const stopInFlight = stoppingId === mission.id || isMissionStopRequested(mission);
        const expanded = expandedId === mission.id;
        return (
          <div
            key={mission.id}
            className="bg-zinc-900 border border-zinc-800 rounded-lg p-4 hover:border-zinc-700 transition-colors"
          >
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-2 flex-1 min-w-0">
                {/* Expand/collapse the per-host task list in place. */}
                <button
                  type="button"
                  onClick={() => setExpandedId(expanded ? null : mission.id)}
                  title={t("captureTasksTitle")}
                  className="shrink-0 p-1 text-zinc-500 hover:text-zinc-200 transition-colors"
                >
                  {expanded ? (
                    <ChevronDown className="h-4 w-4" />
                  ) : (
                    <ChevronRight className="h-4 w-4" />
                  )}
                </button>
                <button
                  type="button"
                  onClick={() => onOpen(mission.id)}
                  className="flex-1 min-w-0 text-left group"
                  title={t("captureDetail")}
                >
                  <div className="flex items-center gap-2">
                    <p className="text-sm font-medium text-zinc-200 truncate group-hover:text-zinc-100">
                      {mission.reason}
                    </p>
                    <span className="shrink-0 font-mono text-[11px] text-zinc-600">
                      {mission.id.slice(0, 8)}
                    </span>
                  </div>
                  <p className="text-xs text-zinc-500 mt-0.5">
                    {formatDateTime(mission.created_at)} &bull;{" "}
                    {mission.tasks.length} {t("captureHostsWord")} &bull;{" "}
                    {formatBytes(mission.bundled_bytes)}
                  </p>
                </button>
                <StateChip state={mission.state} className="shrink-0" />
              </div>
              <div className="flex items-center gap-2 shrink-0">
                {/* Running missions have a live merged graph behind the detail view */}
                {mission.state === "running" && (
                  <button
                    type="button"
                    onClick={() => onOpen(mission.id)}
                    title={t("captureViewLive")}
                    className="p-1.5 text-emerald-500 hover:text-emerald-300 transition-colors"
                  >
                    <Activity className="h-3.5 w-3.5" />
                  </button>
                )}
                {mission.session_id && (
                  <button
                    type="button"
                    onClick={() => onOpenSession(mission.session_id as string)}
                    title={t("openSession")}
                    className="p-1.5 text-zinc-500 hover:text-blue-300 transition-colors"
                  >
                    <ExternalLink className="h-3.5 w-3.5" />
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => onStop(mission.id)}
                  disabled={!stoppable || stopInFlight}
                  title={stoppable ? t("captureStop") : t("captureStopTerminal")}
                  className={
                    stoppable
                      ? "flex items-center gap-1.5 px-2.5 py-1.5 text-xs rounded-lg bg-rose-950/70 text-rose-300 hover:bg-rose-900/40 transition-colors"
                      : "flex items-center gap-1.5 px-2.5 py-1.5 text-xs rounded-lg bg-zinc-800/60 text-zinc-600 cursor-not-allowed"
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

            {expanded && (
              <div className="mt-3 space-y-2 border-t border-zinc-800 pt-3">
                {mission.tasks.map((task) => (
                  <TaskRow key={task.id} task={task} />
                ))}
              </div>
            )}
          </div>
        );
      })}
      <div className="flex justify-end">
        <button
          type="button"
          onClick={onRetry}
          className="flex items-center gap-1.5 px-3 py-1.5 text-xs text-zinc-500 hover:text-zinc-300 transition-colors"
        >
          <RefreshCw className="h-3 w-3" />
          {t("captureRefresh")}
        </button>
      </div>
    </div>
  );
}
