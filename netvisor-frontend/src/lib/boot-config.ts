/**
 * Boot-time runtime config (GET /api/config) fetching + store hydration.
 *
 * Boot must never block rendering on this request: the shared demo host
 * intermittently rate-limits (429, sometimes Retry-After: 300) or hangs API
 * calls. The app shell renders immediately with shipped defaults and this
 * module hydrates the config store when the backend answers.
 */
import { useConfigStore } from "@/stores/config.store";
import type { MissionCapsConfig } from "@/types/capture.types";

/** Shape of GET /api/config (all fields optional: older backends omit some). */
export interface RuntimeConfig extends MissionCapsConfig {
  googleClientId?: string;
  ga4MeasurementId?: string;
  maxUploadBytes?: number;
  maxBundleBytes?: number;
  searchFields?: string[];
}

export interface FetchRuntimeConfigOptions {
  fetcher?: typeof fetch;
  /** Total attempts including the first (default 2: one retry). */
  maxAttempts?: number;
  /** Per-attempt timeout; aborting is treated like a network error (default 5 s). */
  attemptTimeoutMs?: number;
  /** Base backoff for network/5xx retries, doubled per attempt (default 2 s). */
  retryBaseDelayMs?: number;
  /** 429 Retry-After values above this are not waited out (default 10 s). */
  maxRetryAfterMs?: number;
  sleep?: (ms: number) => Promise<void>;
}

const DEFAULT_MAX_ATTEMPTS = 2;
const DEFAULT_ATTEMPT_TIMEOUT_MS = 5000;
const DEFAULT_RETRY_BASE_DELAY_MS = 2000;
const DEFAULT_MAX_RETRY_AFTER_MS = 10_000;

/** Parse a Retry-After header (delta-seconds or HTTP-date) into ms; null = unusable. */
function parseRetryAfterMs(header: string | null, now = Date.now()): number | null {
  if (!header) return null;
  const trimmed = header.trim();
  if (/^\d+(\.\d+)?$/.test(trimmed)) {
    const seconds = Number(trimmed);
    return seconds > 0 ? seconds * 1000 : null;
  }
  const date = Date.parse(trimmed);
  if (Number.isNaN(date)) return null;
  const delta = date - now;
  return delta > 0 ? delta : null;
}

/**
 * Fetch runtime config with a timeout and bounded, gentle retries.
 * Retries only on network errors/timeouts, 5xx, and 429 with a short
 * Retry-After. A long 429 Retry-After (LiteSpeed's 300 s) gives up instead
 * of hammering the shared host. Returns null when unavailable.
 */
export async function fetchRuntimeConfig(
  apiBase: string,
  options: FetchRuntimeConfigOptions = {},
): Promise<RuntimeConfig | null> {
  const {
    fetcher = fetch,
    maxAttempts = DEFAULT_MAX_ATTEMPTS,
    attemptTimeoutMs = DEFAULT_ATTEMPT_TIMEOUT_MS,
    retryBaseDelayMs = DEFAULT_RETRY_BASE_DELAY_MS,
    maxRetryAfterMs = DEFAULT_MAX_RETRY_AFTER_MS,
    sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)),
  } = options;

  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    let retryDelayMs = retryBaseDelayMs * 2 ** (attempt - 1);
    let retryable = false;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), attemptTimeoutMs);
    try {
      const res = await fetcher(`${apiBase}/config`, {
        signal: controller.signal,
      });
      if (res.ok) {
        return (await res.json()) as RuntimeConfig;
      }
      if (res.status === 429) {
        const retryAfterMs = parseRetryAfterMs(res.headers.get("Retry-After"));
        // Long rate-limit windows mean the backend is unavailable for this
        // page load — stop instead of probing (probes extend the throttle).
        if (retryAfterMs === null || retryAfterMs > maxRetryAfterMs) return null;
        retryable = true;
        retryDelayMs = retryAfterMs;
      } else if (res.status >= 500) {
        retryable = true;
      } else {
        return null;
      }
    } catch {
      // Network error, timeout/abort or unreadable body — retry if attempts remain.
      retryable = true;
    } finally {
      clearTimeout(timer);
    }
    if (!retryable || attempt === maxAttempts) return null;
    await sleep(retryDelayMs);
  }
  return null;
}

/**
 * Hydrate the config store from a /api/config payload. Mirrors the backend
 * shipped defaults for omitted fields (older backends), same as before.
 */
export function applyRuntimeConfig(cfg: RuntimeConfig): void {
  const store = useConfigStore.getState();
  store.setGoogleClientId(cfg.googleClientId ?? "");
  if (typeof cfg.ga4MeasurementId === "string" && cfg.ga4MeasurementId) {
    store.setGa4MeasurementId(cfg.ga4MeasurementId);
  }
  if (cfg.maxUploadBytes) {
    store.setMaxUploadBytes(cfg.maxUploadBytes);
  }
  if (typeof cfg.maxBundleBytes === "number" && cfg.maxBundleBytes > 0) {
    store.setMaxBundleBytes(cfg.maxBundleBytes);
  }
  if (Array.isArray(cfg.searchFields)) {
    store.setSearchFields(cfg.searchFields);
  }
  if (
    typeof cfg.maxMissionDurationSec === "number" &&
    cfg.maxMissionDurationSec > 0
  ) {
    store.setMaxMissionDurationSec(cfg.maxMissionDurationSec);
  }
  if (
    typeof cfg.maxHostsPerMission === "number" &&
    cfg.maxHostsPerMission > 0
  ) {
    store.setMaxHostsPerMission(cfg.maxHostsPerMission);
  }
  if (typeof cfg.maxMissionBytes === "number" && cfg.maxMissionBytes > 0) {
    store.setMaxMissionBytes(cfg.maxMissionBytes);
  }
}
