/**
 * AI assistant store — chat panel state, AI config, personal key management.
 *
 * Chat is non-streaming: sendQuestion() posts the question (+ focus hints from
 * ui.store) and appends the whole answer when it arrives. One-click analyze
 * actions (issue #99) run through runAnalysisTurn() so their exchanges land in
 * the same chat.
 */

import { create } from "zustand";
import { devtools } from "zustand/middleware";
import {
  askQuestion,
  deleteChatById,
  deletePersonalKey,
  exportChatById as exportChatByIdApi,
  fetchAiConfig,
  savePersonalKey,
  ApiError,
  type AiConfig,
  type AnalyzeResponse,
  type AskResponse,
  type ContextBlock,
  type FocusHints,
  type Insights,
  type KeyPayload,
} from "@/api/ai.api";
import { useUiStore } from "@/stores/ui.store";
import { logger } from "@/utils/logger";

/** One chat message. AI answers carry the context manifest + token usage. */
export interface AiMessage {
  id: string;
  role: "user" | "assistant";
  /** Markdown content (user messages are plain text). */
  content: string;
  /** Context blocks sent to the LLM for this answer (assistant only). */
  context?: ContextBlock[];
  /** Token usage for this answer (assistant only). */
  usage?: { promptTokens: number; completionTokens: number };
  /** Structured Insight (Graph Highlight + Filter Intents), or null. */
  insights?: Insights | null;
  ts: number;
}

interface AiState {
  /** Chat panel visibility. */
  panelOpen: boolean;
  /** Chat history (oldest first). */
  messages: AiMessage[];
  /** True while awaiting an answer. */
  sending: boolean;
  /** Last ask error (shown as a banner above the input). */
  error: string | null;
  /** Retry-After seconds from a 429, or null. */
  retryAfterSeconds: number | null;

  /** Chat the panel is viewing; null = fresh unsaved chat (next send creates one). */
  currentChatId: string | null;

  /** GET /ai/config result, or null before the first load. */
  aiConfig: AiConfig | null;
  configStatus: "idle" | "loading" | "loaded" | "error";
  /** True when /ai/config returned 401 (not signed in). */
  signedOut: boolean;

  /** Saving / removing the personal key. */
  keyBusy: boolean;
  /** Last key-management error. */
  keyError: string | null;

  togglePanel: () => void;
  setPanelOpen: (open: boolean) => void;
  clearMessages: () => void;
  /** Start a fresh unsaved chat: the next send auto-creates one server-side. */
  newChat: () => void;
  /** Delete a chat server-side; if it was current, fall back to a fresh chat. */
  deleteChat: (chatId: string) => Promise<boolean>;
  /** Download one chat as a markdown file. */
  exportChatById: (chatId: string) => Promise<void>;
  /** Load (or reload) the AI config. */
  loadConfig: () => Promise<void>;
  /** Clear the cached AI config (logout — prevents a previous user's mode leaking). */
  resetConfig: () => void;
  /** Send a question about the session's capture. */
  sendQuestion: (sessionId: string, question: string, focus: FocusHints | null) => Promise<void>;
  /**
   * Run a one-click analysis as a normal chat turn (issue #99): opens the
   * chat panel, appends the optimistic user action line, calls the analyze
   * endpoint with the current chat id (null = new chat), appends the answer
   * and adopts the returned chat_id for continued chatting.
   */
  runAnalysisTurn: (
    userLine: string,
    call: (chatId: string | null) => Promise<AnalyzeResponse>,
  ) => Promise<void>;
  /** Save the personal key; returns true on success. */
  saveKey: (payload: KeyPayload) => Promise<boolean>;
  /** Remove the personal key; returns true on success. */
  removeKey: () => Promise<boolean>;
}

let messageSeq = 0;
function nextMessageId(): string {
  messageSeq += 1;
  return `ai-msg-${Date.now()}-${messageSeq}`;
}

/**
 * True when an AI key is usable for the current user (enterprise mode or a
 * saved personal key). Gates the one-click analyze/explain triggers.
 */
export function selectAiReady(state: {
  aiConfig: AiConfig | null;
  configStatus: AiState["configStatus"];
  signedOut: boolean;
}): boolean {
  return (
    state.configStatus === "loaded" &&
    !state.signedOut &&
    (state.aiConfig?.mode === "enterprise" || state.aiConfig?.mode === "personal")
  );
}

/**
 * Normalize an AI edge pair to the direction-normalized "min-max" edge id
 * form used by the topology (AI sends IP pairs in arbitrary order; the
 * backend builds edge ids as min(src, dst)-max(src, dst)).
 */
export function normalizeEdgePair(pair: [string, string]): [string, string] {
  const [a, b] = pair;
  return a <= b ? [a, b] : [b, a];
}

/**
 * Apply an answer's side effects: auto-apply its Graph Highlight (replaces
 * any previous one — design: highlights are automatic, filters are not) and
 * refresh the enterprise rate-limit counter from the response.
 */
function applyAnswerEffects(
  insights: Insights | null | undefined,
  rateLimit: { limit: number; remaining: number } | null | undefined,
  get: () => AiState,
  set: (partial: Partial<AiState>) => void,
): void {
  // Edge pairs are normalized FE-side to the "min-max" edge id form;
  // unknown ids are skipped later, in the graph layer.
  const highlight = insights?.highlight;
  if (highlight) {
    const nodes = highlight.nodes ?? [];
    const edges = (highlight.edges ?? []).map(normalizeEdgePair);
    useUiStore
      .getState()
      .setAiHighlight(nodes.length > 0 || edges.length > 0 ? { nodes, edges } : null);
  }
  if (rateLimit) {
    const config = get().aiConfig;
    if (config) set({ aiConfig: { ...config, rateLimit } });
  }
}

export const useAiStore = create<AiState>()(
  devtools((set, get) => ({
    panelOpen: false,
    messages: [],
    sending: false,
    error: null,
    retryAfterSeconds: null,

    currentChatId: null,

    aiConfig: null,
    configStatus: "idle",
    signedOut: false,

    keyBusy: false,
    keyError: null,

    togglePanel: () => {
      const open = !get().panelOpen;
      set({ panelOpen: open });
      // Load the config on first open (and refresh on re-open).
      if (open && get().configStatus !== "loading") {
        void get().loadConfig();
      }
    },

    setPanelOpen: (open) => {
      set({ panelOpen: open });
      if (open && get().configStatus !== "loading") {
        void get().loadConfig();
      }
    },

    clearMessages: () => set({ messages: [], error: null, retryAfterSeconds: null }),

    newChat: () =>
      set({
        currentChatId: null,
        messages: [],
        error: null,
        retryAfterSeconds: null,
      }),

    deleteChat: async (chatId) => {
      try {
        await deleteChatById(chatId);
        logger.info("ai-store", "Chat deleted", { chatId });
        if (get().currentChatId === chatId) get().newChat();
        return true;
      } catch (e) {
        const detail =
          e instanceof ApiError ? e.detail : (e as Error).message ?? "Request failed";
        logger.error("ai-store", "Delete chat failed", { detail });
        set({ error: detail });
        return false;
      }
    },

    exportChatById: async (chatId) => {
      try {
        await exportChatByIdApi(chatId);
      } catch (e) {
        const detail =
          e instanceof ApiError ? e.detail : (e as Error).message ?? "Request failed";
        logger.error("ai-store", "Chat export failed", { detail });
        set({ error: detail });
      }
    },

    resetConfig: () => {
      set({ aiConfig: null, configStatus: "idle", signedOut: false });
    },

    loadConfig: async () => {
      if (get().configStatus === "loading") return;
      set({ configStatus: "loading", signedOut: false });
      try {
        const config = await fetchAiConfig();
        logger.info("ai-store", "AI config loaded", { mode: config.mode });
        set({ aiConfig: config, configStatus: "loaded", signedOut: false });
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) {
          logger.info("ai-store", "AI config: not signed in");
          set({ aiConfig: null, configStatus: "loaded", signedOut: true });
        } else {
          logger.error("ai-store", "AI config load failed", e);
          set({ aiConfig: null, configStatus: "error", signedOut: false });
        }
      }
    },

    sendQuestion: async (sessionId, question, focus) => {
      const trimmed = question.trim();
      if (!trimmed || get().sending) return;
      const userMessage: AiMessage = {
        id: nextMessageId(),
        role: "user",
        content: trimmed,
        ts: Date.now(),
      };
      set((state) => ({
        messages: [...state.messages, userMessage],
        sending: true,
        error: null,
        retryAfterSeconds: null,
      }));
      try {
        const chatId = get().currentChatId;
        const response: AskResponse = await askQuestion(sessionId, {
          question: trimmed,
          focus,
          chat_id: chatId,
        });
        const assistantMessage: AiMessage = {
          id: nextMessageId(),
          role: "assistant",
          content: response.answer_md,
          context: response.context,
          usage: {
            promptTokens: response.usage.prompt_tokens,
            completionTokens: response.usage.completion_tokens,
          },
          insights: response.insights ?? null,
          ts: Date.now(),
        };
        set((state) => ({
          messages: [...state.messages, assistantMessage],
          sending: false,
          currentChatId: response.chat_id,
        }));
        applyAnswerEffects(response.insights, response.rate_limit, get, set);
      } catch (e) {
        const detail =
          e instanceof ApiError ? e.detail : (e as Error).message ?? "Request failed";
        logger.error("ai-store", "Ask failed", { detail });
        set({
          sending: false,
          error: detail,
          retryAfterSeconds: e instanceof ApiError ? e.retryAfterSeconds : null,
        });
      }
    },

    runAnalysisTurn: async (userLine, call) => {
      const trimmed = userLine.trim();
      if (!trimmed || get().sending) return;
      const userMessage: AiMessage = {
        id: nextMessageId(),
        role: "user",
        content: trimmed,
        ts: Date.now(),
      };
      // Open the chat panel directly (no loadConfig refresh: the gate already
      // guarantees a loaded, ready config, and reloading would flash a spinner).
      set((state) => ({
        panelOpen: true,
        messages: [...state.messages, userMessage],
        sending: true,
        error: null,
        retryAfterSeconds: null,
      }));
      try {
        const chatId = get().currentChatId;
        const response = await call(chatId);
        const assistantMessage: AiMessage = {
          id: nextMessageId(),
          role: "assistant",
          content: response.answer_md,
          usage: {
            promptTokens: response.usage.prompt_tokens,
            completionTokens: response.usage.completion_tokens,
          },
          insights: response.insights ?? null,
          ts: Date.now(),
        };
        set((state) => ({
          messages: [...state.messages, assistantMessage],
          sending: false,
          currentChatId: response.chat_id ?? state.currentChatId,
        }));
        applyAnswerEffects(response.insights, response.rate_limit, get, set);
      } catch (e) {
        const detail =
          e instanceof ApiError ? e.detail : (e as Error).message ?? "Request failed";
        logger.error("ai-store", "Analysis failed", { detail });
        set({
          sending: false,
          error: detail,
          retryAfterSeconds: e instanceof ApiError ? e.retryAfterSeconds : null,
        });
      }
    },

    saveKey: async (payload) => {
      set({ keyBusy: true, keyError: null });
      try {
        await savePersonalKey(payload);
        logger.info("ai-store", "Personal key saved", { provider: payload.provider });
        set({ keyBusy: false });
        await get().loadConfig();
        return true;
      } catch (e) {
        const detail =
          e instanceof ApiError ? e.detail : (e as Error).message ?? "Request failed";
        logger.error("ai-store", "Save key failed", { detail });
        set({ keyBusy: false, keyError: detail });
        return false;
      }
    },

    removeKey: async () => {
      set({ keyBusy: true, keyError: null });
      try {
        await deletePersonalKey();
        logger.info("ai-store", "Personal key removed");
        set({ keyBusy: false });
        await get().loadConfig();
        return true;
      } catch (e) {
        const detail =
          e instanceof ApiError ? e.detail : (e as Error).message ?? "Request failed";
        logger.error("ai-store", "Remove key failed", { detail });
        set({ keyBusy: false, keyError: detail });
        return false;
      }
    },

  }))
);
