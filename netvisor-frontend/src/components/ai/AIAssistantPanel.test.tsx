import { beforeEach, describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { AIAssistantPanel } from "@/components/ai/AIAssistantPanel";
import { useI18n } from "@/i18n";
import { useUiStore } from "@/stores/ui.store";
import { useAiStore } from "@/stores/ai.store";
import { useAiAnalysisStore } from "@/stores/aiAnalysis.store";
import type { AiConfig } from "@/api/ai.api";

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
