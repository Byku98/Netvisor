import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AnalyzeResponse, AskResponse, AiConfig } from "@/api/ai.api";

const analyzeSessionMock = vi.hoisted(() => vi.fn());
const analyzeStreamMock = vi.hoisted(() => vi.fn());
const analyzeNodeMock = vi.hoisted(() => vi.fn());
const askQuestionMock = vi.hoisted(() => vi.fn());

vi.mock("@/api/ai.api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/ai.api")>();
  return {
    ...actual,
    analyzeSession: analyzeSessionMock,
    analyzeStream: analyzeStreamMock,
    analyzeNode: analyzeNodeMock,
    askQuestion: askQuestionMock,
  };
});

import { ApiError } from "@/api/ai.api";
import { useAiStore } from "@/stores/ai.store";
import { useAiAnalysisStore } from "@/stores/aiAnalysis.store";
import { useUiStore } from "@/stores/ui.store";

function makeConfig(mode: AiConfig["mode"], rateLimit: AiConfig["rateLimit"] = null): AiConfig {
  return {
    mode,
    provider: mode === "none" ? null : "anthropic",
    model: mode === "none" ? null : "claude-test",
    allowPersonalKeys: true,
    rateLimit,
    reasons: [],
  };
}

function makeAnalyze(overrides: Partial<AnalyzeResponse> = {}): AnalyzeResponse {
  return {
    answer_md: "## Answer",
    insights: null,
    usage: { prompt_tokens: 12, completion_tokens: 8 },
    rate_limit: null,
    chat_id: "chat-new",
    ...overrides,
  };
}

function makeAiReady(mode: "enterprise" | "personal" = "personal") {
  useAiStore.setState({
    aiConfig: makeConfig(mode),
    configStatus: "loaded",
    signedOut: false,
  });
}

describe("aiAnalysis store routes analyze actions into the chat (#99)", () => {
  beforeEach(() => {
    localStorage.clear();
    useUiStore.setState(useUiStore.getInitialState(), true);
    useAiStore.setState(useAiStore.getInitialState(), true);
    useAiAnalysisStore.setState(useAiAnalysisStore.getInitialState(), true);
    analyzeSessionMock.mockReset();
    analyzeStreamMock.mockReset();
    analyzeNodeMock.mockReset();
    askQuestionMock.mockReset();
  });

  it("analyzes a node into the chat, opening the panel and adopting the returned chat_id", async () => {
    makeAiReady();
    analyzeNodeMock.mockResolvedValue(makeAnalyze({ chat_id: "chat-new" }));

    await useAiAnalysisStore.getState().analyzeNode("s1", "10.0.0.5");

    expect(analyzeNodeMock).toHaveBeenCalledWith("s1", "10.0.0.5", { chatId: null });
    const ai = useAiStore.getState();
    expect(ai.panelOpen).toBe(true);
    expect(ai.sending).toBe(false);
    expect(ai.currentChatId).toBe("chat-new");
    expect(ai.messages).toHaveLength(2);
    expect(ai.messages[0]).toMatchObject({ role: "user", content: "Analyze node 10.0.0.5" });
    expect(ai.messages[1]).toMatchObject({ role: "assistant", content: "## Answer" });
    expect(ai.messages[1].usage).toEqual({ promptTokens: 12, completionTokens: 8 });
    expect(useAiAnalysisStore.getState().loading).toBe(false);
    expect(useAiAnalysisStore.getState().kind).toBe("node");
    expect(useAiAnalysisStore.getState().nodeIp).toBe("10.0.0.5");
  });

  it("analyzes a stream into the existing chat and keeps chatting there", async () => {
    makeAiReady();
    useAiStore.setState({
      currentChatId: "chat-existing",
      messages: [{ id: "m1", role: "user", content: "Hi", ts: 1 }],
    });
    analyzeStreamMock.mockResolvedValue(makeAnalyze({ chat_id: "chat-existing" }));

    await useAiAnalysisStore.getState().analyzeStream("s1", 7);

    expect(analyzeStreamMock).toHaveBeenCalledWith("s1", 7, { chatId: "chat-existing" });
    expect(useAiStore.getState().messages.map((m) => m.content)).toEqual([
      "Hi",
      "Analyze stream 7",
      "## Answer",
    ]);
    expect(useAiStore.getState().currentChatId).toBe("chat-existing");

    const answer: AskResponse = {
      answer_md: "Follow-up",
      context: [],
      usage: { prompt_tokens: 1, completion_tokens: 1 },
      rate_limit: null,
      chat_id: "chat-existing",
      insights: null,
    };
    askQuestionMock.mockResolvedValue(answer);
    await useAiStore.getState().sendQuestion("s1", "Why?", null);

    expect(askQuestionMock).toHaveBeenCalledWith(
      "s1",
      expect.objectContaining({ question: "Why?", chat_id: "chat-existing" }),
    );
    expect(useAiStore.getState().messages).toHaveLength(5);
  });

  it("analyzes the capture with the deterministic user line and applies highlight + rate limit", async () => {
    useAiStore.setState({
      aiConfig: makeConfig("enterprise", { limit: 20, remaining: 19 }),
      configStatus: "loaded",
      signedOut: false,
    });
    analyzeSessionMock.mockResolvedValue(
      makeAnalyze({
        chat_id: "chat-1",
        insights: {
          highlight: { nodes: ["10.0.0.2"], edges: [["10.0.0.9", "10.0.0.2"]] },
          filter_intents: [],
          dropped: [],
        },
        rate_limit: { limit: 20, remaining: 18 },
      }),
    );

    await useAiAnalysisStore.getState().analyzeSession("s1");

    expect(analyzeSessionMock).toHaveBeenCalledWith("s1", { chatId: null });
    expect(useAiStore.getState().messages[0].content).toBe("Analyze captured traffic");
    expect(useUiStore.getState().aiHighlight).toEqual({
      nodes: ["10.0.0.2"],
      edges: [["10.0.0.2", "10.0.0.9"]],
    });
    expect(useAiStore.getState().aiConfig?.rateLimit).toEqual({ limit: 20, remaining: 18 });
  });

  it("surfaces a 429 in the chat error banner and releases the trigger", async () => {
    makeAiReady();
    analyzeNodeMock.mockRejectedValue(new ApiError(429, "Rate limit exceeded", 42));

    await useAiAnalysisStore.getState().analyzeNode("s1", "10.0.0.5");

    const ai = useAiStore.getState();
    expect(ai.panelOpen).toBe(true);
    expect(ai.error).toBe("Rate limit exceeded");
    expect(ai.retryAfterSeconds).toBe(42);
    expect(ai.sending).toBe(false);
    expect(ai.messages).toHaveLength(1);
    expect(useAiAnalysisStore.getState().loading).toBe(false);
  });

  it("keeps the #98 aiReady gate: no API call and no chat change without a key", async () => {
    for (const mode of ["none", "unavailable"] as const) {
      useAiStore.setState({
        aiConfig: makeConfig(mode),
        configStatus: "loaded",
        signedOut: false,
      });
      await useAiAnalysisStore.getState().analyzeSession("s1");
    }

    expect(analyzeSessionMock).not.toHaveBeenCalled();
    expect(useAiStore.getState().panelOpen).toBe(false);
    expect(useAiStore.getState().messages).toHaveLength(0);
    expect(useAiAnalysisStore.getState().loading).toBe(false);
  });

  it("keeps loading true while in flight and ignores a second analysis", async () => {
    makeAiReady();
    let resolveRequest!: (value: AnalyzeResponse) => void;
    analyzeNodeMock.mockReturnValue(
      new Promise<AnalyzeResponse>((resolve) => {
        resolveRequest = resolve;
      }),
    );

    const first = useAiAnalysisStore.getState().analyzeNode("s1", "10.0.0.5");
    expect(useAiAnalysisStore.getState().loading).toBe(true);
    expect(useAiStore.getState().sending).toBe(true);

    await useAiAnalysisStore.getState().analyzeNode("s1", "10.0.0.6");
    expect(analyzeNodeMock).toHaveBeenCalledTimes(1);

    resolveRequest(makeAnalyze({ chat_id: "chat-1" }));
    await first;

    expect(useAiAnalysisStore.getState().loading).toBe(false);
    expect(useAiStore.getState().sending).toBe(false);
    expect(useAiStore.getState().messages).toHaveLength(2);
  });

  it("ignores an analyze action while a chat question is in flight", async () => {
    makeAiReady();
    useAiStore.setState({ sending: true });

    await useAiAnalysisStore.getState().analyzeSession("s1");

    expect(analyzeSessionMock).not.toHaveBeenCalled();
    expect(useAiStore.getState().messages).toHaveLength(0);
    expect(useAiStore.getState().panelOpen).toBe(false);
  });
});
