/**
 * Mission composer state hook — host inclusion/filter drafts, IP
 * constraints, mandatory reason + duration, submit flow (including
 * per-host pre-flight errors), and the topbar Start pre-check/scroll-focus.
 */

import { useEffect, useRef, useState, type MouseEvent } from "react";
import { CaptureApiError, createMission } from "@/api/capture.api";
import type {
  CaptureAgentOut,
  MissionCreateRequest,
  MissionOut,
  MissionTaskIn,
  PreFlightIssue,
} from "@/types/capture.types";
import {
  EMPTY_HOST_SELECTION,
  type HostSelection,
} from "@/components/capture/AgentCard";
import { parseHostsInput } from "@/components/capture/capture-status";
import { useI18n } from "@/i18n";

/**
 * Duration dropdown candidates (minutes), filtered to the deployment's
 * configured cap (GET /api/config maxMissionDurationSec — read from the
 * config store, 900 fallback for older backends). The backend
 * re-validates either way.
 */
const DURATION_CANDIDATES_MIN = [1, 2, 5, 10, 15, 30, 45, 60];

interface UseMissionComposerOptions {
  agents: CaptureAgentOut[];
  /** Any own mission still in a non-terminal state — blocks starting a new one. */
  hasActiveMission: boolean;
  maxMissionDurationSec: number;
  maxHostsPerMission: number;
  /** Called after a successful create with the new mission. */
  onMissionCreated: (mission: MissionOut) => void;
}

export function useMissionComposer({
  agents,
  hasActiveMission,
  maxMissionDurationSec,
  maxHostsPerMission,
  onMissionCreated,
}: UseMissionComposerOptions) {
  const { t } = useI18n();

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
  const [reason, setReasonValue] = useState("");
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

  const setReason = (value: string) => {
    setReasonValue(value);
    setReasonMissing(false);
  };

  /** Clear the composer back to its initial state — called when the user
   *  starts a new capture from a finished mission (issue #53). */
  const resetComposer = () => {
    setSelections({});
    setIncludedCns(new Set<string>());
    setHostsInput("");
    setHostsError(null);
    setReasonValue("");
    setDurationSec(durationOptions[durationOptions.length - 1] * 60);
    setSubmitError(null);
    setPreFlightIssues(null);
    setReasonMissing(false);
    setHostsMissing(false);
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
      onMissionCreated(mission);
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
   *  effect above), and the click's default action — the form submit — is
   *  prevented: the red highlights ARE the response (canSubmit would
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

  return {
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
  };
}
