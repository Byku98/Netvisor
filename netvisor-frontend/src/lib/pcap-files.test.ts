import { describe, expect, it, vi } from "vitest";
import { hasPcapExtension, hasPcapMagic, sha256Hex } from "@/lib/pcap-files";

/**
 * Minimal File stand-in for jsdom, whose Blob implementation lacks
 * arrayBuffer(); only the methods used by pcap-files are provided.
 */
function makeFile(bytes: number[]): File {
  const data = new Uint8Array(bytes);
  const toArrayBuffer = (chunk: Uint8Array): ArrayBuffer => {
    const copy = new Uint8Array(chunk.length);
    copy.set(chunk);
    return copy.buffer;
  };
  return {
    slice: (start = 0, end = data.length) => ({
      arrayBuffer: async () => toArrayBuffer(data.slice(start, end)),
    }),
    arrayBuffer: async () => toArrayBuffer(data),
  } as unknown as File;
}

describe("pcap-files helpers", () => {
  it("accepts pcap/pcapng extensions case-insensitively", () => {
    expect(hasPcapExtension("capture.pcap")).toBe(true);
    expect(hasPcapExtension("CAPTURE.PCAPNG")).toBe(true);
    expect(hasPcapExtension("notes.txt")).toBe(false);
  });

  it("recognizes pcapng and pcap magic bytes and rejects other content", async () => {
    const pcapng = makeFile([0x0a, 0x0d, 0x0d, 0x0a, 0x00]);
    const text = makeFile([0x6e, 0x6f, 0x74, 0x20, 0x61]);
    const short = makeFile([0x0a, 0x0d]);

    expect(await hasPcapMagic(pcapng)).toBe(true);
    expect(await hasPcapMagic(text)).toBe(false);
    expect(await hasPcapMagic(short)).toBe(false);
  });

  it("formats a SHA-256 digest as lowercase hex and returns null without subtle crypto", async () => {
    const file = makeFile([0x68, 0x65, 0x6c, 0x6c, 0x6f]);

    vi.stubGlobal("crypto", {
      subtle: {
        digest: async () => new Uint8Array([0x0a, 0xff, 0x00]).buffer,
      },
    });
    try {
      expect(await sha256Hex(file)).toBe("0aff00");
    } finally {
      vi.unstubAllGlobals();
    }

    vi.stubGlobal("crypto", {});
    try {
      expect(await sha256Hex(file)).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
