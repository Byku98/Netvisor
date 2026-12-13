import { StrictMode, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { GoogleOAuthProvider } from "@react-oauth/google";
import { useAuthStore } from "@/stores/auth.store";
import { useConfigStore } from "@/stores/config.store";
import { initAnalytics } from "@/lib/analytics";
import type { MissionCapsConfig } from "@/types/capture.types";
import { App } from "./App";

// Deploy guard: a prod bundle built WITHOUT VITE_API_URL falls back to "/api",
// which only works under the Vite dev proxy — on netvisor.tomaszbyczek.pl it
// 404s every API call (the backend lives under /backend). Fail loudly here
// instead of mysteriously in the Network tab. An EXPLICIT VITE_API_URL=/api
// build is legitimate (the Docker image serves / and /api from one origin),
// so only the unset case trips the guard.
if (
  import.meta.env.VITE_API_URL === undefined &&
  !window.location.hostname.startsWith("localhost")
) {
  // eslint-disable-next-line no-console
  console.error(
    "[NetVisor] This bundle was built without VITE_API_URL — API calls target " +
      window.location.origin +
      "/api and will 404. Rebuild with MSYS_NO_PATHCONV=1 VITE_API_URL=/backend/api and redeploy the dist.",
  );
}
import "./index.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 5 * 60 * 1000,
      retry: 1,
    },
  },
});

/** API base — same pattern as api modules (Vite proxy locally, /backend/api in prod). */
const API_BASE = import.meta.env.VITE_API_URL ?? "/api";

/** Wrapper that checks auth state on mount. */
function AppWithAuth() {
  const fetchMe = useAuthStore((s) => s.fetchMe);

  useEffect(() => {
    fetchMe();
  }, [fetchMe]);

  return <App />;
}

/**
 * Boot: fetch public runtime config (Google client ID, GA4 measurement ID)
 * from the backend, then mount the app. Works identically for localhost
 * (Vite proxy) and production (same bundle, different API base) — no
 * build-time client ID.
 */
async function boot() {
  let googleClientId = "";
  let ga4MeasurementId = "";
  try {
    const res = await fetch(`${API_BASE}/config`);
    if (res.ok) {
      const cfg = await res.json();
      googleClientId = cfg.googleClientId ?? "";
      useConfigStore.getState().setGoogleClientId(googleClientId);
      // Older backends omit ga4MeasurementId — stays "" = analytics OFF.
      if (typeof cfg.ga4MeasurementId === "string") {
        ga4MeasurementId = cfg.ga4MeasurementId;
        if (cfg.ga4MeasurementId) {
          useConfigStore.getState().setGa4MeasurementId(cfg.ga4MeasurementId);
        }
      }
      if (cfg.maxUploadBytes) {
        useConfigStore.getState().setMaxUploadBytes(cfg.maxUploadBytes);
      }
      // Older backends omit maxBundleBytes — the store keeps its 15 MB
      // fallback (matches the backend's shipped default) in that case.
      if (typeof cfg.maxBundleBytes === "number" && cfg.maxBundleBytes > 0) {
        useConfigStore.getState().setMaxBundleBytes(cfg.maxBundleBytes);
      }
      if (Array.isArray(cfg.searchFields)) {
        useConfigStore.getState().setSearchFields(cfg.searchFields);
      }
      // Live-capture mission caps (issue #16/#29). Older backends omit
      // the fields — the store keeps the backend's shipped defaults
      // (900 s / 10 hosts / 300 MiB) as fallbacks.
      const caps = cfg as Partial<MissionCapsConfig>;
      if (
        typeof caps.maxMissionDurationSec === "number" &&
        caps.maxMissionDurationSec > 0
      ) {
        useConfigStore.getState().setMaxMissionDurationSec(caps.maxMissionDurationSec);
      }
      if (typeof caps.maxHostsPerMission === "number" && caps.maxHostsPerMission > 0) {
        useConfigStore.getState().setMaxHostsPerMission(caps.maxHostsPerMission);
      }
      if (typeof caps.maxMissionBytes === "number" && caps.maxMissionBytes > 0) {
        useConfigStore.getState().setMaxMissionBytes(caps.maxMissionBytes);
      }
    }
  } catch {
    // Backend unreachable — app still renders; Google button just won't work.
  }

  // Demo-only GA4: no-ops (zero trace) unless the backend served a
  // well-formed Measurement ID.
  initAnalytics(ga4MeasurementId);

  const root = document.getElementById("root");
  if (!root) throw new Error("Root element not found");

  const appTree = (
    <QueryClientProvider client={queryClient}>
      <AppWithAuth />
    </QueryClientProvider>
  );

  createRoot(root).render(
    <StrictMode>
      {googleClientId ? (
        <GoogleOAuthProvider clientId={googleClientId}>{appTree}</GoogleOAuthProvider>
      ) : (
        appTree
      )}
    </StrictMode>,
  );
}

void boot();
