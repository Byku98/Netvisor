/**
 * GA4 visitor analytics — demo-only, env-gated via the backend.
 *
 * Primary source: the demo deployment's static `/ga4.json` (written by the
 * FTP deploy job from the CI secret, never in the repo/build artifacts/Docker
 * image). Static files keep serving while the shared-host backend is
 * rate-limited or hanging, so page views still report during API outages.
 *
 * Fallback: `ga4MeasurementId` from GET /api/config (same env value layered
 * via `/backend/.env.ga4` on the backend). Empty/absent/malformed (every
 * self-hosted or Docker deployment, and older backends) = analytics OFF:
 * nothing is injected and no request to googletagmanager.com is ever made
 * (self-hosted boot issues one same-origin GET /ga4.json which 404s/is
 * ignored — the served page stays free of any third-party tracking request).
 */

/** GA4 measurement IDs look like "G-XXXXXXXXXX" — defensive against junk in env. */
const GA4_ID_PATTERN = /^G-[A-Z0-9]+$/;

/** Static config file served at the demo web root (absent on self-hosted). */
const STATIC_ANALYTICS_CONFIG_URL = "/ga4.json";

/** Bound the static-config fetch so a stalled host cannot delay analytics. */
const STATIC_CONFIG_TIMEOUT_MS = 4000;

/** Guard against double injection (boot runs once, but stay idempotent). */
let initialized = false;

declare global {
  interface Window {
    dataLayer?: unknown[];
    gtag?: (...args: unknown[]) => void;
  }
}

function isValidMeasurementId(value: unknown): value is string {
  return typeof value === "string" && GA4_ID_PATTERN.test(value);
}

/**
 * Read the demo-only static analytics config (`/ga4.json`, shape
 * `{ "ga4MeasurementId": "G-..." }`). Returns "" on 404, invalid JSON,
 * malformed ID, network failure or timeout — self-hosted deployments have no
 * such file, so this is a silent no-op there.
 */
export async function loadStaticMeasurementId(
  fetcher: typeof fetch = fetch,
): Promise<string> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), STATIC_CONFIG_TIMEOUT_MS);
  try {
    const res = await fetcher(STATIC_ANALYTICS_CONFIG_URL, {
      cache: "no-store",
      signal: controller.signal,
    });
    if (!res.ok) return "";
    const data: unknown = await res.json();
    if (
      typeof data !== "object" ||
      data === null ||
      !("ga4MeasurementId" in data)
    ) {
      return "";
    }
    const id = (data as { ga4MeasurementId?: unknown }).ga4MeasurementId;
    return isValidMeasurementId(id) ? id : "";
  } catch {
    return "";
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Inject the standard GA4 gtag snippet when — and only when — the backend
 * serves a well-formed Measurement ID. Idempotent: only the first valid
 * call has any effect; empty/missing/malformed IDs are a silent no-op.
 */
export function initAnalytics(measurementId: string | undefined): void {
  if (initialized) return;
  if (!isValidMeasurementId(measurementId)) return;
  initialized = true;

  // Standard GA4 snippet, step 1: async gtag.js loader.
  const script = document.createElement("script");
  script.async = true;
  script.src = `https://www.googletagmanager.com/gtag/js?id=${encodeURIComponent(measurementId)}`;
  document.head.appendChild(script);

  // Standard GA4 snippet, step 2: gtag bootstrap — gtag() only queues its
  // arguments onto dataLayer; gtag.js drains the queue when it arrives.
  // MUST push the `arguments` object, not a rest-args Array: gtag.js ignores
  // plain-array commands and silently sends zero collect hits (#102).
  window.dataLayer = window.dataLayer || [];
  window.gtag = function () {
    window.dataLayer?.push(arguments);
  };
  window.gtag("js", new Date());
  window.gtag("config", measurementId);
}
