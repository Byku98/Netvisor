import { beforeEach, describe, expect, it } from "vitest";
import { SIDEBAR_DEFAULT, useUiStore } from "@/stores/ui.store";

describe("ui store", () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.className = "";
    useUiStore.setState(useUiStore.getInitialState(), true);
  });

  it("cycles a protocol chip off -> include -> exclude -> off", () => {
    const store = useUiStore.getState();

    store.cycleProtocol("TCP");
    expect(useUiStore.getState().filters.protocols).toEqual(["TCP"]);
    expect(useUiStore.getState().filters.excludedProtocols).toEqual([]);

    useUiStore.getState().cycleProtocol("TCP");
    expect(useUiStore.getState().filters.protocols).toEqual([]);
    expect(useUiStore.getState().filters.excludedProtocols).toEqual(["TCP"]);

    useUiStore.getState().cycleProtocol("TCP");
    expect(useUiStore.getState().filters.protocols).toEqual([]);
    expect(useUiStore.getState().filters.excludedProtocols).toEqual([]);
  });

  it("clamps and persists sidebar width", () => {
    expect(useUiStore.getState().sidebarWidth).toBe(SIDEBAR_DEFAULT);

    useUiStore.getState().setSidebarWidth(100);
    expect(useUiStore.getState().sidebarWidth).toBe(220);
    expect(localStorage.getItem("netvisor-sidebar-width")).toBe("220");

    useUiStore.getState().setSidebarWidth(1000);
    expect(useUiStore.getState().sidebarWidth).toBe(460);
  });

  it("keeps analysis filters empty by default and clears them on reset", () => {
    const store = useUiStore.getState();
    expect(store.filters.analysis).toEqual([]);

    store.setFilters({ analysis: ["retransmissions"] });
    expect(useUiStore.getState().filters.analysis).toEqual(["retransmissions"]);
    expect(useUiStore.getState().filters.flags).toEqual([]);

    useUiStore.getState().reset();
    expect(useUiStore.getState().filters.analysis).toEqual([]);
  });

  it("keeps the new-hosts window off by default and clears it on reset", () => {
    const store = useUiStore.getState();
    expect(store.filters.newHostsWindowS).toBeNull();

    store.setFilters({ newHostsWindowS: 30 });
    expect(useUiStore.getState().filters.newHostsWindowS).toBe(30);

    useUiStore.getState().reset();
    expect(useUiStore.getState().filters.newHostsWindowS).toBeNull();
  });

  it("selecting a node clears edge and packet selection; unfollow clears stream focus", () => {
    useUiStore.getState().setSelectedEdge("e1");
    useUiStore.getState().setSelectedPacket(7, 2);
    useUiStore.getState().setSelectedNode("n1");

    expect(useUiStore.getState().selectedNodeId).toBe("n1");
    expect(useUiStore.getState().selectedEdgeId).toBeNull();
    expect(useUiStore.getState().selectedPacketIndex).toBeNull();

    useUiStore.getState().setStreamFocus({ srcIp: "10.0.0.1", dstIp: "10.0.0.2" });
    useUiStore.getState().setFollowedStream(4);
    expect(useUiStore.getState().streamFocus).toEqual({
      srcIp: "10.0.0.1",
      dstIp: "10.0.0.2",
    });

    useUiStore.getState().setFollowedStream(null);
    expect(useUiStore.getState().followedStream).toBeNull();
    expect(useUiStore.getState().streamFocus).toBeNull();
  });
});
