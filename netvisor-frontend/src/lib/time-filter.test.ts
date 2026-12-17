import { describe, expect, it } from "vitest";
import {
  formatClock,
  formatIsoClock,
  parseClockText,
  resolveAnchorEpoch,
} from "@/lib/time-filter";

describe("time-filter helpers", () => {
  it("parses valid UTC clock text into seconds of day", () => {
    expect(parseClockText("01:02:03.5")).toBe(3723.5);
    expect(parseClockText(" 12:30 ")).toBe(45000);
  });

  it("rejects malformed or out-of-range clock text", () => {
    expect(parseClockText("24:00:00")).toBeNull();
    expect(parseClockText("12:60")).toBeNull();
    expect(parseClockText("not-a-clock")).toBeNull();
  });

  it("formats epoch seconds as UTC clock with trailing fractional zeros trimmed", () => {
    expect(formatClock(0)).toBe("00:00:00");
    expect(formatClock(43200.25)).toBe("12:00:00.25");
  });

  it("resolves clock anchors to epoch seconds against the capture start UTC date", () => {
    const midnight = resolveAnchorEpoch(0, "2026-01-02T15:00:00Z");
    expect(midnight).toBe(Date.UTC(2026, 0, 2) / 1000);
    const noon = resolveAnchorEpoch(parseClockText("12:00")!, "2026-01-02T15:00:00Z");
    expect(noon).toBe(Date.UTC(2026, 0, 2, 12, 0) / 1000);
    const fractional = resolveAnchorEpoch(parseClockText("12:00:00.25")!, "2026-01-02T15:00:00Z");
    expect(fractional).toBe(Date.UTC(2026, 0, 2, 12, 0) / 1000 + 0.25);
  });

  it("formats ISO clocks as UTC clock text", () => {
    expect(formatIsoClock("2026-01-02T03:04:05.500Z")).toBe("03:04:05.5");
    expect(formatIsoClock("not-a-date")).toBe("not-a-date");
  });
});
