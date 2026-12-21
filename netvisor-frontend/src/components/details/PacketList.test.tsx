import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import type {
  FilteredPacket,
  FilteredPacketsResponse,
} from "@/api/sessions.api";

const fetchPacketsMock = vi.hoisted(() => vi.fn());
vi.mock("@/api/sessions.api", () => ({
  fetchPackets: fetchPacketsMock,
}));

import { PacketList } from "@/components/details/PacketList";
import { useI18n } from "@/i18n";
import { useUiStore } from "@/stores/ui.store";

function makePacket(index: number): FilteredPacket {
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
    info: `packet ${index}`,
    stream: 0,
  };
}

function makePage(
  page: number,
  count: number,
  total: number,
): FilteredPacketsResponse {
  const start = (page - 1) * 30;
  return {
    packets: Array.from({ length: count }, (_, i) =>
      makePacket(start + i + 1),
    ),
    total,
    page,
    pageSize: 30,
    filterApplied: null,
  };
}

describe("PacketList pagination", () => {
  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
    useUiStore.setState(useUiStore.getInitialState(), true);
    fetchPacketsMock.mockReset();
  });

  it("loads the next page from the Load more button and appends rows", async () => {
    fetchPacketsMock
      .mockResolvedValueOnce(makePage(1, 30, 1300))
      .mockResolvedValueOnce(makePage(2, 30, 1300));

    render(<PacketList sessionId="s1" ip="10.0.0.5" ipDirection="any" />);

    expect(
      await screen.findByText(`30 of ${(1300).toLocaleString()} packets`),
    ).toBeInTheDocument();
    expect(fetchPacketsMock).toHaveBeenCalledTimes(1);
    expect(fetchPacketsMock).toHaveBeenCalledWith(
      "s1",
      expect.objectContaining({
        ip: "10.0.0.5",
        ipDirection: "any",
        page: 1,
      }),
    );

    const loadMoreButton = screen.getByRole("button", { name: /Load more/i });
    expect(loadMoreButton).toBeEnabled();
    fireEvent.click(loadMoreButton);

    expect(
      await screen.findByText(`60 of ${(1300).toLocaleString()} packets`),
    ).toBeInTheDocument();
    expect(fetchPacketsMock).toHaveBeenCalledTimes(2);
    expect(fetchPacketsMock).toHaveBeenLastCalledWith(
      "s1",
      expect.objectContaining({
        ip: "10.0.0.5",
        ipDirection: "any",
        page: 2,
      }),
    );
  });

  it("hides the Load more button once every packet is loaded", async () => {
    fetchPacketsMock.mockResolvedValueOnce(makePage(1, 30, 30));

    render(<PacketList sessionId="s1" srcIp="10.0.0.1" dstIp="10.0.0.2" />);

    expect(await screen.findByText("30 of 30 packets")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Load more/i }),
    ).not.toBeInTheDocument();
  });

  it("renders raw frame bytes and omits the port wildcard for port-less packets", async () => {
    fetchPacketsMock.mockResolvedValueOnce({
      packets: [
        {
          ...makePacket(1),
          protocol: "ICMP",
          srcPort: null,
          dstPort: null,
          length: 1514,
          info: "Echo (ping) request",
        },
      ],
      total: 1,
      page: 1,
      pageSize: 30,
      filterApplied: null,
    });

    render(<PacketList sessionId="s1" ip="10.0.0.5" ipDirection="any" />);

    const row = await screen.findByRole("button", { name: /Echo \(ping\) request/ });
    expect(screen.getByText("1514 B")).toBeInTheDocument();
    expect(row.textContent).toContain("10.0.0.5");
    expect(row.textContent).toContain("10.0.0.1");
    expect(row.textContent).not.toContain(":*");
    expect(row.textContent).not.toContain("*");
  });

  it("localizes the empty state as filter-aware", async () => {
    fetchPacketsMock.mockResolvedValueOnce(makePage(1, 0, 0));

    render(<PacketList sessionId="s1" ip="10.0.0.5" ipDirection="any" />);

    expect(
      await screen.findByText("No packets match the current filters"),
    ).toBeInTheDocument();
  });

  it("falls back to the localized error message for non-Error rejections", async () => {
    fetchPacketsMock.mockRejectedValueOnce("boom");

    render(<PacketList sessionId="s1" ip="10.0.0.5" ipDirection="any" />);

    expect(await screen.findByText("Failed to load packets")).toBeInTheDocument();
  });
});
