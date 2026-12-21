import { describe, expect, it } from "vitest";
import {
  formatBytes,
  formatCompactCount,
  formatPacketLength,
  relativeTimeParts,
} from "@/lib/format";

describe("format helpers", () => {
  it("formats bytes across B, KB, MB and GB", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1023)).toBe("1023 B");
    expect(formatBytes(1024)).toBe("1.0 KB");
    expect(formatBytes(1024 * 1024)).toBe("1.0 MB");
    expect(formatBytes(1024 * 1024 * 1024)).toBe("1.00 GB");
    expect(formatBytes(1536 * 1024 * 1024)).toBe("1.50 GB");
  });

  it("formats raw packet lengths in plain bytes", () => {
    expect(formatPacketLength(0)).toBe("0 B");
    expect(formatPacketLength(60)).toBe("60 B");
    expect(formatPacketLength(1514)).toBe("1514 B");
  });

  it("formats compact counts with carry into the next unit", () => {
    expect(formatCompactCount(0)).toBe("0");
    expect(formatCompactCount(999)).toBe("999");
    expect(formatCompactCount(1234)).toBe("1.2k");
    expect(formatCompactCount(999_949)).toBe("999.9k");
    expect(formatCompactCount(999_950)).toBe("1.0M");
    expect(formatCompactCount(999_999)).toBe("1.0M");
    expect(formatCompactCount(1_000_000)).toBe("1.0M");
    expect(formatCompactCount(1_250_000)).toBe("1.3M");
  });
});

describe("relativeTimeParts", () => {
  const now = Date.parse("2026-12-21T12:00:00Z");
  const ago = (ms: number) => new Date(now - ms).toISOString();

  it("returns null for missing or unparseable timestamps", () => {
    expect(relativeTimeParts(null, now)).toBeNull();
    expect(relativeTimeParts(undefined, now)).toBeNull();
    expect(relativeTimeParts("", now)).toBeNull();
    expect(relativeTimeParts("not-a-timestamp", now)).toBeNull();
  });

  it("buckets sub-minute and future timestamps as just_now", () => {
    expect(relativeTimeParts(ago(0), now)).toEqual({ unit: "just_now" });
    expect(relativeTimeParts(ago(59_000), now)).toEqual({ unit: "just_now" });
    expect(relativeTimeParts(ago(-30_000), now)).toEqual({ unit: "just_now" });
  });

  it("buckets minutes, hours and days with their counts", () => {
    expect(relativeTimeParts(ago(60_000), now)).toEqual({
      unit: "minutes",
      count: 1,
    });
    expect(relativeTimeParts(ago(59 * 60_000), now)).toEqual({
      unit: "minutes",
      count: 59,
    });
    expect(relativeTimeParts(ago(60 * 60_000), now)).toEqual({
      unit: "hours",
      count: 1,
    });
    expect(relativeTimeParts(ago(23 * 3600_000), now)).toEqual({
      unit: "hours",
      count: 23,
    });
    expect(relativeTimeParts(ago(24 * 3600_000), now)).toEqual({
      unit: "days",
      count: 1,
    });
    expect(relativeTimeParts(ago(5 * 24 * 3600_000), now)).toEqual({
      unit: "days",
      count: 5,
    });
  });
});
