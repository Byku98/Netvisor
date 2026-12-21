import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import type { PacketDetail } from "@/api/sessions.api";

const fetchPacketDetailMock = vi.hoisted(() => vi.fn());
vi.mock("@/api/sessions.api", () => ({
  fetchPacketDetail: fetchPacketDetailMock,
}));

import {
  formatHexDump,
  LAYER_FIELD_CAP,
  PacketDetails,
} from "@/components/packets/PacketDetails";
import { useI18n } from "@/i18n";
import { useUiStore } from "@/stores/ui.store";

function makeDetail(overrides: Partial<PacketDetail> = {}): PacketDetail {
  return {
    packetIndex: 5,
    timestamp: 1700000000,
    layers: [],
    raw: "",
    rawDissection: "",
    ...overrides,
  };
}

describe("PacketDetails", () => {
  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
    useUiStore.setState(useUiStore.getInitialState(), true);
    fetchPacketDetailMock.mockReset();
  });

  it("caps long layers and toggles between capped and full fields", async () => {
    const longFields = Array.from({ length: 20 }, (_, i) => ({
      key: `field${i}`,
      value: `value${i}`,
    }));
    fetchPacketDetailMock.mockResolvedValueOnce(
      makeDetail({
        layers: [
          {
            name: "Ethernet II",
            summary: "eth summary",
            fields: [{ key: "ethField", value: "ethValue" }],
          },
          {
            name: "HTTP",
            summary: "http summary",
            fields: longFields,
          },
        ],
      }),
    );

    act(() => {
      useUiStore.getState().setSelectedPacket(5, 0);
    });
    render(<PacketDetails sessionId="s1" />);

    // Last layer stays open by default; earlier layers stay collapsed.
    expect(await screen.findByText("HTTP")).toBeInTheDocument();
    expect(screen.queryByText("ethField")).not.toBeInTheDocument();

    expect(screen.getByText("field0")).toBeInTheDocument();
    expect(screen.getByText(`field${LAYER_FIELD_CAP - 1}`)).toBeInTheDocument();
    expect(screen.queryByText(`field${LAYER_FIELD_CAP}`)).not.toBeInTheDocument();

    const expandButton = screen.getByRole("button", {
      name: "Show all 20 fields",
    });
    fireEvent.click(expandButton);

    expect(screen.getByText("field19")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Show fewer" }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(screen.queryByText("field19")).not.toBeInTheDocument();
  });

  it("retries a failed detail fetch from the error state", async () => {
    fetchPacketDetailMock
      .mockRejectedValueOnce(new Error("Backend down"))
      .mockResolvedValueOnce(
        makeDetail({
          layers: [
            {
              name: "HTTP",
              summary: "http summary",
              fields: [{ key: "host", value: "example.com" }],
            },
          ],
        }),
      );

    act(() => {
      useUiStore.getState().setSelectedPacket(5, 0);
    });
    render(<PacketDetails sessionId="s1" />);

    expect(await screen.findByText("Backend down")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("HTTP")).toBeInTheDocument();
    expect(screen.getByText("host")).toBeInTheDocument();
    expect(fetchPacketDetailMock).toHaveBeenCalledTimes(2);
  });

  it("localizes the unselected and loading states", async () => {
    render(<PacketDetails sessionId="s1" />);
    expect(screen.getByText("No packet selected")).toBeInTheDocument();
    expect(
      screen.getByText("Click a row in the packet table"),
    ).toBeInTheDocument();

    let resolveDetail: (value: PacketDetail) => void = () => {};
    fetchPacketDetailMock.mockReturnValueOnce(
      new Promise<PacketDetail>((resolve) => {
        resolveDetail = resolve;
      }),
    );
    act(() => {
      useUiStore.getState().setSelectedPacket(5, 0);
    });
    expect(screen.getByText("Dissecting packet...")).toBeInTheDocument();

    await act(async () => {
      resolveDetail(makeDetail());
    });
  });

  it("falls back to the localized error message for non-Error rejections", async () => {
    fetchPacketDetailMock.mockRejectedValueOnce("nope");
    act(() => {
      useUiStore.getState().setSelectedPacket(5, 0);
    });
    render(<PacketDetails sessionId="s1" />);
    expect(
      await screen.findByText("Failed to load packet detail"),
    ).toBeInTheDocument();
  });
});

describe("formatHexDump", () => {
  it("pads offsets to at least 4 digits", () => {
    const lines = formatHexDump("00".repeat(32));
    expect(lines).toHaveLength(2);
    expect(lines[0].startsWith("0000  ")).toBe(true);
    expect(lines[1].startsWith("0010  ")).toBe(true);
  });

  it("widens the offset column for packets over 64 KiB", () => {
    const lines = formatHexDump("00".repeat(0x10000 + 1));
    expect(lines[0].startsWith("00000  ")).toBe(true);
    expect(lines[lines.length - 1].startsWith("10000  ")).toBe(true);
  });
});
