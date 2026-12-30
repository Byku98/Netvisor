import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadStaticMeasurementId } from "@/lib/analytics";

function mockResponse(
  body: unknown,
  options: { status?: number; jsonError?: boolean } = {},
) {
  const status = options.status ?? 200;
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => {
      if (options.jsonError) throw new SyntaxError("Unexpected token <");
      return body;
    },
  } as unknown as Response;
}

describe("loadStaticMeasurementId", () => {
  it("reads a valid GA4 ID from /ga4.json", async () => {
    const fetcher = vi.fn(async () =>
      mockResponse({ ga4MeasurementId: "G-ABC123" }),
    );
    const id = await loadStaticMeasurementId(fetcher as unknown as typeof fetch);

    expect(id).toBe("G-ABC123");
    expect(fetcher).toHaveBeenCalledWith(
      "/ga4.json",
      expect.objectContaining({ cache: "no-store" }),
    );
  });

  it("returns empty string for 404 (self-hosted has no /ga4.json)", async () => {
    const fetcher = vi.fn(async () => mockResponse("not found", { status: 404 }));
    await expect(
      loadStaticMeasurementId(fetcher as unknown as typeof fetch),
    ).resolves.toBe("");
  });

  it.each([
    ["missing field", {}],
    ["non-string field", { ga4MeasurementId: 123 }],
    ["malformed ID", { ga4MeasurementId: "G-bad!" }],
    ["non-GA4 ID", { ga4MeasurementId: "UA-12345-1" }],
    ["empty ID", { ga4MeasurementId: "" }],
  ])("ignores %s", async (_label, body) => {
    const fetcher = vi.fn(async () => mockResponse(body));
    await expect(
      loadStaticMeasurementId(fetcher as unknown as typeof fetch),
    ).resolves.toBe("");
  });

  it("returns empty string when the body is not JSON (SPA fallback HTML)", async () => {
    const fetcher = vi.fn(async () => mockResponse(null, { jsonError: true }));
    await expect(
      loadStaticMeasurementId(fetcher as unknown as typeof fetch),
    ).resolves.toBe("");
  });

  it("returns empty string on network error", async () => {
    const fetcher = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    });
    await expect(
      loadStaticMeasurementId(fetcher as unknown as typeof fetch),
    ).resolves.toBe("");
  });

  it("aborts a hung fetch after the timeout and returns empty string", async () => {
    vi.useFakeTimers();
    try {
      const fetcher = vi.fn(
        (_url: RequestInfo | URL, init?: RequestInit) =>
          new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(new DOMException("Aborted", "AbortError"));
            });
          }),
      );
      const pending = loadStaticMeasurementId(
        fetcher as unknown as typeof fetch,
      );
      await vi.advanceTimersByTimeAsync(4000);
      await expect(pending).resolves.toBe("");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("initAnalytics", () => {
  beforeEach(() => {
    vi.resetModules();
    document.head.innerHTML = "";
    delete (window as unknown as Record<string, unknown>).dataLayer;
    delete (window as unknown as Record<string, unknown>).gtag;
  });

  afterEach(() => {
    vi.resetModules();
  });

  it("injects gtag.js once for a valid ID and queues js + config", async () => {
    const { initAnalytics } = await import("@/lib/analytics");
    initAnalytics("G-ABC123");
    initAnalytics("G-OTHER999");

    const scripts = document.head.querySelectorAll(
      'script[src*="googletagmanager.com/gtag/js"]',
    );
    expect(scripts).toHaveLength(1);
    expect(scripts[0].getAttribute("src")).toBe(
      "https://www.googletagmanager.com/gtag/js?id=G-ABC123",
    );
    expect(typeof window.gtag).toBe("function");
    const queue = window.dataLayer as unknown[];
    expect(queue).toHaveLength(2);
    // Regression #102: entries must be the Arguments object, not plain
    // Arrays — gtag.js silently ignores Array commands and sends no hits.
    for (const entry of queue) {
      expect(Array.isArray(entry)).toBe(false);
      expect(Object.prototype.toString.call(entry)).toBe("[object Arguments]");
    }
    const jsCmd = queue[0] as ArrayLike<unknown>;
    const configCmd = queue[1] as ArrayLike<unknown>;
    expect(jsCmd[0]).toBe("js");
    expect(Array.from(configCmd)).toEqual(["config", "G-ABC123"]);
  });

  it.each([[""], [undefined], ["UA-12345"], ["G-bad!"], ["G-"]])(
    "is a silent no-op for invalid id %j",
    async (id) => {
      const { initAnalytics } = await import("@/lib/analytics");
      initAnalytics(id);
      expect(document.head.querySelectorAll("script")).toHaveLength(0);
      expect(window.dataLayer).toBeUndefined();
      expect(window.gtag).toBeUndefined();
    },
  );
});
