import { beforeEach, describe, expect, it, vi } from "vitest";
import { applyRuntimeConfig, fetchRuntimeConfig } from "@/lib/boot-config";
import { useConfigStore } from "@/stores/config.store";

function mockResponse(
  body: unknown,
  options: { status?: number; headers?: Record<string, string> } = {},
) {
  const status = options.status ?? 200;
  const headers: Record<string, string> = {};
  for (const [k, v] of Object.entries(options.headers ?? {})) {
    headers[k.toLowerCase()] = v;
  }
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (name: string) => headers[name.toLowerCase()] ?? null },
    json: async () => body,
  } as unknown as Response;
}

function resetConfigStore() {
  useConfigStore.setState({
    maxUploadBytes: 5 * 1024 * 1024,
    maxBundleBytes: 15 * 1024 * 1024,
    searchFields: [],
    ga4MeasurementId: "",
    googleClientId: "",
    maxMissionDurationSec: 900,
    maxHostsPerMission: 10,
    maxMissionBytes: 300 * 1024 * 1024,
  });
}

describe("fetchRuntimeConfig", () => {
  it("returns the parsed config with the API base path", async () => {
    const fetcher = vi.fn(async () =>
      mockResponse({ googleClientId: "client-123", maxUploadBytes: 1024 }),
    );
    const cfg = await fetchRuntimeConfig("/backend/api", {
      fetcher: fetcher as unknown as typeof fetch,
    });
    expect(cfg).toEqual({ googleClientId: "client-123", maxUploadBytes: 1024 });
    expect(fetcher).toHaveBeenCalledWith(
      "/backend/api/config",
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
  });

  it("retries once after a network error", async () => {
    const sleep = vi.fn(async () => {});
    const fetcher = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(mockResponse({ googleClientId: "ok" }));
    const cfg = await fetchRuntimeConfig("/api", {
      fetcher: fetcher as unknown as typeof fetch,
      sleep,
      retryBaseDelayMs: 2000,
    });
    expect(cfg).toEqual({ googleClientId: "ok" });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(sleep).toHaveBeenCalledWith(2000);
  });

  it("retries 5xx and gives up after the attempt cap", async () => {
    const sleep = vi.fn(async () => {});
    const fetcher = vi.fn(async () => mockResponse(null, { status: 503 }));
    const cfg = await fetchRuntimeConfig("/api", {
      fetcher: fetcher as unknown as typeof fetch,
      sleep,
      retryBaseDelayMs: 2000,
    });
    expect(cfg).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(sleep).toHaveBeenCalledTimes(1);
    expect(sleep).toHaveBeenCalledWith(2000);
  });

  it("honors a short 429 Retry-After and retries", async () => {
    const sleep = vi.fn(async () => {});
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(
        mockResponse(null, { status: 429, headers: { "Retry-After": "1" } }),
      )
      .mockResolvedValueOnce(mockResponse({ googleClientId: "ok" }));
    const cfg = await fetchRuntimeConfig("/api", {
      fetcher: fetcher as unknown as typeof fetch,
      sleep,
      maxRetryAfterMs: 10000,
    });
    expect(cfg).toEqual({ googleClientId: "ok" });
    expect(sleep).toHaveBeenCalledWith(1000);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("gives up on a long 429 Retry-After without hammering or waiting", async () => {
    const sleep = vi.fn(async () => {});
    const fetcher = vi.fn(async () =>
      mockResponse(null, { status: 429, headers: { "Retry-After": "300" } }),
    );
    const cfg = await fetchRuntimeConfig("/api", {
      fetcher: fetcher as unknown as typeof fetch,
      sleep,
    });
    expect(cfg).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(sleep).not.toHaveBeenCalled();
  });

  it("gives up on a 429 without a usable Retry-After", async () => {
    const sleep = vi.fn(async () => {});
    const fetcher = vi.fn(async () => mockResponse(null, { status: 429 }));
    const cfg = await fetchRuntimeConfig("/api", {
      fetcher: fetcher as unknown as typeof fetch,
      sleep,
    });
    expect(cfg).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(sleep).not.toHaveBeenCalled();
  });

  it("does not retry other 4xx responses", async () => {
    const sleep = vi.fn(async () => {});
    const fetcher = vi.fn(async () => mockResponse(null, { status: 404 }));
    const cfg = await fetchRuntimeConfig("/api", {
      fetcher: fetcher as unknown as typeof fetch,
      sleep,
    });
    expect(cfg).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(sleep).not.toHaveBeenCalled();
  });

  it("aborts a hung attempt after the timeout", async () => {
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
      const pending = fetchRuntimeConfig("/api", {
        fetcher: fetcher as unknown as typeof fetch,
        maxAttempts: 1,
        attemptTimeoutMs: 5000,
      });
      await vi.advanceTimersByTimeAsync(5000);
      await expect(pending).resolves.toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("applyRuntimeConfig", () => {
  beforeEach(resetConfigStore);

  it("hydrates all present fields into the config store", () => {
    applyRuntimeConfig({
      googleClientId: "client-123",
      ga4MeasurementId: "G-ABC123",
      maxUploadBytes: 2048,
      maxBundleBytes: 4096,
      searchFields: ["info", "srcIp"],
      maxMissionDurationSec: 600,
      maxHostsPerMission: 4,
      maxMissionBytes: 1024,
    });
    const s = useConfigStore.getState();
    expect(s.googleClientId).toBe("client-123");
    expect(s.ga4MeasurementId).toBe("G-ABC123");
    expect(s.maxUploadBytes).toBe(2048);
    expect(s.maxBundleBytes).toBe(4096);
    expect(s.searchFields).toEqual(["info", "srcIp"]);
    expect(s.maxMissionDurationSec).toBe(600);
    expect(s.maxHostsPerMission).toBe(4);
    expect(s.maxMissionBytes).toBe(1024);
  });

  it("keeps shipped defaults for fields omitted by older backends", () => {
    applyRuntimeConfig({});
    const s = useConfigStore.getState();
    expect(s.googleClientId).toBe("");
    expect(s.ga4MeasurementId).toBe("");
    expect(s.maxUploadBytes).toBe(5 * 1024 * 1024);
    expect(s.maxBundleBytes).toBe(15 * 1024 * 1024);
    expect(s.searchFields).toEqual([]);
    expect(s.maxMissionDurationSec).toBe(900);
    expect(s.maxHostsPerMission).toBe(10);
    expect(s.maxMissionBytes).toBe(300 * 1024 * 1024);
  });
});
