/** Shared live-capture status rendering, formatting helpers, and the shared
 *  mission action buttons (StopButton, SessionCta). */

import type {
  MissionFilter,
  MissionOut,
  MissionState,
  MissionTaskDetail,
  MissionTaskOut,
  MissionTaskState,
} from "@/types/capture.types";
import { useI18n, type TKey } from "@/i18n";
import { TERMINAL_MISSION_STATES as TERMINAL_TASK_STATES } from "@/lib/mission-topology";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  FolderOpen,
  Loader2,
  Square,
  XCircle,
} from "lucide-react";
import { cn } from "@/lib/utils";

/**
 * Visual config per state. Colors follow the app's chip conventions
 * (bg-*-950/70 + text-*-300 — both remap correctly in light mode via
 * index.css). Mission and task states share the same vocabulary; the
 * NV-internal starting/stopping states only ever appear on tasks.
 */
const STATE_STYLES: Record<
  MissionTaskState,
  { labelKey: TKey; icon: typeof Clock; classes: string; pulse?: boolean; spin?: boolean }
> = {
  pending: {
    labelKey: "missionStatePending",
    icon: Clock,
    classes: "bg-zinc-800/80 text-zinc-400",
  },
  starting: {
    labelKey: "missionStateStarting",
    icon: Loader2,
    classes: "bg-cyan-950/70 text-cyan-300",
    spin: true,
  },
  running: {
    labelKey: "missionStateRunning",
    icon: Activity,
    classes: "bg-emerald-950/70 text-emerald-300",
    pulse: true,
  },
  stopping: {
    labelKey: "missionStateStopping",
    icon: Loader2,
    classes: "bg-amber-950/70 text-amber-300",
    spin: true,
  },
  completed: {
    labelKey: "missionStateCompleted",
    icon: CheckCircle2,
    classes: "bg-emerald-950/70 text-emerald-300",
  },
  stopped: {
    labelKey: "missionStateStopped",
    icon: Square,
    classes: "bg-zinc-800/80 text-zinc-300",
  },
  orphaned: {
    labelKey: "missionStateOrphaned",
    icon: AlertTriangle,
    classes: "bg-orange-950/70 text-orange-300",
  },
  failed: {
    labelKey: "missionStateFailed",
    icon: XCircle,
    classes: "bg-rose-950/70 text-rose-300",
  },
};

/** Mission states that can still be stopped (everything non-terminal). */
export function isMissionStoppable(state: MissionState): boolean {
  return state === "pending" || state === "running";
}

/**
 * True when a stop has ALREADY been requested for this mission: the
 * aggregate stays running/pending until the agent confirms, but every
 * task sits in the NV-internal "stopping" state (or went terminal).
 * Used to disable duplicate stop requests. Tasks share the mission state
 * machine's terminal vocabulary (§3), so TERMINAL_TASK_STATES is the
 * canonical set from mission-topology.ts imported under the task name.
 */
export function isMissionStopRequested(mission: MissionOut): boolean {
  return (
    isMissionStoppable(mission.state) &&
    mission.tasks.length > 0 &&
    mission.tasks.every(
      (task) => task.state === "stopping" || TERMINAL_TASK_STATES.has(task.state),
    )
  );
}

/** Colored status chip for a mission or task state. */
export function StateChip({
  state,
  className,
}: {
  state: MissionTaskState;
  className?: string;
}) {
  const { t } = useI18n();
  const style = STATE_STYLES[state] ?? STATE_STYLES.pending;
  const Icon = style.icon;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium",
        style.classes,
        className,
      )}
    >
      <Icon className={cn("h-3 w-3", style.spin && "animate-spin")} />
      {style.pulse && (
        <span className="relative flex h-1.5 w-1.5">
          <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-current opacity-60" />
          <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-current" />
        </span>
      )}
      {t(style.labelKey)}
    </span>
  );
}

/**
 * Shared mission Stop control — one clean solid-rose danger button used by
 * the page-level STOP ALL, the missions list rows and the detail view
 * (only size differs). Replaces the earlier translucent/disabled variants
 * that read as a stray "box" in the UI. TEXT-ONLY by design (user request):
 * no icon, no spinner — the "Stopping..." label alone signals the in-flight
 * state. Non-stoppable missions render nothing by default — a
 * permanently-disabled ghost button is noise; the page-level STOP ALL opts
 * out of that with showWhenDisabled.
 *
 * Per-host variant (issue #32): `label` + `inFlightLabel` rename both
 * states ("Stop host" / "Stopping host...") and `confirmTitle` swaps the
 * ready-state tooltip — the mission-level confirm text would read wrong
 * on a single-host row.
 */
export function StopButton({
  stoppable,
  inFlight,
  onClick,
  size = "sm",
  showWhenDisabled = false,
  label,
  inFlightLabel,
  confirmTitle,
  disabledTitle,
}: {
  /** Whether the mission can still be stopped (pending/running). */
  stoppable: boolean;
  /** Stop request in flight — label switches to "Stopping...", button disabled. */
  inFlight: boolean;
  onClick: () => void;
  /** sm = list rows / detail view, lg = page-level STOP ALL. */
  size?: "sm" | "lg";
  /** Keep the button visible (disabled) when there is nothing to stop. */
  showWhenDisabled?: boolean;
  /** Label override (e.g. STOP ALL); defaults to Stop / Stopping... */
  label?: string;
  /** In-flight label override; defaults to captureStopping (or `label`). */
  inFlightLabel?: string;
  /** Ready-state tooltip override (per-host stop names its scope);
   *  defaults to captureStopConfirm. */
  confirmTitle?: string;
  /** Tooltip for the disabled state (e.g. "No active missions to stop"). */
  disabledTitle?: string;
}) {
  const { t } = useI18n();
  if (!showWhenDisabled && !stoppable && !inFlight) return null;
  const disabled = !stoppable || inFlight;
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title={
        !stoppable
          ? disabledTitle ?? t("captureStopTerminal")
          : inFlight
            ? inFlightLabel ?? t("captureStopping")
            : confirmTitle ?? t("captureStopConfirm")
      }
      className={cn(
        "flex items-center gap-1.5 rounded-lg font-medium bg-rose-600 text-white",
        "transition-colors enabled:hover:bg-rose-500",
        "disabled:opacity-40 disabled:cursor-not-allowed",
        size === "lg" ? "px-4 py-2 text-sm" : "px-2.5 py-1.5 text-xs",
      )}
    >
      {inFlight
        ? inFlightLabel ?? label ?? t("captureStopping")
        : label ?? t("captureStop")}
    </button>
  );
}

/** Prominent "browse the captured traffic" CTA for a finalized mission —
 *  the finished session is one obvious click away. */
export function SessionCta({
  sessionId,
  onOpen,
  className,
}: {
  sessionId: string;
  onOpen: (sessionId: string) => void;
  className?: string;
}) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      onClick={() => onOpen(sessionId)}
      className={cn(
        "flex items-center justify-center gap-2 px-4 py-2.5 bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium rounded-lg transition-colors",
        className,
      )}
    >
      <FolderOpen className="h-4 w-4 shrink-0" />
      {t("browseCapturedTraffic")}
      <ArrowRight className="h-4 w-4 shrink-0" />
    </button>
  );
}

/** Format bytes to a human-readable string (app-local convention). */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

/** Localized datetime for mission timestamps (empty-safe). */
export function formatDateTime(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleString();
}

/** Bare-IP + single-address-family validation (backend _validate_hosts). */
export function parseHostsInput(
  input: string,
): { hosts: string[] } | { error: "invalid" | "mixedFamily" } {
  const entries = input
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
  if (entries.length === 0) return { hosts: [] };
  const ipv4 = /^\d{1,3}(\.\d{1,3}){3}$/;
  let sawV4 = false;
  let sawV6 = false;
  for (const host of entries) {
    if (host.includes("/")) return { error: "invalid" };
    if (ipv4.test(host)) {
      sawV4 = true;
    } else if (host.includes(":")) {
      sawV6 = true;
    } else {
      return { error: "invalid" };
    }
  }
  if (sawV4 && sawV6) return { error: "mixedFamily" };
  return { hosts: entries };
}

/** Localized labels (and clarifying tooltips) for the known
 *  agent-reported counter keys. */
const COUNTER_LABELS: Array<{
  key: keyof MissionTaskDetail;
  labelKey: TKey;
  hintKey?: TKey;
}> = [
  { key: "packets", labelKey: "counterPackets" },
  { key: "bytes", labelKey: "counterBytes", hintKey: "counterBytesAgentHint" },
  { key: "chunks_sent", labelKey: "counterChunksSent" },
  { key: "chunks_acked", labelKey: "counterChunksAcked" },
  { key: "chunks_buffered", labelKey: "counterChunksBuffered" },
  { key: "chunks_dropped", labelKey: "counterChunksDropped" },
];

/**
 * One per-host task line (used in the missions list and the detail view).
 * The detail view additionally wires the per-host stop (issue #32): a
 * small StopButton next to the state chip for tasks that can still be
 * stopped (starting/running — the backend answers 409 for a terminal
 * task, so the control only shows when it can succeed). The missions
 * list renders rows WITHOUT the stop props: no per-host control there,
 * the list keeps its whole-mission StopButton only.
 */
export function TaskRow({
  task,
  stopping = false,
  onStopTask,
}: {
  task: MissionTaskOut;
  /** Per-host stop request in flight for THIS task (button in-flight). */
  stopping?: boolean;
  /** Request a stop for this host's task ONLY (issue #32). Absent in the
   *  missions list — per-host stops are a detail-view control. */
  onStopTask?: (agentCn: string) => void;
}) {
  const { t } = useI18n();
  const taskStoppable =
    onStopTask != null &&
    (task.state === "starting" || task.state === "running");
  return (
    <div className="rounded-lg bg-zinc-800/50 border border-zinc-700/50 p-3 space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-medium text-zinc-200 truncate">
          {task.agent_cn}
        </span>
        <div className="flex items-center gap-2">
          {taskStoppable && (
            <StopButton
              stoppable
              inFlight={stopping}
              label={t("captureStopTask")}
              inFlightLabel={t("captureStoppingTask")}
              confirmTitle={t("captureStopTaskTitle")}
              onClick={() => onStopTask?.(task.agent_cn)}
            />
          )}
          <StateChip state={task.state} />
        </div>
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-zinc-500">
        <span>
          {t("captureInterfacesTitle")}:{" "}
          <span className="text-zinc-300">
            {task.interfaces?.length ? task.interfaces.join(", ") : "—"}
          </span>
        </span>
        <span>
          {t("captureFilter")}: <FilterSummary filter={task.filter_json} />
        </span>
      </div>
      {task.detail && <TaskDetailRows detail={task.detail} />}
    </div>
  );
}

/** One-line human summary of a structured mission filter. */
export function FilterSummary({ filter }: { filter: MissionFilter }) {
  const { t } = useI18n();
  const parts: string[] = [];
  if (filter.proto !== "any") parts.push(filter.proto.toUpperCase());
  if (filter.capture_all) parts.push(t("captureAll"));
  if (!filter.capture_all && filter.ports?.length) {
    parts.push(`${t("captureFilterPorts")}: ${filter.ports.join(", ")}`);
  }
  if (filter.hosts?.length) {
    parts.push(`${t("captureFilterHosts")}: ${filter.hosts.join(", ")}`);
  }
  return <span>{parts.length > 0 ? parts.join(" · ") : "—"}</span>;
}

/** Agent-reported per-host record: closing counters, refusal and/or a
 *  plain dialer note (e.g. the arm-phase failure "did not arm within {N}s"). */
export function TaskDetailRows({ detail }: { detail: MissionTaskDetail }) {
  const { t } = useI18n();
  const rows = COUNTER_LABELS.filter((c) => typeof detail[c.key] === "number").map(
    (c) => ({
      label: t(c.labelKey),
      title: c.hintKey ? t(c.hintKey) : undefined,
      value:
        c.key === "bytes"
          ? formatBytes(detail[c.key] as number)
          : String(detail[c.key]),
    }),
  );
  const refuse =
    typeof detail.refuse_code === "string" && detail.refuse_code.length > 0
      ? { code: detail.refuse_code, detail: detail.refuse_detail }
      : null;
  const note =
    typeof detail.detail === "string" && detail.detail.length > 0
      ? detail.detail
      : null;
  if (rows.length === 0 && !refuse && !note) return null;
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px]">
      {rows.map((r) => (
        <span key={r.label} className="text-zinc-500" title={r.title}>
          {r.label}: <span className="text-zinc-300">{r.value}</span>
        </span>
      ))}
      {refuse && (
        <span className="text-rose-400">
          {t("counterRefuseCode")}: {refuse.code}
          {typeof refuse.detail === "string" && refuse.detail.length > 0
            ? ` — ${refuse.detail}`
            : ""}
        </span>
      )}
      {note && <span className="text-zinc-500">{note}</span>}
    </div>
  );
}
