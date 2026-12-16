/**
 * Live Capture page (milestone A): agents + click-path mission composer,
 * the user's own missions list, stop controls, and the mission detail view
 * (live graph placeholder — milestone B wires the SSE stream).
 */

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type MouseEvent,
} from "react";
import {
  CaptureApiError,
  createMission,
  fetchCaptureAgents,
  fetchMission,
  fetchMissions,
  stopMission,
  stopMissionTask,
} from "@/api/capture.api";
import type {
  CaptureAgentOut,
  MissionCreateRequest,
  MissionOut,
  MissionTaskIn,
  PreFlightIssue,
} from "@/types/capture.types";
import { AppHeader } from "@/components/auth/AppHeader";
import {
  AgentCard,
  EMPTY_HOST_SELECTION,
  type HostSelection,
} from "@/components/capture/AgentCard";
import { MissionsList } from "@/components/capture/MissionsList";
import { MissionDetail } from "@/components/capture/MissionDetail";
import {
  isMissionStoppable,
  parseHostsInput,
  StopButton,
} from "@/components/capture/capture-status";
import { isTerminalMissionState } from "@/lib/mission-topology";
import { useAuthStore } from "@/stores/auth.store";
import { useConfigStore } from "@/stores/config.store";
import { useI18n } from "@/i18n";
import { Loader2, Radio, X } from "lucide-react";

/**
 * Duration dropdown candidates (minutes), filtered to the deployment's
 * configured cap (GET /api/config maxMissionDurationSec — read from the
 * config store, 900 fallback for older backends). The backend
 * re-validates either way.
 */
const DURATION_CANDIDATES_MIN = [1, 2, 5, 10, 15, 30, 45, 60];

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

  /** Dropdown choices (minutes) filtered to the deployment cap. A
   *  degenerate cap below one minute offers the cap itself so the
   *  dropdown is never empty and the selected value never exceeds it. */
  const durationCandidates = DURATION_CANDIDATES_MIN.filter(
    (m) => m * 60 <= maxMissionDurationSec,
  );
  const durationOptions =
    durationCandidates.length > 0
      ? durationCandidates
      : [maxMissionDurationSec / 60];

  // ── Agents (registry) ────────────────────────────────────────
  const [agents, setAgents] = useState<CaptureAgentOut[]>([]);
  const [agentsLoading, setAgentsLoading] = useState(true);
  const [agentsError, setAgentsError] = useState<string | null>(null);

  // ── Missions (own list) ──────────────────────────────────────
  const [missions, setMissions] = useState<MissionOut[]>([]);
  const [missionsLoading, setMissionsLoading] = useState(true);
  const [missionsError, setMissionsError] = useState<string | null>(null);

  // ── Mission composer ─────────────────────────────────────────
  const [selections, setSelections] = useState<Record<string, HostSelection>>({});
  /**
   * Hosts included in the next mission (row checkboxes), keyed by the
   * stable agent CN. NEVER reset on agent refetches: a registry refresh
   * keeps every pick; an included host that later flips offline stays
   * included but is skipped while offline (its checkbox can still be
   * unchecked). Stale CNs of hosts removed from the registry are
   * harmless — task composition iterates the live agent list.
   */
  const [includedCns, setIncludedCns] = useState<Set<string>>(() => new Set<string>());
  const [hostsInput, setHostsInput] = useState("");
  const [hostsError, setHostsError] = useState<"invalid" | "mixedFamily" | null>(null);
  const [reason, setReason] = useState("");
  const [durationSec, setDurationSec] = useState(durationOptions[durationOptions.length - 1] * 60);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  /** Per-host pre-flight failures of the last create attempt (the 400
   *  detail list) — dismissible panel; null = show nothing. */
  const [preFlightIssues, setPreFlightIssues] = useState<PreFlightIssue[] | null>(null);
  /** UX pre-check flags for the topbar "Start mission" click: red-highlight
   *  the mandatory input that blocked the start (empty capture name / no
   *  host selected) instead of silently no-oping. Cleared as soon as the
   *  user edits the field again; the authoritative validation stays in the
   *  form's canSubmit/handleSubmit path. */
  const [reasonMissing, setReasonMissing] = useState(false);
  const [hostsMissing, setHostsMissing] = useState(false);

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

  const setSelection = (cn: string, next: HostSelection) => {
    setSelections((prev) => ({ ...prev, [cn]: next }));
  };

  const toggleIncluded = (cn: string, next: boolean) => {
    setHostsMissing(false);
    setIncludedCns((prev) => {
      const nextSet = new Set(prev);
      if (next) nextSet.add(cn);
      else nextSet.delete(cn);
      return nextSet;
    });
  };

  /** "Select all": include every currently-online agent (hosts already
   *  included — even offline ones — are kept). */
  const selectAllOnline = () => {
    setHostsMissing(false);
    setIncludedCns((prev) => {
      const nextSet = new Set(prev);
      for (const agent of agents) {
        if (agent.status === "online") nextSet.add(agent.cn);
      }
      return nextSet;
    });
  };

  const clearIncluded = () => {
    setHostsMissing(false);
    setIncludedCns(new Set<string>());
  };

  const onHostsInputChange = (value: string) => {
    setHostsInput(value);
    const parsed = parseHostsInput(value);
    setHostsError("error" in parsed ? parsed.error : null);
  };

  const parsedHosts = parseHostsInput(hostsInput);
  const hostList = "hosts" in parsedHosts ? parsedHosts.hosts : [];

  /**
   * Per-host tasks — composed ONLY for the hosts included via the row
   * checkboxes that are currently ONLINE (offline / never-connected hosts
   * cannot start a capture; an included host that flips offline is
   * skipped until it reports online again — its checkbox stays checked
   * and its filter picks are kept). Empty selection is valid: no
   * interfaces = all approved ones (agent resolves from its allowlist),
   * no ports = no port filter (the backend derives capture_all from the
   * empty port list).
   */
  const composedTasks: MissionTaskIn[] = agents
    .filter((agent) => includedCns.has(agent.cn) && agent.status === "online")
    .map((agent) => {
      const selection = selections[agent.cn] ?? EMPTY_HOST_SELECTION;
      return {
        agent_cn: agent.cn,
        interfaces: selection.interfaces.length > 0 ? selection.interfaces : null,
        filter: {
          proto: "any" as const,
          ports: selection.ports.length > 0 ? selection.ports : null,
          hosts: hostList.length > 0 ? hostList : null,
          capture_all: selection.ports.length === 0,
        },
      };
    });

  /** Only ONE capture at a time: any own mission still in a non-terminal
   *  aggregate state (pending/running — isMissionStoppable covers exactly
   *  that set) blocks starting a new one. Task-level "starting"/"stopping"
   *  states always ride on a pending/running aggregate, so the aggregate
   *  check covers them too. Derived from `missions`, so every loadMissions
   *  refresh (mount, after create/stop, manual refresh, live terminal)
   *  re-evaluates the gate automatically. */
  const hasActiveMission = missions.some((m) => isMissionStoppable(m.state));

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

  /**
   * Mission-level hosts cap (GET /api/config maxHostsPerMission; 10
   * fallback for older backends). The backend re-validates with the same
   * cap (plain-detail 400) — the composer blocks the obvious overshoot
   * before the request and names the limit.
   */
  const hostsCapExceeded = composedTasks.length > maxHostsPerMission;
  const hostsCapMessage = t("captureHostsCapExceeded")
    .replace("{n}", String(maxHostsPerMission))
    .replace("{m}", String(composedTasks.length));

  const canSubmit =
    !submitting &&
    !hasActiveMission &&
    !hostsCapExceeded &&
    reason.trim().length > 0 &&
    hostsError == null &&
    composedTasks.length > 0;

  const handleSubmit = async () => {
    if (!canSubmit) return;
    setSubmitting(true);
    setSubmitError(null);
    setPreFlightIssues(null);
    const body: MissionCreateRequest = {
      reason: reason.trim(),
      duration_sec: durationSec,
      tasks: composedTasks,
    };
    try {
      const mission = await createMission(body);
      setMissions((prev) => [mission, ...prev]);
      setDetailMission(mission);
      void loadMissions();
    } catch (e) {
      // Per-host pre-flight 400 (issue #16): the detail was the
      // {agent_cn, reason} list — render the per-host failure panel
      // instead of the generic error. Plain-string 400s (mission-level
      // validation) keep the existing message display.
      if (e instanceof CaptureApiError && e.issues && e.issues.length > 0) {
        setPreFlightIssues(e.issues);
      } else {
        setSubmitError((e as Error).message);
      }
    } finally {
      setSubmitting(false);
    }
  };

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

  /** "New mission": drop the detail view and return to the composer,
   *  scrolled into view so the next capture starts right away. */
  const newMission = useCallback(() => {
    setDetailMission(null);
    setDetailError(null);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }, []);

  // ── "Start mission" topbar submit ────────────────────────────
  /** Ref on the composer form — the topbar "Start mission" button is the
   *  form's submit button (type="submit" form="captureComposerForm"), so
   *  it runs the exact composer submit path (handleSubmit with its full
   *  field validation). There is no separate in-card START button. */
  const composerRef = useRef<HTMLFormElement | null>(null);
  /** Bumped by the topbar click; the effect below runs after the commit
   *  so the scroll/focus lands on the settled DOM. */
  const [composerFocusTick, setComposerFocusTick] = useState(0);
  useEffect(() => {
    if (composerFocusTick === 0) return;
    const node = composerRef.current;
    if (node) {
      node.scrollIntoView({ behavior: "smooth", block: "start" });
      node
        .querySelector<HTMLElement>("input, select, textarea")
        ?.focus({ preventScroll: true });
    }
  }, [composerFocusTick]);

  /** Topbar "Start mission" click handler: a UX pre-check for the two
   *  mandatory inputs BEFORE the native submit. A missing capture name
   *  and/or zero selected hosts (same source of truth as the task
   *  composition — included AND online agents) sets the matching
   *  red-highlight flag, the composer is scrolled into view (the tick
   *  effect above), and the click's default action — the form submit —
   *  is prevented: the red highlights ARE the response (canSubmit would
   *  no-op anyway). With both preconditions satisfied nothing is
   *  prevented and the click behaves exactly as before (native submit →
   *  onSubmit → handleSubmit, the single authoritative path). The open
   *  detail stays open; the submit outcome decides what renders next. */
  const handleStartClick = (e: MouseEvent<HTMLButtonElement>) => {
    const reasonEmpty = reason.trim().length === 0;
    const noHosts = composedTasks.length === 0;
    setReasonMissing(reasonEmpty);
    setHostsMissing(noHosts);
    if (reasonEmpty || noHosts) e.preventDefault();
    setComposerFocusTick((n) => n + 1);
  };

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
    <form
      id="captureComposerForm"
      ref={composerRef}
      onSubmit={(e) => {
        e.preventDefault();
        void handleSubmit();
      }}
      className="bg-zinc-900 border border-zinc-800 rounded-lg p-5 space-y-5"
    >
      <div>
        <h3 className="text-lg font-semibold text-zinc-100">
          {t("captureNewMission")}
        </h3>
        <p className="text-xs text-zinc-500 mt-0.5">{t("captureAgentsHint")}</p>
        {/* Missing-required feedback for the topbar Start click: the red
            highlights below mark which field blocked the start, this line
            names both requirements (existing key, both languages). */}
        {(reasonMissing || hostsMissing) && (
          <p className="text-xs text-rose-400 mt-2">
            {t("captureSelectAgent")}
          </p>
        )}
      </div>

      {/* Agents */}
      {agentsLoading ? (
        <div className="text-center py-8">
          <div className="h-6 w-6 animate-spin rounded-full border-2 border-zinc-400 border-t-transparent mx-auto" />
          <p className="text-zinc-500 mt-3">{t("captureLoadingAgents")}</p>
        </div>
      ) : agentsError ? (
        <div className="text-center py-8 space-y-2">
          <p className="text-red-400">{agentsError}</p>
          <p className="text-xs text-zinc-600">{t("captureAgentsErrorHint")}</p>
          <button
            type="button"
            onClick={loadAgents}
            className="px-3 py-1.5 bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs rounded-lg transition-colors"
          >
            {t("retry")}
          </button>
        </div>
      ) : agents.length === 0 ? (
        <div className="text-center py-8">
          <Radio className="h-10 w-10 text-zinc-700 mx-auto mb-3" />
          <p className="text-zinc-500">{t("captureNoAgents")}</p>
          <p className="text-sm text-zinc-600 mt-1">{t("captureNoAgentsHint")}</p>
        </div>
      ) : (
        <div
          className={
            hostsMissing
              ? // Red outline around the whole hosts selection area while
                // the start was blocked with no host selected. The always
                // present transparent border + symmetric padding/margin
                // keep the layout identical in both states.
                "rounded-lg border border-rose-500 ring-1 ring-rose-500/40 p-2 -m-2"
              : "rounded-lg border border-transparent p-2 -m-2"
          }
        >
          {/* Bulk selection controls + the effective selected-host count
              (hosts that will actually get a task: included AND online).
              "Select all" includes every currently-online agent, "Clear
              all" empties the selection. */}
          <div className="mb-2 flex items-center justify-between gap-3">
            <p
              className={
                "text-xs " + (hostsMissing ? "text-rose-400" : "text-zinc-500")
              }
            >
              {t("captureSelectedCount")
                .replace("{n}", String(composedTasks.length))
                .replace("{m}", String(agents.length))}
            </p>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={selectAllOnline}
                title={t("captureSelectAllTitle")}
                className="px-3 py-1.5 bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs rounded-lg transition-colors"
              >
                {t("captureSelectAll")}
              </button>
              <button
                type="button"
                onClick={clearIncluded}
                className="px-3 py-1.5 bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs rounded-lg transition-colors"
              >
                {t("captureClearAll")}
              </button>
            </div>
          </div>
          {hostsCapExceeded && (
            <p className="mb-2 text-[11px] text-rose-400">{hostsCapMessage}</p>
          )}
          <div className="space-y-2">
            {agents.map((agent) => (
              <AgentCard
                key={agent.cn}
                agent={agent}
                selection={selections[agent.cn] ?? EMPTY_HOST_SELECTION}
                included={includedCns.has(agent.cn)}
                onIncludedChange={(next) => toggleIncluded(agent.cn, next)}
                onChange={(next) => setSelection(agent.cn, next)}
              />
            ))}
          </div>
        </div>
      )}

      {/* Optional IP constraints (either side — the filter's
          `hosts` matches src OR dst, one address family) */}
      <div>
        <label className="block text-xs font-medium text-zinc-400 mb-1">
          {t("captureHostsLabel")}
        </label>
        <input
          type="text"
          value={hostsInput}
          onChange={(e) => onHostsInputChange(e.target.value)}
          placeholder={t("captureHostsPlaceholder")}
          className="w-full rounded-lg bg-zinc-800 border border-zinc-700 px-3 py-2 text-sm text-zinc-200 placeholder-zinc-600 outline-none focus:border-blue-500"
        />
        {hostsError ? (
          <p className="text-[11px] text-rose-400 mt-1">
            {hostsError === "invalid"
              ? t("captureIpInvalid")
              : t("captureIpMixedFamily")}
          </p>
        ) : (
          <p className="text-[11px] text-zinc-600 mt-1">{t("captureIpHint")}</p>
        )}
      </div>

      {/* Mandatory reason + duration */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="md:col-span-2">
          <label
            className={
              "block text-xs font-medium mb-1 " +
              (reasonMissing ? "text-rose-400" : "text-zinc-400")
            }
          >
            {t("captureReasonLabel")}
          </label>
          <textarea
            value={reason}
            onChange={(e) => {
              setReason(e.target.value);
              setReasonMissing(false);
            }}
            placeholder={t("captureReasonPlaceholder")}
            rows={2}
            className={
              "w-full rounded-lg bg-zinc-800 border px-3 py-2 text-sm text-zinc-200 placeholder-zinc-600 outline-none resize-none " +
              (reasonMissing
                ? "border-rose-500 ring-1 ring-rose-500/40 focus:border-rose-500"
                : "border-zinc-700 focus:border-blue-500")
            }
          />
        </div>
        <div>
          <label className="block text-xs font-medium text-zinc-400 mb-1">
            {t("captureDurationLabel")}
          </label>
          <select
            value={durationSec}
            onChange={(e) => setDurationSec(Number(e.target.value))}
            className="w-full rounded-lg bg-zinc-800 border border-zinc-700 px-3 py-2 text-sm text-zinc-200 outline-none focus:border-blue-500"
          >
            {durationOptions.map((m) => (
              <option key={m} value={m * 60}>
                {t("captureDurationMinutes").replace("{n}", String(m))}
              </option>
            ))}
          </select>
          <p className="text-[11px] text-zinc-600 mt-1">
            {t("captureDurationMax").replace(
              "{n}",
              String(maxMissionDurationSec / 60),
            )}
          </p>
        </div>
      </div>

      {/* Create feedback only — the submit button itself lives in the top
          bar (type="submit" form="captureComposerForm") so there is exactly
          one start control for the mission. */}
      <div className="space-y-2">
        {/* Per-host pre-flight failures (issue #16): the create call was
            hard-blocked — name every host and why, dismissible. */}
        {preFlightIssues && preFlightIssues.length > 0 && (
          <div className="bg-rose-950/90 border border-rose-800 text-rose-300 rounded-lg px-4 py-3 text-sm space-y-2">
            <div className="flex items-start justify-between gap-3">
              <p className="font-medium">{t("capturePreflightTitle")}</p>
              <button
                type="button"
                onClick={() => setPreFlightIssues(null)}
                title={t("dismiss")}
                className="text-rose-400 hover:text-rose-200 transition-colors"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <ul className="space-y-1">
              {preFlightIssues.map((issue, index) => (
                <li key={`${issue.agent_cn}:${index}`} className="flex flex-wrap gap-x-2">
                  <span className="font-mono text-xs text-zinc-200">
                    {issue.agent_cn}
                  </span>
                  <span className="text-rose-200/90">{issue.reason}</span>
                </li>
              ))}
            </ul>
            <p className="text-xs text-rose-400/80">{t("capturePreflightHint")}</p>
          </div>
        )}
        {submitError && (
          <div className="bg-rose-950/90 border border-rose-800 text-rose-300 rounded-lg px-4 py-2 text-sm">
            {t("captureErrorCreate")}: {submitError}
          </div>
        )}
      </div>
    </form>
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
          {/* Page header + big STOP ALL */}
          <div className="flex items-center justify-between gap-4 mb-2">
            <div className="flex items-center gap-3">
              <Radio className="h-6 w-6 text-blue-500" />
              <h2 className="text-2xl font-bold">{t("captureTitle")}</h2>
              <span className="text-sm text-zinc-500 ml-2">
                {t("captureOperator")}: <span className="text-zinc-300">{user.username}</span>
              </span>
            </div>
            {/* [Start mission] [STOP ALL] — Start is the composer form's
                submit button (form-attribute association), so it enforces
                the exact same field requirements the in-card START button
                did; STOP ALL is the panic button. */}
            <div className="flex items-center gap-3">
              <button
                type="submit"
                form="captureComposerForm"
                onClick={handleStartClick}
                disabled={startShortcutDisabled}
                title={startShortcutDisabled ? t("captureBusyHint") : undefined}
                className={
                  startShortcutDisabled
                    ? "flex items-center gap-2 px-4 py-2 bg-blue-600/40 text-white/60 text-sm rounded-lg cursor-not-allowed"
                    : "flex items-center gap-2 px-4 py-2 bg-blue-600 hover:bg-blue-500 text-white text-sm rounded-lg transition-colors"
                }
              >
                {submitting && <Loader2 className="h-4 w-4 animate-spin" />}
                {submitting ? t("captureStarting") : t("captureStart")}
              </button>
              <StopButton
                size="lg"
                stoppable={stoppableCount > 0}
                inFlight={stopAllRunning}
                showWhenDisabled
                label={stopAllRunning ? t("captureStopping") : t("captureStopAll")}
                disabledTitle={stoppableCount === 0 ? t("captureStopAllNone") : undefined}
                onClick={stopAll}
              />
            </div>
          </div>
          <p className="text-sm text-zinc-500 mb-6">{t("captureSubtitle")}</p>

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
