/**
 * One-click AI analysis store (issue #45) — briefings of the whole capture,
 * one stream or one node.
 *
 * Since issue #99 the analyze endpoints are chat turns: every action is
 * routed through the chat store's runAnalysisTurn(), which opens the chat
 * panel, appends the optimistic user action line + the answer there and
 * adopts the returned chat_id so the user can keep chatting. This store
 * only keeps the trigger lifecycle (in-flight `loading` + target metadata)
 * and the #98 aiReady gate.
 */

import { create } from "zustand";
import { devtools } from "zustand/middleware";
import {
  analyzeSession as analyzeSessionApi,
  analyzeStream as analyzeStreamApi,
  analyzeNode as analyzeNodeApi,
  type AnalyzeResponse,
} from "@/api/ai.api";
import { useAiStore, selectAiReady } from "@/stores/ai.store";
import { logger } from "@/utils/logger";

/** Target of the analysis. */
type AnalysisKind = "session" | "stream" | "node";

// Deterministic user action lines — mirror the backend contract (issue #99);
// the persisted user message and the optimistic chat bubble use the same text.
const ANALYZE_SESSION_LINE = "Analyze captured traffic";

interface AiAnalysisState {
  /** Last started analysis kind (drives the trigger lifecycle). */
  kind: AnalysisKind;
  /** Stream target (tcp.stream index) when kind === "stream". */
  streamId: number | null;
  /** Node target (topology node id — an IP) when kind === "node". */
  nodeIp: string | null;
  /** True while a briefing is in flight (trigger buttons' spinner/disabled). */
  loading: boolean;

  /** One-click briefing of the whole capture (appended to the chat). */
  analyzeSession: (sessionId: string) => Promise<void>;
  /** One-click briefing of one TCP stream (appended to the chat). */
  analyzeStream: (sessionId: string, streamId: number) => Promise<void>;
  /** One-click briefing of one node (appended to the chat). */
  analyzeNode: (sessionId: string, nodeIp: string) => Promise<void>;
}

export const useAiAnalysisStore = create<AiAnalysisState>()(
  devtools((set, get) => {
    /** Shared runner: gate, mark loading, hand the call to the chat store. */
    const run = async (
      kind: AnalysisKind,
      target: { streamId?: number; nodeIp?: string },
      userLine: string,
      call: (chatId: string | null) => Promise<AnalyzeResponse>,
    ) => {
      if (get().loading) return; // one briefing at a time
      const chatState = useAiStore.getState();
      // AI actions are frozen until a key (personal or enterprise) is ready.
      if (!selectAiReady(chatState)) return;
      if (chatState.sending) return; // a chat turn / analysis is already in flight
      set({
        kind,
        streamId: target.streamId ?? null,
        nodeIp: target.nodeIp ?? null,
        loading: true,
      });
      logger.info("ai-analysis-store", "Analyze start", { kind });
      try {
        await useAiStore.getState().runAnalysisTurn(userLine, call);
      } finally {
        set({ loading: false });
      }
    };

    return {
      kind: "session",
      streamId: null,
      nodeIp: null,
      loading: false,

      analyzeSession: (sessionId) =>
        run("session", {}, ANALYZE_SESSION_LINE, (chatId) =>
          analyzeSessionApi(sessionId, { chatId }),
        ),

      analyzeStream: (sessionId, streamId) =>
        run("stream", { streamId }, `Analyze stream ${streamId}`, (chatId) =>
          analyzeStreamApi(sessionId, streamId, { chatId }),
        ),

      analyzeNode: (sessionId, nodeIp) =>
        run("node", { nodeIp }, `Analyze node ${nodeIp}`, (chatId) =>
          analyzeNodeApi(sessionId, nodeIp, { chatId }),
        ),
    };
  }),
);
