import { beforeEach, describe, expect, it } from "vitest";
import { selectAiReady, useAiStore } from "@/stores/ai.store";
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

describe("selectAiReady", () => {
  beforeEach(() => {
    useAiStore.setState(useAiStore.getInitialState(), true);
  });

  it("is false before the config is loaded", () => {
    expect(selectAiReady(useAiStore.getState())).toBe(false);
  });

  it.each(["enterprise", "personal"] as const)(
    "is true for loaded %s mode",
    (mode) => {
      useAiStore.setState({
        aiConfig: makeConfig(mode),
        configStatus: "loaded",
        signedOut: false,
      });
      expect(selectAiReady(useAiStore.getState())).toBe(true);
    },
  );

  it.each(["none", "unavailable"] as const)(
    "is false for loaded %s mode",
    (mode) => {
      useAiStore.setState({
        aiConfig: makeConfig(mode),
        configStatus: "loaded",
        signedOut: false,
      });
      expect(selectAiReady(useAiStore.getState())).toBe(false);
    },
  );

  it("is false for error, loading and signed-out states", () => {
    useAiStore.setState({
      aiConfig: makeConfig("enterprise"),
      configStatus: "loading",
      signedOut: false,
    });
    expect(selectAiReady(useAiStore.getState())).toBe(false);

    useAiStore.setState({
      aiConfig: makeConfig("enterprise"),
      configStatus: "error",
      signedOut: false,
    });
    expect(selectAiReady(useAiStore.getState())).toBe(false);

    useAiStore.setState({
      aiConfig: makeConfig("enterprise"),
      configStatus: "loaded",
      signedOut: true,
    });
    expect(selectAiReady(useAiStore.getState())).toBe(false);
  });

  it("resetConfig clears the cached mode and returns to idle", () => {
    useAiStore.setState({
      aiConfig: makeConfig("enterprise"),
      configStatus: "loaded",
      signedOut: false,
    });
    useAiStore.getState().resetConfig();
    expect(useAiStore.getState().aiConfig).toBeNull();
    expect(useAiStore.getState().configStatus).toBe("idle");
    expect(useAiStore.getState().signedOut).toBe(false);
    expect(selectAiReady(useAiStore.getState())).toBe(false);
  });
});
