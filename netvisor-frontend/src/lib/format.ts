/** Format bytes to human-readable string (B / KB / MB / GB). */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

/**
 * Language-neutral bucket for how long ago an ISO 8601 timestamp was:
 * `just_now` (< 1 min), `minutes` (< 1 h), `hours` (< 1 d), `days`.
 * The caller maps it to localized i18n strings. Returns null when the
 * timestamp is missing or unparseable so callers can fall back to a flat
 * label. Future timestamps (clock skew) clamp to `just_now`.
 */
export type RelativeTimeParts =
  | { unit: "just_now" }
  | { unit: "minutes" | "hours" | "days"; count: number };

export function relativeTimeParts(
  iso: string | null | undefined,
  now: number = Date.now(),
): RelativeTimeParts | null {
  if (!iso) return null;
  const then = new Date(iso).getTime();
  if (!Number.isFinite(then)) return null;
  const elapsedSec = Math.max(0, Math.floor((now - then) / 1000));
  if (elapsedSec < 60) return { unit: "just_now" };
  const minutes = Math.floor(elapsedSec / 60);
  if (minutes < 60) return { unit: "minutes", count: minutes };
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return { unit: "hours", count: hours };
  return { unit: "days", count: Math.floor(hours / 24) };
}
