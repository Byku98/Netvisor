/**
 * One-click AI analysis store (issue #45) — stateless briefings of the
 * whole capture, one stream or one node.
 *
 * POST /sessions/{id}/analyze (and the stream/node variants) create NO
 * chat and return no chat_id — the responses live here, never in the
 * chat store. A successful briefing auto-applies its Graph Highlight
 * exactly like a chat answer and refreshes the enterprise rate-limit
 * counter from rate_limit.
 */

import { create } from "zustand";
import { devtools } from "zustand/middleware";
import {
  analyzeSession as analyzeSessionApi,
  analyzeStream as analyzeStreamApi,
  analyzeNode as analyzeNodeApi,
  ApiError,
  type AnalyzeResponse,
} from "@/api/ai.api";
import { useAiStore, normalizeEdgePair, selectAiReady } from "@/stores/ai.store";
import { useUiStore } from "@/stores/ui.store";
import { logger } from "@/utils/logger";

/** Target of the analysis the panel is showing. */
type AnalysisKind = "session" | "stream" | "node";

interface AiAnalysisState {
  /** Slide-in panel visibility. */
  panelOpen: boolean;
  /** What the panel currently shows (drives the title/target line). */
  kind: AnalysisKind;
  /** Stream target (tcp.stream index) when kind === "stream". */
  streamId: number | null;
  /** Node target (topology node id — an IP) when kind === "node". */
  nodeIp: string | null;
  /** Last successful briefing, or null before the first one / after an error. */
  response: AnalyzeResponse | null;
  /** True while a briefing is in flight. */
  loading: boolean;
  /** Last analysis error detail (banner; the 429 countdown replaces it). */
  error: string | null;
  /** Retry-After seconds from a 429, or null. */
  retryAfterSeconds: number | null;
  /** True when the last call answered 401 (not signed in). */
  signedOut: boolean;

  closePanel: () => void;
  /** One-click briefing of the whole capture (opens the panel). */
  analyzeSession: (sessionId: string) => Promise<void>;
  /** One-click briefing of one TCP stream (opens the panel). */
  analyzeStream: (sessionId: string, streamId: number) => Promise<void>;
  /** One-click briefing of one node (opens the panel). */
  analyzeNode: (sessionId: string, nodeIp: string) => Promise<void>;
}

export const useAiAnalysisStore = create<AiAnalysisState>()(
  devtools((set, get) => {
    /** Shared runner: open the panel, call one analyze endpoint, land the response. */
    const run = async (
      kind: AnalysisKind,
      target: { streamId?: number; nodeIp?: string },
      call: () => Promise<AnalyzeResponse>,
    ) => {
      if (get().loading) return; // one briefing at a time
      // AI actions are frozen until a key (personal or enterprise) is ready.
      if (!selectAiReady(useAiStore.getState())) return;
      // The analysis panel owns the slide-in slot: opening it closes the chat.
      useAiStore.getState().setPanelOpen(false);
      set({
        panelOpen: true,
        kind,
        streamId: target.streamId ?? null,
        nodeIp: target.nodeIp ?? null,
        response: null,
        loading: true,
        error: null,
        retryAfterSeconds: null,
        signedOut: false,
      });
      try {
        const response = await call();
        logger.info("ai-analysis-store", "Analyze done", {
          kind,
          insights: response.insights != null,
        });
        set({ response, loading: false });
        // Auto-apply the Graph Highlight — same normalization and
        // replace-on-next semantics as a chat answer.
        const highlight = response.insights?.highlight;
        if (highlight) {
          const nodes = highlight.nodes ?? [];
          const edges = (highlight.edges ?? []).map(normalizeEdgePair);
          useUiStore
            .getState()
            .setAiHighlight(nodes.length > 0 || edges.length > 0 ? { nodes, edges } : null);
        }
        // Refresh the enterprise rate-limit counter shared with the chat panel.
        if (response.rate_limit) {
          const chatState = useAiStore.getState();
          if (chatState.aiConfig) {
            useAiStore.setState({
              aiConfig: { ...chatState.aiConfig, rateLimit: response.rate_limit },
            });
          }
        }
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) {
          logger.info("ai-analysis-store", "Analyze: not signed in");
          set({ loading: false, signedOut: true });
          return;
        }
        const detail =
          e instanceof ApiError ? e.detail : ((e as Error).message ?? "Request failed");
        logger.error("ai-analysis-store", "Analyze failed", { detail });
        set({
          loading: false,
          error: detail,
          retryAfterSeconds: e instanceof ApiError ? e.retryAfterSeconds : null,
        });
      }
    };

    return {
      panelOpen: false,
      kind: "session",
      streamId: null,
      nodeIp: null,
      response: null,
      loading: false,
      error: null,
      retryAfterSeconds: null,
      signedOut: false,

      closePanel: () => set({ panelOpen: false }),

      analyzeSession: (sessionId) =>
        run("session", {}, () => analyzeSessionApi(sessionId)),

      analyzeStream: (sessionId, streamId) =>
        run("stream", { streamId }, () => analyzeStreamApi(sessionId, streamId)),

      analyzeNode: (sessionId, nodeIp) =>
        run("node", { nodeIp }, () => analyzeNodeApi(sessionId, nodeIp)),
    };
  }),
);
