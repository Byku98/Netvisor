import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { FilteredPacket } from "@/api/sessions.api";
import type { NetworkNode } from "@/types/network.types";

const fetchPacketsMock = vi.hoisted(() => vi.fn());
vi.mock("@/api/sessions.api", () => ({
  fetchPackets: fetchPacketsMock,
}));

import { NodeDetails } from "@/components/details/NodeDetails";
import { useI18n } from "@/i18n";
import { useUiStore } from "@/stores/ui.store";
import { useAiStore } from "@/stores/ai.store";
import { useAiAnalysisStore } from "@/stores/aiAnalysis.store";
import type { AiConfig } from "@/api/ai.api";

function makePacket(index: number): FilteredPacket {
  return {
    packetIndex: index,
    timestamp: 1700000000 + index,
    timestampFormatted: "12:00:00.000",
    srcIp: "10.0.0.5",
    dstIp: "10.0.0.2",
    srcPort: 80,
    dstPort: 50000,
    protocol: "TCP",
    length: 60,
    info: `packet ${index}`,
    stream: 0,
  };
}

function makeNode(overrides: Partial<NetworkNode> = {}): NetworkNode {
  return {
    id: "10.0.0.5",
    label: "10.0.0.5",
    type: "server",
    totalPackets: 1300,
    totalBytes: 123456,
    protocols: ["TCP", "UDP"],
    ...overrides,
  };
}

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

describe("NodeDetails packet list", () => {
  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
    useUiStore.setState(useUiStore.getInitialState(), true);
    useAiStore.setState(useAiStore.getInitialState(), true);
    useAiAnalysisStore.setState(useAiAnalysisStore.getInitialState(), true);
    fetchPacketsMock.mockReset();
    fetchPacketsMock.mockResolvedValue({
      packets: [],
      total: 0,
      page: 1,
      pageSize: 30,
      filterApplied: null,
    });
  });

  it("requests node packets on either side (ip + any direction), not src-only", async () => {
    fetchPacketsMock.mockResolvedValue({
      packets: Array.from({ length: 5 }, (_, i) => makePacket(i + 1)),
      total: 1300,
      page: 1,
      pageSize: 30,
      filterApplied: null,
    });

    render(<NodeDetails node={makeNode()} sessionId="s1" />);

    expect(
      await screen.findByText(`5 of ${(1300).toLocaleString()} packets`),
    ).toBeInTheDocument();
    expect(fetchPacketsMock).toHaveBeenCalledTimes(1);
    const [, options] = fetchPacketsMock.mock.calls[0];
    expect(options).toEqual(
      expect.objectContaining({ ip: "10.0.0.5", ipDirection: "any" }),
    );
    expect(options.srcIp).toBeUndefined();
    expect(options.dstIp).toBeUndefined();
    expect(
      screen.getByRole("button", { name: /Load more/i }),
    ).toBeEnabled();
  });

  it("disables Analyze node with a hint until an AI key is ready", () => {
    const { unmount } = render(<NodeDetails node={makeNode()} sessionId="s1" />);
    const button = screen.getByRole("button", { name: /Analyze node 10\.0\.0\.5/i });
    expect(button).toBeDisabled();
    expect(screen.getByTitle("Configure an AI key (personal or enterprise) to use AI actions.")).toBeInTheDocument();
    unmount();

    for (const mode of ["none", "unavailable"] as const) {
      useAiStore.setState({
        aiConfig: makeConfig(mode),
        configStatus: "loaded",
        signedOut: false,
      });
      const view = render(<NodeDetails node={makeNode()} sessionId="s1" />);
      const btn = screen.getByRole("button", { name: /Analyze node 10\.0\.0\.5/i });
      expect(btn).toBeDisabled();
      expect(
        screen.getByTitle("Configure an AI key (personal or enterprise) to use AI actions."),
      ).toBeInTheDocument();
      view.unmount();
    }

    useAiStore.setState({
      aiConfig: makeConfig("enterprise"),
      configStatus: "loaded",
      signedOut: true,
    });
    const view = render(<NodeDetails node={makeNode()} sessionId="s1" />);
    expect(screen.getByRole("button", { name: /Analyze node 10\.0\.0\.5/i })).toBeDisabled();
    view.unmount();
  });

  it.each(["enterprise", "personal"] as const)(
    "enables Analyze node with the Sparkles icon in %s mode",
    (mode) => {
      useAiStore.setState({
        aiConfig: makeConfig(mode),
        configStatus: "loaded",
        signedOut: false,
      });
      render(<NodeDetails node={makeNode()} sessionId="s1" />);
      const button = screen.getByRole("button", { name: /Analyze node 10\.0\.0\.5/i });
      expect(button).toBeEnabled();
      expect(button.querySelector(".lucide-sparkles")).not.toBeNull();
      expect(
        screen.queryByTitle("Configure an AI key (personal or enterprise) to use AI actions."),
      ).not.toBeInTheDocument();
    },
  );
});

