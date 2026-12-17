import { describe, expect, it } from "vitest";
import { formatBytes } from "@/lib/format";

describe("format helpers", () => {
  it("formats bytes across B, KB, MB and GB", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1023)).toBe("1023 B");
    expect(formatBytes(1024)).toBe("1.0 KB");
    expect(formatBytes(1024 * 1024)).toBe("1.0 MB");
    expect(formatBytes(1024 * 1024 * 1024)).toBe("1.00 GB");
    expect(formatBytes(1536 * 1024 * 1024)).toBe("1.50 GB");
  });
});
