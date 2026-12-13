import { create } from "zustand";

/**
 * Public runtime config fetched from GET /api/config at boot.
 * Single source of truth for deployment-configurable values shown in the UI
 * (the backend setting is env-overridable per deployment — Docker/K8s friendly).
 */
interface AppConfigState {
  /** Max upload size in bytes — mirrors backend settings.max_upload_bytes. */
  maxUploadBytes: number;
  /** Max TOTAL bytes across all files of one multi-file upload — mirrors
   *  backend settings.max_bundle_bytes. Older backends omit the field; the
   *  15 MB default then matches the backend's shipped default. */
  maxBundleBytes: number;
  /** Fields covered by the free-text packet search — mirrors backend
   *  GET /api/config searchFields (single source of truth for the FE hint).
   *  Empty until /config responds (or on older backends without the field). */
  searchFields: string[];
  /** GA4 Measurement ID for demo-only visitor analytics — mirrors backend
   *  GET /api/config ga4MeasurementId. Empty string = analytics OFF (the
   *  default everywhere except the operator's demo deployment). */
  ga4MeasurementId: string;
  /** Google OAuth client ID served by GET /api/config. Empty string =
   *  this deployment has no Google sign-in configured: the Google button
   *  must NOT render (GoogleLogin crashes outside GoogleOAuthProvider,
   *  which main.tsx only mounts when a client ID exists). */
  googleClientId: string;
  /** Max mission duration in seconds — mirrors backend
   *  settings.capture_max_mission_duration_sec. Older backends omit the
   *  field; 900 matches the backend's shipped default (issue #16/#29:
   *  the composer reads it instead of hardcoding). */
  maxMissionDurationSec: number;
  /** Max hosts (per-host tasks) of one mission — mirrors backend
   *  settings.capture_max_hosts_per_mission; 10 = shipped default. */
  maxHostsPerMission: number;
  /** Per-mission byte budget (UNCOMPRESSED pcap) the backend splits
   *  evenly across the mission's hosts — mirrors backend
   *  settings.capture_max_mission_bytes_total (issue #29). */
  maxMissionBytes: number;
  setMaxUploadBytes: (bytes: number) => void;
  setMaxBundleBytes: (bytes: number) => void;
  setSearchFields: (fields: string[]) => void;
  setGa4MeasurementId: (id: string) => void;
  setGoogleClientId: (id: string) => void;
  setMaxMissionDurationSec: (sec: number) => void;
  setMaxHostsPerMission: (n: number) => void;
  setMaxMissionBytes: (bytes: number) => void;
}

export const useConfigStore = create<AppConfigState>()((set) => ({
  maxUploadBytes: 5 * 1024 * 1024, // sensible default until /config responds
  maxBundleBytes: 15 * 1024 * 1024, // fallback for older backends without the field
  searchFields: [], // empty = render no searched-fields hint (graceful)
  ga4MeasurementId: "", // empty = analytics OFF (self-hosted default)
  googleClientId: "", // empty = Google sign-in not configured on this deployment
  maxMissionDurationSec: 900, // fallback for older backends (backend default 900)
  maxHostsPerMission: 10, // fallback for older backends (backend default 10)
  maxMissionBytes: 300 * 1024 * 1024, // fallback (backend default 300 MiB)
  setMaxUploadBytes: (bytes) => set({ maxUploadBytes: bytes }),
  setMaxBundleBytes: (bytes) => set({ maxBundleBytes: bytes }),
  setSearchFields: (fields) => set({ searchFields: fields }),
  setGa4MeasurementId: (id) => set({ ga4MeasurementId: id }),
  setGoogleClientId: (id) => set({ googleClientId: id }),
  setMaxMissionDurationSec: (sec) => set({ maxMissionDurationSec: sec }),
  setMaxHostsPerMission: (n) => set({ maxHostsPerMission: n }),
  setMaxMissionBytes: (bytes) => set({ maxMissionBytes: bytes }),
}));

/** Bytes -> human MB label ("5 MB", "5.5 MB"). */
export function formatMb(bytes: number): string {
  const mb = bytes / (1024 * 1024);
  return `${Number.isInteger(mb) ? mb : mb.toFixed(1)} MB`;
}
