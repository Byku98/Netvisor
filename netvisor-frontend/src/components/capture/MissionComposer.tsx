/**
 * Mission composer form — agent/host selection, optional IP constraints,
 * mandatory reason + duration, and create feedback. Purely presentational:
 * all state lives in CapturePage.
 */

import type { RefObject } from "react";
import type {
  CaptureAgentOut,
  PreFlightIssue,
} from "@/types/capture.types";
import {
  AgentCard,
  EMPTY_HOST_SELECTION,
  type HostSelection,
} from "@/components/capture/AgentCard";
import { useI18n } from "@/i18n";
import { Radio, X } from "lucide-react";

interface MissionComposerProps {
  formRef: RefObject<HTMLFormElement | null>;
  agents: CaptureAgentOut[];
  agentsLoading: boolean;
  agentsError: string | null;
  onRetryAgents: () => void;
  selections: Record<string, HostSelection>;
  onSelectionChange: (cn: string, next: HostSelection) => void;
  includedCns: Set<string>;
  onToggleIncluded: (cn: string, next: boolean) => void;
  onSelectAllOnline: () => void;
  onClearIncluded: () => void;
  /** Effective selected-host count (included AND online). */
  selectedCount: number;
  hostsMissing: boolean;
  hostsCapExceeded: boolean;
  hostsCapMessage: string;
  hostsInput: string;
  hostsError: "invalid" | "mixedFamily" | null;
  onHostsInputChange: (value: string) => void;
  reason: string;
  reasonMissing: boolean;
  onReasonChange: (value: string) => void;
  durationSec: number;
  onDurationSecChange: (value: number) => void;
  durationOptions: number[];
  maxMissionDurationSec: number;
  preFlightIssues: PreFlightIssue[] | null;
  onDismissPreFlightIssues: () => void;
  submitError: string | null;
  onSubmit: () => Promise<void>;
}

export function MissionComposer({
  formRef,
  agents,
  agentsLoading,
  agentsError,
  onRetryAgents,
  selections,
  onSelectionChange,
  includedCns,
  onToggleIncluded,
  onSelectAllOnline,
  onClearIncluded,
  selectedCount,
  hostsMissing,
  hostsCapExceeded,
  hostsCapMessage,
  hostsInput,
  hostsError,
  onHostsInputChange,
  reason,
  reasonMissing,
  onReasonChange,
  durationSec,
  onDurationSecChange,
  durationOptions,
  maxMissionDurationSec,
  preFlightIssues,
  onDismissPreFlightIssues,
  submitError,
  onSubmit,
}: MissionComposerProps) {
  const { t } = useI18n();

  return (
    <form
      id="captureComposerForm"
      ref={formRef}
      onSubmit={(e) => {
        e.preventDefault();
        void onSubmit();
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
            onClick={onRetryAgents}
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
                .replace("{n}", String(selectedCount))
                .replace("{m}", String(agents.length))}
            </p>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onSelectAllOnline}
                title={t("captureSelectAllTitle")}
                className="px-3 py-1.5 bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs rounded-lg transition-colors"
              >
                {t("captureSelectAll")}
              </button>
              <button
                type="button"
                onClick={onClearIncluded}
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
                onIncludedChange={(next) => onToggleIncluded(agent.cn, next)}
                onChange={(next) => onSelectionChange(agent.cn, next)}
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
            onChange={(e) => onReasonChange(e.target.value)}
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
            onChange={(e) => onDurationSecChange(Number(e.target.value))}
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
                onClick={onDismissPreFlightIssues}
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
}
