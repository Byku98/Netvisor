import { beforeEach, describe, expect, it } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { TopologyFilters } from "@/components/graph/TopologyFilters";
import { useI18n } from "@/i18n";
import { useUiStore } from "@/stores/ui.store";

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
