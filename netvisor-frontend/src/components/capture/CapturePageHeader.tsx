/**
 * Live Capture page header: title, operator, Start mission + STOP ALL
 * controls, and the subtitle.
 */

import type { MouseEvent } from "react";
import { StopButton } from "@/components/capture/capture-status";
import { useI18n } from "@/i18n";
import { Loader2, Radio } from "lucide-react";

interface CapturePageHeaderProps {
  username: string;
  submitting: boolean;
  startDisabled: boolean;
  onStartClick: (e: MouseEvent<HTMLButtonElement>) => void;
  stoppableCount: number;
  stopAllRunning: boolean;
  onStopAll: () => void;
}

export function CapturePageHeader({
  username,
  submitting,
  startDisabled,
  onStartClick,
  stoppableCount,
  stopAllRunning,
  onStopAll,
}: CapturePageHeaderProps) {
  const { t } = useI18n();

  return (
    <>
      {/* Page header + big STOP ALL */}
      <div className="flex items-center justify-between gap-4 mb-2">
        <div className="flex items-center gap-3">
          <Radio className="h-6 w-6 text-blue-500" />
          <h2 className="text-2xl font-bold">{t("captureTitle")}</h2>
          <span className="text-sm text-zinc-500 ml-2">
            {t("captureOperator")}: <span className="text-zinc-300">{username}</span>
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
            onClick={onStartClick}
            disabled={startDisabled}
            title={startDisabled ? t("captureBusyHint") : undefined}
            className={
              startDisabled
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
            onClick={onStopAll}
          />
        </div>
      </div>
      <p className="text-sm text-zinc-500 mb-6">{t("captureSubtitle")}</p>
    </>
  );
}
