import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import type {
  FilteredPacket,
  FilteredPacketsResponse,
} from "@/api/sessions.api";

const fetchPacketsMock = vi.hoisted(() => vi.fn());
const checkTsharkStatusMock = vi.hoisted(() => vi.fn());
vi.mock("@/api/sessions.api", () => ({
  fetchPackets: fetchPacketsMock,
  checkTsharkStatus: checkTsharkStatusMock,
}));

import { PacketTable } from "@/components/packets/PacketTable";
import { useI18n } from "@/i18n";
import { useUiStore } from "@/stores/ui.store";

function makePacket(index: number, info = `packet ${index}`): FilteredPacket {
  return {
    packetIndex: index,
    timestamp: 1700000000 + index,
    timestampFormatted: "12:00:00.000",
    srcIp: "10.0.0.5",
    dstIp: "10.0.0.1",
    srcPort: 443,
    dstPort: 50000,
    protocol: "TCP",
    length: 60,
    info,
    stream: 0,
  };
}

function makePage(
  page: number,
  count: number,
  total: number,
  prefix = "packet",
): FilteredPacketsResponse {
  const start = (page - 1) * 50;
  return {
    packets: Array.from({ length: count }, (_, i) =>
      makePacket(start + i + 1, `${prefix} ${start + i + 1}`),
    ),
    total,
    page,
    pageSize: 50,
    filterApplied: null,
  };
}

describe("PacketTable pagination", () => {
  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
    useUiStore.setState(useUiStore.getInitialState(), true);
    fetchPacketsMock.mockReset();
    checkTsharkStatusMock.mockReset();
    checkTsharkStatusMock.mockResolvedValue({ available: true, mode: "tshark" });
  });

  it("appends page 2 from the Load more button and hides it at the end", async () => {
    fetchPacketsMock
      .mockResolvedValueOnce(makePage(1, 50, 60))
      .mockResolvedValueOnce(makePage(2, 10, 60));

    render(<PacketTable sessionId="s1" localSubnet={null} />);

    expect(
      await screen.findByText("Showing 50 of 60 packets"),
    ).toBeInTheDocument();
    expect(fetchPacketsMock).toHaveBeenCalledTimes(1);
    expect(fetchPacketsMock).toHaveBeenCalledWith(
      "s1",
      expect.objectContaining({ page: 1, pageSize: 50 }),
    );

    const loadMoreButton = screen.getByRole("button", { name: /Load more/i });
    expect(loadMoreButton).toBeEnabled();
    fireEvent.click(loadMoreButton);

    expect(
      await screen.findByText("Showing 60 of 60 packets"),
    ).toBeInTheDocument();
    expect(fetchPacketsMock).toHaveBeenCalledTimes(2);
    expect(fetchPacketsMock).toHaveBeenLastCalledWith(
      "s1",
      expect.objectContaining({ page: 2, pageSize: 50 }),
    );
    expect(
      screen.queryByRole("button", { name: /Load more/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText("End of list — all 60 packets loaded"),
    ).toBeInTheDocument();
  });

  it("drops a stale load-more response after the filter context resets", async () => {
    let resolveStale: (value: FilteredPacketsResponse) => void = () => {};
    const stalePromise = new Promise<FilteredPacketsResponse>((resolve) => {
      resolveStale = resolve;
    });

    fetchPacketsMock.mockImplementation(
      (_sessionId: string, options: { page?: number; search?: string }) => {
        if (options.search === "foo") {
          return Promise.resolve({
            packets: [makePacket(900, "fresh 900")],
            total: 1,
            page: 1,
            pageSize: 50,
            filterApplied: null,
          });
        }
        if (options.page === 2) return stalePromise;
        return Promise.resolve(makePage(1, 50, 100));
      },
    );

    render(<PacketTable sessionId="s1" localSubnet={null} />);
    expect(
      await screen.findByText("Showing 50 of 100 packets"),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Load more/i }));
    expect(fetchPacketsMock).toHaveBeenCalledTimes(2);

    act(() => {
      useUiStore.getState().setFilters({ search: "foo" });
    });

    expect(
      await screen.findByText("Showing 1 of 1 packets"),
    ).toBeInTheDocument();
    expect(fetchPacketsMock).toHaveBeenCalledTimes(3);

    await act(async () => {
      resolveStale(makePage(2, 50, 100, "stale"));
      await stalePromise;
    });

    // The stale page-2 response must not append rows or overwrite the count.
    expect(screen.getByText("Showing 1 of 1 packets")).toBeInTheDocument();
    expect(screen.queryByText("stale 51")).not.toBeInTheDocument();
    expect(screen.queryByText(/Load more/i)).not.toBeInTheDocument();
  });

  it("shows the unfiltered empty state when the capture has no packets", async () => {
    fetchPacketsMock.mockResolvedValueOnce(makePage(1, 0, 0));

    render(<PacketTable sessionId="s1" localSubnet={null} />);

    expect(await screen.findByText("No packets")).toBeInTheDocument();
  });

  it("shows the filter-aware empty state when filters are active", async () => {
    useUiStore.getState().setFilters({ ip: "10.0.0.1" });
    fetchPacketsMock.mockResolvedValueOnce(makePage(1, 0, 0));

    render(<PacketTable sessionId="s1" localSubnet={null} />);

    expect(
      await screen.findByText("No packets match the current filters"),
    ).toBeInTheDocument();
  });

  it("labels scapy mode in the status line", async () => {
    checkTsharkStatusMock.mockResolvedValue({ available: false, mode: "scapy" });
    fetchPacketsMock.mockResolvedValueOnce(makePage(1, 1, 1));

    render(<PacketTable sessionId="s1" localSubnet={null} />);

    expect(await screen.findByText("Scapy mode")).toBeInTheDocument();
  });
});
