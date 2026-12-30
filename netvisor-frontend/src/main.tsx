import { StrictMode, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useAuthStore } from "@/stores/auth.store";
import { initAnalytics, loadStaticMeasurementId } from "@/lib/analytics";
import { applyRuntimeConfig, fetchRuntimeConfig } from "@/lib/boot-config";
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
 * Fetch and apply runtime config when the backend answers. The static
 * `/ga4.json` ID wins when valid; `/config`'s ga4MeasurementId is only the
 * fallback (so analytics still initializes when the static file is absent).
 */
async function hydrateRuntimeConfig(
  staticIdPromise: Promise<string>,
): Promise<void> {
  const cfg = await fetchRuntimeConfig(API_BASE);
  if (!cfg) return;
  applyRuntimeConfig(cfg);
  const staticId = await staticIdPromise;
  if (!staticId) {
    initAnalytics(
      typeof cfg.ga4MeasurementId === "string"
        ? cfg.ga4MeasurementId
        : undefined,
    );
  }
}

/**
 * Boot: render immediately with shipped defaults; hydrate runtime config
 * (Google client ID, upload caps, search fields) in the background with a
 * timeout + bounded retry. GA4 initializes from the static demo config
 * independently of the backend, so analytics survives API rate-limiting.
 */
function boot() {
  const staticIdPromise = loadStaticMeasurementId();
  void staticIdPromise.then((id) => {
    if (id) initAnalytics(id);
  });
  void hydrateRuntimeConfig(staticIdPromise).catch(() => {});

  const root = document.getElementById("root");
  if (!root) throw new Error("Root element not found");

  createRoot(root).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <AppWithAuth />
      </QueryClientProvider>
    </StrictMode>,
  );
}

void boot();
