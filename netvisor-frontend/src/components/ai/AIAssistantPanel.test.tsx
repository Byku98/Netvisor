import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import type { AnalyzeResponse, AiConfig } from "@/api/ai.api";

const analyzeSessionMock = vi.hoisted(() => vi.fn());
vi.mock("@/api/ai.api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/ai.api")>();
  return { ...actual, analyzeSession: analyzeSessionMock };
});

import { AIAssistantPanel } from "@/components/ai/AIAssistantPanel";
import { useI18n } from "@/i18n";
import { useUiStore } from "@/stores/ui.store";
import { useAiStore } from "@/stores/ai.store";
import { useAiAnalysisStore } from "@/stores/aiAnalysis.store";

function makeConfig(mode: AiConfig["mode"]): AiConfig {
  return {
    mode,
    provider: mode === "none" ? null : "anthropic",
    model: mode === "none" ? null : "claude-test",
    allowPersonalKeys: true,
    rateLimit: null,
    reasons: [],
  };
}

describe("AIAssistantPanel analyze capture gating", () => {
  const HINT = "Configure an AI key (personal or enterprise) to use AI actions.";

  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
    useUiStore.setState(useUiStore.getInitialState(), true);
    useAiStore.setState(useAiStore.getInitialState(), true);
    useAiAnalysisStore.setState(useAiAnalysisStore.getInitialState(), true);
    analyzeSessionMock.mockReset();
  });

  it("disables Analyze capture with a hint until an AI key is ready", () => {
    useAiStore.setState({ panelOpen: true });
    render(<AIAssistantPanel sessionId="s1" onOpenSettings={() => {}} />);

    const button = screen.getByRole("button", { name: "Analyze capture" });
    expect(button).toBeDisabled();
    expect(screen.getByTitle(HINT)).toBeInTheDocument();
  });

  it("keeps Analyze capture disabled in none/unavailable modes", () => {
    useAiStore.setState({ panelOpen: true });
    for (const mode of ["none", "unavailable"] as const) {
      useAiStore.setState({
        aiConfig: makeConfig(mode),
        configStatus: "loaded",
        signedOut: false,
      });
      const view = render(<AIAssistantPanel sessionId="s1" onOpenSettings={() => {}} />);
      expect(screen.getByRole("button", { name: "Analyze capture" })).toBeDisabled();
      view.unmount();
    }
  });

  it.each(["enterprise", "personal"] as const)(
    "enables Analyze capture with the Sparkles icon in %s mode",
    (mode) => {
      useAiStore.setState({
        panelOpen: true,
        aiConfig: makeConfig(mode),
        configStatus: "loaded",
        signedOut: false,
      });
      render(<AIAssistantPanel sessionId="s1" onOpenSettings={() => {}} />);

      const button = screen.getByRole("button", { name: "Analyze capture" });
      expect(button).toBeEnabled();
      expect(button.querySelector(".lucide-sparkles")).not.toBeNull();
      expect(screen.queryByTitle(HINT)).not.toBeInTheDocument();
    },
  );
});

describe("AIAssistantPanel analyze turn rendering (#99)", () => {
  function makeAnalyze(overrides: Partial<AnalyzeResponse> = {}): AnalyzeResponse {
    return {
      answer_md: "**Briefing**",
      insights: null,
      usage: { prompt_tokens: 10, completion_tokens: 5 },
      rate_limit: null,
      chat_id: "chat-1",
      ...overrides,
    };
  }

  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
    useUiStore.setState(useUiStore.getInitialState(), true);
    useAiStore.setState(useAiStore.getInitialState(), true);
    useAiAnalysisStore.setState(useAiAnalysisStore.getInitialState(), true);
    analyzeSessionMock.mockReset();
    useAiStore.setState({
      panelOpen: true,
      aiConfig: makeConfig("personal"),
      configStatus: "loaded",
      signedOut: false,
    });
  });

  it("renders an analysis exchange as normal user + assistant chat bubbles", async () => {
    analyzeSessionMock.mockResolvedValue(makeAnalyze());
    render(<AIAssistantPanel sessionId="s1" onOpenSettings={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: "Analyze capture" }));

    expect(await screen.findByText("Analyze captured traffic")).toBeInTheDocument();
    expect(await screen.findByText("Briefing")).toBeInTheDocument();
    expect(analyzeSessionMock).toHaveBeenCalledWith("s1", { chatId: null });
    expect(useAiStore.getState().currentChatId).toBe("chat-1");
    expect(useAiStore.getState().panelOpen).toBe(true);
  });

  it("shows the Thinking spinner while an analysis is in flight", async () => {
    let resolveRequest!: (value: AnalyzeResponse) => void;
    analyzeSessionMock.mockReturnValue(
      new Promise<AnalyzeResponse>((resolve) => {
        resolveRequest = resolve;
      }),
    );
    render(<AIAssistantPanel sessionId="s1" onOpenSettings={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: "Analyze capture" }));

    expect(await screen.findByText("Thinking...")).toBeInTheDocument();
    expect(screen.getByText("Analyze captured traffic")).toBeInTheDocument();

    await act(async () => {
      resolveRequest(makeAnalyze());
    });
    expect(screen.queryByText("Thinking...")).not.toBeInTheDocument();
    expect(screen.getByText("Briefing")).toBeInTheDocument();
  });
});
