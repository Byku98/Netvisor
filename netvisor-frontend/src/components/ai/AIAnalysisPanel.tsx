/**
 * One-click AI analysis panel (issue #45) — right slide-in next to the chat
 * panel (same panel grammar: drag handle to resize, slide-fade entrance).
 *
 * Stateless briefings of the whole capture, one stream or one node — the
 * responses carry no chat_id and never touch the chat store. The two panels
 * share the slide-in slot: opening one closes the other (the chat panel's
 * open path hides this panel and vice versa). Graph Highlights apply
 * automatically; the Filter Intent Apply card is the shared InsightsCard.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  Sparkles,
  Paperclip,
  Loader2,
  AlertTriangle,
  X,
} from "lucide-react";
import { useAiAnalysisStore } from "@/stores/aiAnalysis.store";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import { InsightsCard } from "@/components/ai/InsightsCard";
import { MD_CLASSES, renderMarkdown } from "@/components/ai/markdown";

/** Panel width bounds (px). */
const PANEL_MIN = 280;
const PANEL_MAX = 640;
const PANEL_DEFAULT = 380;

/** Format a token count compactly: 1234 → "1.2k". */
function formatTokens(n: number): string {
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

/** Centered notice box (sign-in prompt / empty state). */
function NoticeBox({ text }: { text: string }) {
  return (
    <div className="h-full flex flex-col items-center justify-center">
      <div className="flex items-start gap-2 text-sm text-zinc-400 bg-zinc-800/60 border border-zinc-700/60 rounded-lg p-3 max-w-[85%]">
        <AlertTriangle className="h-4 w-4 text-amber-400 shrink-0 mt-0.5" />
        <span>{text}</span>
      </div>
    </div>
  );
}

/** Right slide-in one-click analysis panel. */
export function AIAnalysisPanel() {
  const { t } = useI18n();

  const panelOpen = useAiAnalysisStore((s) => s.panelOpen);
  const closePanel = useAiAnalysisStore((s) => s.closePanel);
  const kind = useAiAnalysisStore((s) => s.kind);
  const streamId = useAiAnalysisStore((s) => s.streamId);
  const nodeIp = useAiAnalysisStore((s) => s.nodeIp);
  const response = useAiAnalysisStore((s) => s.response);
  const loading = useAiAnalysisStore((s) => s.loading);
  const error = useAiAnalysisStore((s) => s.error);
  const retryAfterSeconds = useAiAnalysisStore((s) => s.retryAfterSeconds);
  const signedOut = useAiAnalysisStore((s) => s.signedOut);

  const [width, setWidth] = useState(PANEL_DEFAULT);
  const resizing = useRef(false);

  // ── Panel resize (drag the left handle) ─────────────────────────
  const startResize = useCallback((e: React.PointerEvent) => {
    e.preventDefault();
    resizing.current = true;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  }, []);

  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      if (!resizing.current) return;
      setWidth(Math.min(PANEL_MAX, Math.max(PANEL_MIN, window.innerWidth - e.clientX)));
    };
    const onUp = () => {
      if (!resizing.current) return;
      resizing.current = false;
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
  }, []);

  if (!panelOpen) return null;

  // Target line: what this briefing covers.
  const targetLabel =
    kind === "stream"
      ? t("aiAnalyzeStream").replace("{n}", String(streamId))
      : kind === "node"
        ? t("aiAnalyzeNode").replace("{ip}", nodeIp ?? "")
        : t("aiAnalyzeSession");

  const usageTotal = response
    ? response.usage.prompt_tokens + response.usage.completion_tokens
    : 0;

  return (
    <div
      className="absolute inset-y-0 right-0 z-50 flex animate-fade-slide-in-right"
      style={{ width }}
    >
      {/* Drag handle — resize */}
      <div
        onPointerDown={startResize}
        className="w-1 shrink-0 cursor-col-resize bg-zinc-800 hover:bg-blue-500 transition-colors"
        title="Drag to resize"
      />
      <div className="flex-1 min-w-0 flex flex-col bg-zinc-900 border-l border-zinc-800 shadow-2xl">
        {/* Header */}
        <div className="flex items-center gap-2 px-4 py-3 border-b border-zinc-800 shrink-0">
          <Sparkles className="h-4 w-4 text-blue-400 shrink-0" />
          <div className="flex-1 min-w-0">
            <h3 className="font-semibold text-zinc-200 truncate">{t("aiAnalysisTitle")}</h3>
            <p className="text-[10px] text-zinc-500 truncate">{targetLabel}</p>
          </div>
          <button
            onClick={closePanel}
            className="text-zinc-500 hover:text-zinc-300 transition-colors shrink-0 active:scale-90"
            title={t("aiHidePanel")}
            aria-label={t("aiHidePanel")}
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3 min-h-0">
          {loading ? (
            <div className="h-full flex flex-col items-center justify-center gap-2 text-zinc-500 text-sm">
              <Loader2 className="h-5 w-5 animate-spin" />
              {t("aiAnalyzeThinking")}
            </div>
          ) : signedOut ? (
            <NoticeBox text={t("aiAnalyzeSignIn")} />
          ) : response ? (
            <>
              <div
                className={cn(
                  "bg-zinc-800 text-zinc-200 text-sm rounded-lg px-3 py-2 break-words",
                  MD_CLASSES,
                )}
                dangerouslySetInnerHTML={{
                  __html: renderMarkdown(response.answer_md),
                }}
              />
              {/* Usage + enterprise window chips (same grammar as the chat panel) */}
              <div className="flex flex-wrap items-center gap-x-3 text-[10px] text-zinc-500">
                <span className="flex items-center gap-1">
                  <Paperclip className="h-3 w-3" />
                  ~{formatTokens(usageTotal)} {t("aiTokens")}
                </span>
                {response.rate_limit && (
                  <span>
                    {t("aiAnalyzeRateLimit")
                      .replace("{n}", String(response.rate_limit.remaining))
                      .replace("{m}", String(response.rate_limit.limit))}
                  </span>
                )}
              </div>
              {/* Filter Intents Apply card (highlights applied automatically) */}
              {response.insights?.filter_intents &&
                response.insights.filter_intents.length > 0 && (
                  <InsightsCard
                    intents={response.insights.filter_intents}
                    dropped={response.insights.dropped ?? []}
                  />
                )}
            </>
          ) : error ? (
            null /* Error lives in the banner below — keep the body clean */
          ) : (
            <NoticeBox text={t("aiAnalyzeEmpty")} />
          )}
        </div>

        {/* Error banner (429 carries the Retry-After countdown) */}
        {error && !loading && (
          <div className="mx-4 mb-3 px-3 py-2 text-xs text-rose-300 bg-rose-950/60 border border-rose-800/60 rounded-lg flex items-start gap-1.5 shrink-0">
            <AlertTriangle className="h-3.5 w-3.5 mt-0.5 shrink-0" />
            <span>
              {retryAfterSeconds != null
                ? t("aiRateLimitHit").replace("{seconds}", String(retryAfterSeconds))
                : error}
            </span>
          </div>
        )}
      </div>
    </div>
  );
}