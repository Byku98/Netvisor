import { beforeEach, describe, expect, it } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { useGraphState } from "@/hooks/use-graph-state";
import { useUiStore } from "@/stores/ui.store";
import type { TopologyResponse } from "@/types/network.types";

const topology: TopologyResponse = {
  sessionId: "s1",
  filename: "test.pcap",
  elements: {
    nodes: [
      {
        data: {
          id: "10.0.0.1",
          label: "10.0.0.1",
          type: "client",
          totalPackets: 10,
          totalBytes: 1000,
          protocols: ["TCP", "DNS"],
        },
      },
      {
        data: {
          id: "10.0.0.2",
          label: "10.0.0.2",
          type: "server",
          totalPackets: 5,
          totalBytes: 500,
          protocols: ["DNS"],
        },
      },
      {
        data: {
          id: "10.0.0.3",
          label: "10.0.0.3",
          type: "server",
          totalPackets: 20,
          totalBytes: 2000,
          protocols: ["TCP"],
        },
      },
    ],
    edges: [
      {
        data: {
          id: "e1",
          source: "10.0.0.1",
          target: "10.0.0.2",
          weight: 5,
          protocols: ["DNS"],
          totalBytes: 500,
          totalPackets: 5,
        },
      },
      {
        data: {
          id: "e2",
          source: "10.0.0.1",
          target: "10.0.0.3",
          weight: 10,
          protocols: ["TCP"],
          totalBytes: 1000,
          totalPackets: 10,
        },
      },
    ],
  },
  stats: {
    totalPackets: 15,
    totalBytes: 1500,
    uniqueHosts: 3,
    protocols: { TCP: 10, DNS: 5 },
    duration: 1,
    startTime: "2026-01-02T03:04:05Z",
    endTime: "2026-01-02T03:04:06Z",
  },
};

describe("useGraphState", () => {
  beforeEach(() => {
    localStorage.clear();
    useUiStore.setState(useUiStore.getInitialState(), true);
  });

  it("returns empty elements without topology and derives protocols and max packets", () => {
    const empty = renderHook(() => useGraphState(undefined));
    expect(empty.result.current.filteredElements).toEqual({ nodes: [], edges: [] });
    expect(empty.result.current.availableProtocols).toEqual([]);
    empty.unmount();

    const { result } = renderHook(() => useGraphState(topology));
    expect(result.current.availableProtocols).toEqual(["DNS", "TCP"]);
    expect(result.current.maxPacketCount).toBe(20);
    expect(result.current.filteredElements.nodes).toHaveLength(3);
    expect(result.current.filteredElements.edges).toHaveLength(2);
  });

  it("applies include filters, prunes removed edges/nodes, and resolves selection", () => {
    act(() => {
      useUiStore.getState().setFilters({ protocols: ["TCP"] });
    });

    const { result } = renderHook(() => useGraphState(topology));
    expect(result.current.filteredElements.nodes.map((n) => n.data.id)).toEqual([
      "10.0.0.1",
      "10.0.0.3",
    ]);
    expect(result.current.filteredElements.edges.map((e) => e.data.id)).toEqual([
      "e2",
    ]);
    expect(result.current.activeFilterCount).toBe(1);

    act(() => {
      useUiStore.getState().setSelectedNode("10.0.0.3");
    });
    expect(result.current.selectedNode?.data.id).toBe("10.0.0.3");
    expect(result.current.selectedEdge).toBeNull();
  });

  it("counts an active analysis filter", () => {
    act(() => {
      useUiStore.getState().setFilters({ analysis: ["retransmissions"] });
    });

    const { result } = renderHook(() => useGraphState(topology));
    expect(result.current.activeFilterCount).toBe(1);
    expect(result.current.filteredElements.nodes).toHaveLength(3);
  });

  it("counts an active new-hosts window filter", () => {
    act(() => {
      useUiStore.getState().setFilters({ newHostsWindowS: 30 });
    });

    const { result } = renderHook(() => useGraphState(topology));
    expect(result.current.activeFilterCount).toBe(1);
    expect(result.current.filteredElements.nodes).toHaveLength(3);
  });

  it("keeps a node that has traffic outside the excluded protocol set", () => {
    act(() => {
      useUiStore.getState().setFilters({ excludedProtocols: ["DNS"] });
    });

    const { result } = renderHook(() => useGraphState(topology));
    expect(result.current.filteredElements.nodes.map((n) => n.data.id)).toEqual([
      "10.0.0.1",
      "10.0.0.3",
    ]);
    expect(result.current.filteredElements.edges.map((e) => e.data.id)).toEqual([
      "e2",
    ]);
  });
});
