/**
 * Live Capture page (milestone A): agents + click-path mission composer,
 * the user's own missions list, stop controls, and the mission detail view
 * (live graph placeholder — milestone B wires the SSE stream).
 */

import { useCallback, useEffect, useState } from "react";
import {
  fetchCaptureAgents,
  fetchMission,
  fetchMissions,
  stopMission,
  stopMissionTask,
} from "@/api/capture.api";
import type { CaptureAgentOut, MissionOut } from "@/types/capture.types";
import { AppHeader } from "@/components/auth/AppHeader";
import { CapturePageHeader } from "@/components/capture/CapturePageHeader";
import { MissionComposer } from "@/components/capture/MissionComposer";
import { MissionsList } from "@/components/capture/MissionsList";
import { MissionDetail } from "@/components/capture/MissionDetail";
import { isMissionStoppable } from "@/components/capture/capture-status";
import { isTerminalMissionState } from "@/lib/mission-topology";
import { useMissionComposer } from "@/hooks/use-mission-composer";
import { useAuthStore } from "@/stores/auth.store";
import { useConfigStore } from "@/stores/config.store";
import { useI18n } from "@/i18n";
import { X } from "lucide-react";

interface CapturePageProps {
  onHome: () => void;
  onNewSession: () => void;
  /** Show "My Sessions" in the header menu (like every other page). */
  onMySessions?: () => void;
  onAISettings?: () => void;
  /** Open a finalized mission's session in the normal session UI. */
  onLoadSession: (sessionId: string) => void;
  /** Always-present Live Capture menu entry (also on this page). */
  onCapture: () => void;
}

export function CapturePage({
  onHome,
  onNewSession,
  onMySessions,
  onAISettings,
  onLoadSession,
  onCapture,
}: CapturePageProps) {
  const user = useAuthStore((s) => s.user);
  const { t } = useI18n();
  // Mission caps served by GET /api/config (900/10 fallbacks for older
  // backends) — the composer renders its limits from these.
  const maxMissionDurationSec = useConfigStore((s) => s.maxMissionDurationSec);
  const maxHostsPerMission = useConfigStore((s) => s.maxHostsPerMission);

  // ── Agents (registry) ────────────────────────────────────────
  const [agents, setAgents] = useState<CaptureAgentOut[]>([]);
  const [agentsLoading, setAgentsLoading] = useState(true);
  const [agentsError, setAgentsError] = useState<string | null>(null);

  // ── Missions (own list) ──────────────────────────────────────
  const [missions, setMissions] = useState<MissionOut[]>([]);
  const [missionsLoading, setMissionsLoading] = useState(true);
  const [missionsError, setMissionsError] = useState<string | null>(null);

  // ── Detail view (open mission) ───────────────────────────────
  const [detailMission, setDetailMission] = useState<MissionOut | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  // ── Stop controls ────────────────────────────────────────────
  const [stoppingId, setStoppingId] = useState<string | null>(null);
  const [stopAllRunning, setStopAllRunning] = useState(false);
  const [stopError, setStopError] = useState<string | null>(null);
  // ── Per-host stop controls (issue #32) ──────────────────────
  /** Per-host stop requests in flight: one entry per requested host, so
   *  concurrent per-task stops (host A while host B) each keep their own
   *  in-flight marker. Keyed by mission id because the per-host buttons
   *  live in the detail view of exactly one mission. */
  const [stoppingTasks, setStoppingTasks] = useState<
    Array<{ missionId: string; agentCn: string }>
  >([]);

  const loadAgents = useCallback(() => {
    setAgentsLoading(true);
    setAgentsError(null);
    fetchCaptureAgents()
      .then(setAgents)
      .catch((e) => setAgentsError((e as Error).message))
      .finally(() => setAgentsLoading(false));
  }, []);

  const loadMissions = useCallback(async (): Promise<MissionOut[]> => {
    setMissionsLoading(true);
    setMissionsError(null);
    try {
      const fresh = await fetchMissions();
      setMissions(fresh);
      // Keep an open detail view in sync with the refreshed data.
      setDetailMission((prev) =>
        prev ? fresh.find((m) => m.id === prev.id) ?? prev : null,
      );
      return fresh;
    } catch (e) {
      setMissionsError((e as Error).message);
      return [];
    } finally {
      setMissionsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!user) return;
    loadAgents();
    void loadMissions();
  }, [user, loadAgents, loadMissions]);

  /** Only ONE capture at a time: any own mission still in a non-terminal
   *  aggregate state (pending/running — isMissionStoppable covers exactly
   *  that set) blocks starting a new one. Task-level "starting"/"stopping"
   *  states always ride on a pending/running aggregate, so the aggregate
   *  check covers them too. Derived from `missions`, so every loadMissions
   *  refresh (mount, after create/stop, manual refresh, live terminal)
   *  re-evaluates the gate automatically. */
  const hasActiveMission = missions.some((m) => isMissionStoppable(m.state));

  const {
    selections,
    setSelection,
    includedCns,
    toggleIncluded,
    selectAllOnline,
    clearIncluded,
    hostsInput,
    hostsError,
    onHostsInputChange,
    reason,
    setReason,
    resetComposer,
    reasonMissing,
    durationSec,
    setDurationSec,
    durationOptions,
    submitting,
    submitError,
    preFlightIssues,
    setPreFlightIssues,
    hostsMissing,
    composedTasks,
    hostsCapExceeded,
    hostsCapMessage,
    handleSubmit,
    composerRef,
    handleStartClick,
  } = useMissionComposer({
    agents,
    hasActiveMission,
    maxMissionDurationSec,
    maxHostsPerMission,
    onMissionCreated: (mission) => {
      setMissions((prev) => [mission, ...prev]);
      setDetailMission(mission);
      void loadMissions();
    },
  });

  /** The topbar Start mirrors the composer's start gates: disabled while
   *  a submit is in flight, while any own mission is live, or while a
   *  live (non-terminal) mission's detail is open (the composer — and
   *  with it the form the button submits — is not rendered then). The
   *  field-level requirements are deliberately NOT part of the disabled
   *  state: the button stays clickable, and a click with a missing
   *  capture name or no selected host red-highlights the field in the
   *  composer (handleStartClick) instead of dead-ending. */
  const startShortcutDisabled =
    submitting ||
    hasActiveMission ||
    (detailMission != null && !isTerminalMissionState(detailMission.state));

  const openDetail = useCallback(
    async (missionId: string) => {
      setDetailError(null);
      setDetailLoading(true);
      try {
        const mission = await fetchMission(missionId);
        setDetailMission(mission);
      } catch (e) {
        setDetailError((e as Error).message);
      } finally {
        setDetailLoading(false);
      }
    },
    [],
  );

  /** "Start new capture" (issue #53): drop the detail view, reset the
   *  composer form to a fresh state, and scroll back to the top so the
   *  next capture starts right away. */
  const newMission = useCallback(() => {
    resetComposer();
    setDetailMission(null);
    setDetailError(null);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }, [resetComposer]);

  /**
   * Per-task state progression without SSE noise (issues #28 and #32):
   * the SSE stream carries no per-task states, so while the open mission
   * is non-terminal and at least one task still sits in a TRANSIENT
   * state — pending/starting (the start phase) or stopping (a stop
   * request awaiting the agent's confirmation frame; a per-host stop
   * that does NOT terminalize the mission emits NO SSE event) — the
   * mission detail endpoint is re-fetched quietly every 2s and the
   * per-host chips advance live. Polling stops once every task is
   * running or terminal — the stream then owns the live view again.
   */
  const detailId = detailMission?.id ?? null;
  const detailTasksInFlux =
    detailMission != null &&
    !isTerminalMissionState(detailMission.state) &&
    detailMission.tasks.some(
      (task) =>
        task.state === "pending" ||
        task.state === "starting" ||
        task.state === "stopping",
    );

  useEffect(() => {
    if (!detailId || !detailTasksInFlux) return;
    let failures = 0;
    const timer = window.setInterval(() => {
      fetchMission(detailId)
        .then((fresh) => {
          failures = 0;
          setDetailMission((prev) => (prev?.id === fresh.id ? fresh : prev));
          setMissions((prev) => prev.map((m) => (m.id === fresh.id ? fresh : m)));
        })
        .catch(() => {
          // Quiet: transient failures retry on the next tick; after three
          // in a row the polling stops (the stream/refresh paths recover
          // the final state anyway).
          failures += 1;
          if (failures >= 3) window.clearInterval(timer);
        });
    }, 2000);
    return () => window.clearInterval(timer);
  }, [detailId, detailTasksInFlux]);

  const stopOne = async (missionId: string) => {
    if (!confirm(t("captureStopConfirm"))) return;
    setStopError(null);
    setStoppingId(missionId);
    try {
      const updated = await stopMission(missionId);
      setDetailMission((prev) => (prev?.id === missionId ? updated : prev));
      setMissions((prev) => prev.map((m) => (m.id === missionId ? updated : m)));
      void loadMissions();
    } catch (e) {
      setStopError((e as Error).message);
      void loadMissions();
    } finally {
      setStoppingId(null);
    }
  };

  /**
   * Per-host stop (issue #32): confirm naming the host, POST the targeted
   * stop, then fold the returned mission into the detail + list views —
   * the response already carries the flipped task. A per-host stop that
   * does NOT terminalize the mission emits NO SSE event, so the
   * stopping→terminal transition shows up via the detail polling above.
   */
  const stopTaskOne = async (missionId: string, agentCn: string) => {
    if (!confirm(t("captureStopTaskConfirm").replace("{host}", agentCn))) return;
    setStopError(null);
    setStoppingTasks((prev) => [...prev, { missionId, agentCn }]);
    try {
      const updated = await stopMissionTask(missionId, agentCn);
      setDetailMission((prev) => (prev?.id === missionId ? updated : prev));
      setMissions((prev) => prev.map((m) => (m.id === missionId ? updated : m)));
      void loadMissions();
    } catch (e) {
      // 404 "Host not part of this mission" / 409 "task already <state>"
      // surface through the same stop-error banner as the mission-level
      // stop errors.
      setStopError((e as Error).message);
      void loadMissions();
    } finally {
      setStoppingTasks((prev) =>
        prev.filter((s) => !(s.missionId === missionId && s.agentCn === agentCn)),
      );
    }
  };

  /**
   * Big STOP ALL: request a stop for every non-terminal own mission.
   * Deliberately NOT blocked while a per-host stop is in flight (issue
   * #32): the whole-mission flip sets every non-terminal task to
   * "stopping" — including a task already in "stopping", an idempotent
   * re-set, terminal tasks are skipped — so the overlap is harmless, and
   * a page-wide panic button must not wait on a single-host request.
   */
  const stopAll = async () => {
    if (!confirm(t("captureStopAllConfirm"))) return;
    setStopError(null);
    setStopAllRunning(true);
    const targets = missions.filter((m) => isMissionStoppable(m.state));
    const results = await Promise.allSettled(targets.map((m) => stopMission(m.id)));
    const failed = results.find((r) => r.status === "rejected");
    if (failed && failed.status === "rejected") {
      setStopError((failed.reason as Error).message);
    }
    setStopAllRunning(false);
    void loadMissions();
  };

  // Sign-in gate — the mission API is owner-scoped JWT auth (401 otherwise).
  if (!user) {
    return (
      <div className="min-h-screen flex flex-col">
        <AppHeader onHome={onHome} onAISettings={onAISettings} />
        <main className="flex-1 flex items-center justify-center">
          <p className="text-zinc-500">{t("capturePleaseSignIn")}</p>
        </main>
      </div>
    );
  }

  const stoppableCount = missions.filter((m) => isMissionStoppable(m.state)).length;

  /** The mission composer, extracted so it can render both on its own
   *  (default view) and below a finished mission's detail view. */
  const composer = (
    <MissionComposer
      formRef={composerRef}
      agents={agents}
      agentsLoading={agentsLoading}
      agentsError={agentsError}
      onRetryAgents={loadAgents}
      selections={selections}
      onSelectionChange={setSelection}
      includedCns={includedCns}
      onToggleIncluded={toggleIncluded}
      onSelectAllOnline={selectAllOnline}
      onClearIncluded={clearIncluded}
      selectedCount={composedTasks.length}
      hostsMissing={hostsMissing}
      hostsCapExceeded={hostsCapExceeded}
      hostsCapMessage={hostsCapMessage}
      hostsInput={hostsInput}
      hostsError={hostsError}
      onHostsInputChange={onHostsInputChange}
      reason={reason}
      reasonMissing={reasonMissing}
      onReasonChange={setReason}
      durationSec={durationSec}
      onDurationSecChange={setDurationSec}
      durationOptions={durationOptions}
      maxMissionDurationSec={maxMissionDurationSec}
      preFlightIssues={preFlightIssues}
      onDismissPreFlightIssues={() => setPreFlightIssues(null)}
      submitError={submitError}
      onSubmit={handleSubmit}
    />
  );

  /** Composer with the one-capture-at-a-time gate: while any own mission is
   *  still active, an amber hint sits above the composer and the start
   *  button is disabled (the fields stay editable — only the START gates). */
  const composerBlock = (
    <>
      {hasActiveMission && (
        <div className="mb-4 bg-amber-950/90 border border-amber-800 text-amber-300 rounded-lg px-4 py-2 text-sm">
          {t("captureBusyHint")}
        </div>
      )}
      {composer}
    </>
  );

  return (
    <div className="min-h-screen flex flex-col">
      <AppHeader
        onHome={onHome}
        onMySessions={onMySessions}
        onNewSession={onNewSession}
        onAISettings={onAISettings}
        onCapture={onCapture}
      />

      <main className="flex-1 p-6">
        <div className="max-w-5xl mx-auto">
          <CapturePageHeader
            username={user.username}
            submitting={submitting}
            startDisabled={startShortcutDisabled}
            onStartClick={handleStartClick}
            stoppableCount={stoppableCount}
            stopAllRunning={stopAllRunning}
            onStopAll={stopAll}
          />

          {/* Stop error banner */}
          {stopError && (
            <div className="mb-4 flex items-center justify-between gap-3 bg-rose-950/90 border border-rose-800 text-rose-300 rounded-lg px-4 py-2 text-sm">
              <span>{stopError}</span>
              <button
                type="button"
                onClick={() => setStopError(null)}
                title={t("dismiss")}
                className="text-rose-400 hover:text-rose-200 transition-colors"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          )}

          {/* Detail view replaces the composer while open; a failed fetch
              shows a dismissible error banner instead. */}
          {detailError ? (
            <div className="flex items-center justify-between gap-3 bg-rose-950/90 border border-rose-800 text-rose-300 rounded-lg px-4 py-2 text-sm">
              <span>{detailError}</span>
              <button
                type="button"
                onClick={() => setDetailError(null)}
                title={t("dismiss")}
                className="text-rose-400 hover:text-rose-200 transition-colors"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          ) : detailMission ? (
            <div className="space-y-6">
              {detailLoading && (
                <div className="h-5 w-5 animate-spin rounded-full border-2 border-zinc-400 border-t-transparent" />
              )}
              <MissionDetail
                mission={detailMission}
                // Per-host stops in flight for THIS mission (issue #32):
                // the detail view owns the per-host buttons, keyed by CN.
                stoppingTaskCns={
                  new Set(
                    stoppingTasks
                      .filter((s) => s.missionId === detailMission.id)
                      .map((s) => s.agentCn),
                  )
                }
                onStopTask={stopTaskOne}
                onOpenSession={onLoadSession}
                onNewMission={newMission}
                // The live stream saw the mission go terminal: refresh so
                // the detail + list pick up the final state, session id and
                // per-host counters.
                onTerminal={() => void loadMissions()}
                onBack={() => {
                  setDetailMission(null);
                  setDetailError(null);
                }}
              />
              {/* A finished mission keeps the composer right below it — the
                  next capture starts without hunting for the entry point. */}
              {isTerminalMissionState(detailMission.state) && composerBlock}
            </div>
          ) : (
            <>
              {composerBlock}

              {/* Missions list */}
              <section className="mt-8">
                <h3 className="text-lg font-semibold text-zinc-100 mb-3">
                  {t("captureMissionsTitle")}
                </h3>
                <MissionsList
                  missions={missions}
                  loading={missionsLoading}
                  error={missionsError}
                  stoppingId={stoppingId}
                  onStop={stopOne}
                  onOpen={openDetail}
                  onOpenSession={onLoadSession}
                  onRetry={() => void loadMissions()}
                />
              </section>
            </>
          )}
        </div>
      </main>
    </div>
  );
}
