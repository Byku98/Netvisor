import { beforeEach, describe, expect, it } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { TopologyFilters } from "@/components/graph/TopologyFilters";
import { useI18n } from "@/i18n";
import { useUiStore } from "@/stores/ui.store";
import { useAiStore } from "@/stores/ai.store";
import { useAiAnalysisStore } from "@/stores/aiAnalysis.store";
import type { AiConfig } from "@/api/ai.api";

function makeAiConfig(mode: AiConfig["mode"]): AiConfig {
  return {
    mode,
    provider: mode === "none" ? null : "anthropic",
    model: mode === "none" ? null : "claude-test",
    allowPersonalKeys: true,
    rateLimit: null,
    reasons: [],
  };
}

function renderFilters(availableProtocols: string[] = ["TCP", "DNS"]) {
  return render(
    <TopologyFilters
      sessionId="s1"
      availableProtocols={availableProtocols}
      localSubnet={null}
    />,
  );
}

describe("TopologyFilters retransmissions quick filter", () => {
  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
    useUiStore.setState(useUiStore.getInitialState(), true);
    useAiStore.setState(useAiStore.getInitialState(), true);
    useAiAnalysisStore.setState(useAiAnalysisStore.getInitialState(), true);
  });

  it("toggles the analysis retransmissions filter on and off", () => {
    renderFilters();
    const button = screen.getByRole("button", {
      name: "Errors / retransmissions",
    });

    fireEvent.click(button);
    expect(useUiStore.getState().filters.analysis).toEqual(["retransmissions"]);
    expect(screen.getByText("analysis == retransmissions")).toBeInTheDocument();

    fireEvent.click(button);
    expect(useUiStore.getState().filters.analysis).toEqual([]);
  });

  it("is disabled when the capture has no TCP traffic", () => {
    renderFilters(["DNS"]);
    expect(
      screen.getByRole("button", { name: "Errors / retransmissions" }),
    ).toBeDisabled();
  });

  it("clears the analysis filter from the quick-filters trashcan and clear-all", () => {
    useUiStore.getState().setFilters({ analysis: ["retransmissions"] });
    renderFilters();
    // The only section carrying a filter is Quick Filters — its trashcan clears it.

    fireEvent.click(screen.getByTitle("Clear this section"));
    expect(useUiStore.getState().filters.analysis).toEqual([]);

    act(() => {
      useUiStore.getState().setFilters({ analysis: ["retransmissions"] });
    });
    fireEvent.click(screen.getByRole("button", { name: "Clear All Filters" }));
    expect(useUiStore.getState().filters.analysis).toEqual([]);
    expect(useUiStore.getState().filters.flags).toEqual([]);
  });
});

describe("TopologyFilters new-hosts quick filter", () => {
  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
    useUiStore.setState(useUiStore.getInitialState(), true);
  });

  it("toggles the new-hosts window between 30 s and off", () => {
    renderFilters();
    const button = screen.getByRole("button", { name: "New hosts" });

    fireEvent.click(button);
    expect(useUiStore.getState().filters.newHostsWindowS).toBe(30);
    expect(screen.getByText("new_hosts_window_s == 30")).toBeInTheDocument();

    fireEvent.click(button);
    expect(useUiStore.getState().filters.newHostsWindowS).toBeNull();
    expect(
      screen.queryByText("new_hosts_window_s == 30"),
    ).not.toBeInTheDocument();
  });

  it("counts the new-hosts window in the header badge", () => {
    renderFilters();
    fireEvent.click(screen.getByRole("button", { name: "New hosts" }));
    expect(screen.getByText("1")).toBeInTheDocument();
  });

  it("clears the new-hosts window from the quick-filters trashcan and clear-all", () => {
    useUiStore.getState().setFilters({ newHostsWindowS: 30 });
    renderFilters();

    fireEvent.click(screen.getByTitle("Clear this section"));
    expect(useUiStore.getState().filters.newHostsWindowS).toBeNull();

    act(() => {
      useUiStore.getState().setFilters({ newHostsWindowS: 30 });
    });
    fireEvent.click(screen.getByRole("button", { name: "Clear All Filters" }));
    expect(useUiStore.getState().filters.newHostsWindowS).toBeNull();
  });
});

describe("TopologyFilters AI stream analysis gating", () => {
  const HINT = "Configure an AI key (personal or enterprise) to use AI actions.";

  function setStreamFocus() {
    useUiStore.getState().setStreamFocus({ srcIp: "10.0.0.1", dstIp: "10.0.0.2" });
    useUiStore.getState().setFollowedStream(7);
  }

  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
    useUiStore.setState(useUiStore.getInitialState(), true);
    useAiStore.setState(useAiStore.getInitialState(), true);
    useAiAnalysisStore.setState(useAiAnalysisStore.getInitialState(), true);
  });

  it("disables Analyze stream with a hint until an AI key is ready", () => {
    setStreamFocus();
    renderFilters();

    const button = screen.getByRole("button", { name: "Analyze stream 7" });
    expect(button).toBeDisabled();
    expect(screen.getByTitle(HINT)).toBeInTheDocument();
  });

  it("keeps Analyze stream disabled in none/unavailable modes", () => {
    setStreamFocus();
    for (const mode of ["none", "unavailable"] as const) {
      useAiStore.setState({
        aiConfig: makeAiConfig(mode),
        configStatus: "loaded",
        signedOut: false,
      });
      const view = renderFilters();
      expect(screen.getByRole("button", { name: "Analyze stream 7" })).toBeDisabled();
      view.unmount();
    }
  });

  it.each(["enterprise", "personal"] as const)(
    "enables Analyze stream with the Sparkles icon in %s mode",
    (mode) => {
      setStreamFocus();
      useAiStore.setState({
        aiConfig: makeAiConfig(mode),
        configStatus: "loaded",
        signedOut: false,
      });
      renderFilters();

      const button = screen.getByRole("button", { name: "Analyze stream 7" });
      expect(button).toBeEnabled();
      expect(button.querySelector(".lucide-sparkles")).not.toBeNull();
      expect(screen.queryByTitle(HINT)).not.toBeInTheDocument();
    },
  );
});
