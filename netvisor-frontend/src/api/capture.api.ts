/** Capture API client — live-capture agents + owner-scoped missions. */

import type {
  AgentManifestRequest,
  CaptureAgentOut,
  MissionCreateRequest,
  MissionOut,
  PreFlightIssue,
} from "@/types/capture.types";

const API_BASE = import.meta.env.VITE_API_URL ?? "/api";

/**
 * Error carrying the HTTP status so views can react (401 → sign-in hint).
 * `issues` carries the per-host pre-flight list when the error detail was
 * the list shape (POST /capture/missions hard block, issue #16) — null for
 * every other error (mission-level 400s keep plain string details).
 */
export class CaptureApiError extends Error {
  status: number;
  issues: PreFlightIssue[] | null;

  constructor(
    status: number,
    message: string,
    issues: PreFlightIssue[] | null = null,
  ) {
    super(message);
    this.status = status;
    this.issues = issues;
  }
}

/** Type-guard for one detail-list entry of the pre-flight 400. */
function isPreFlightIssue(value: unknown): value is PreFlightIssue {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as { agent_cn?: unknown }).agent_cn === "string" &&
    typeof (value as { reason?: unknown }).reason === "string"
  );
}

/**
 * Collect the per-host issues from an array-shaped error detail. Entries
 * that do not match the PreFlightIssue shape are ignored — FastAPI's own
 * 422 detail arrays ({loc, msg, ...}) match neither key and stay on the
 * generic error path.
 */
function parsePreFlightIssues(detail: unknown[]): PreFlightIssue[] | null {
  const issues = detail.filter(isPreFlightIssue);
  return issues.length > 0 ? issues : null;
}

/**
 * Type-guard for one entry of FastAPI's request-validation 422 detail
 * array ({loc: [...], msg, type, ...} — msg is the only reliably useful
 * field for display).
 */
function isValidationErrorEntry(
  value: unknown,
): value is { loc?: unknown[]; msg: string } {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as { msg?: unknown }).msg === "string"
  );
}

/**
 * Render a FastAPI 422 detail array ("body.approved_ports: Port out of
 * range...") as one readable line. Null when the entries are not
 * validation-shaped — the caller then keeps the generic message. Runs
 * only when the detail did NOT parse as pre-flight issues, so the
 * create-mission pre-flight 400 keeps its dedicated message.
 */
function formatValidationErrorDetail(detail: unknown[]): string | null {
  if (!detail.every(isValidationErrorEntry)) return null;
  return detail
    .map((entry) => {
      const loc = Array.isArray(entry.loc)
        ? entry.loc.filter((part) => part !== "body").join(".")
        : "";
      return loc ? `${loc}: ${entry.msg}` : entry.msg;
    })
    .join("; ");
}

async function captureFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, init);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const detail = (error as { detail?: unknown }).detail;
    // List-shaped detail = the create-mission pre-flight 400 (issue #16):
    // surface the per-host issues typed so the UI can render a per-host
    // failure panel instead of the generic error.
    if (Array.isArray(detail)) {
      const issues = parsePreFlightIssues(detail);
      throw new CaptureApiError(
        response.status,
        issues
          ? "pre-flight failed for one or more hosts"
          : // Not pre-flight-shaped (e.g. a FastAPI 422): surface the
            // validation messages instead of a bare status-code line.
            formatValidationErrorDetail(detail) ??
            `Capture request failed (${response.status})`,
        issues,
      );
    }
    throw new CaptureApiError(
      response.status,
      typeof detail === "string"
        ? detail
        : `Capture request failed (${response.status})`,
    );
  }
  return response.json() as Promise<T>;
}

/**
 * List the capture agents known to the registry, with capability sheets
 * (interfaces w/ IPs/MTU/state + listening ports). Owner-scoped mission
 * API auth applies (JWT cookie).
 */
export async function fetchCaptureAgents(): Promise<CaptureAgentOut[]> {
  return captureFetch<CaptureAgentOut[]>("/capture/agents");
}

/** Create a capture mission. 201 MissionOut; 400 validation / 409 cap. */
export async function createMission(
  body: MissionCreateRequest,
): Promise<MissionOut> {
  return captureFetch<MissionOut>("/capture/missions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/**
 * Approve (upsert) a capture agent's allowlist manifest. FULL REPLACE —
 * the stored manifest is overwritten wholesale, and allow_unfiltered_capture
 * always lands as False (backend stores it; it is not part of the body).
 * Returns the updated CaptureAgentOut; 404 unknown CN, 422 invalid body.
 */
export async function approveAgentManifest(
  cn: string,
  body: AgentManifestRequest,
): Promise<CaptureAgentOut> {
  return captureFetch<CaptureAgentOut>(
    `/capture/agents/${encodeURIComponent(cn)}/manifest`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
  );
}

/** List the caller's own missions, newest first (backend enforces scope). */
export async function fetchMissions(): Promise<MissionOut[]> {
  return captureFetch<MissionOut[]>("/capture/missions");
}

/** Mission detail, own-only (foreign or missing ids both 404). */
export async function fetchMission(missionId: string): Promise<MissionOut> {
  return captureFetch<MissionOut>(`/capture/missions/${missionId}`);
}

/**
 * Request a mission stop: every non-terminal task flips to the NV-internal
 * "stopping" state; the agent's frames drive the actual transition.
 * 409 when the mission is already terminal.
 */
export async function stopMission(missionId: string): Promise<MissionOut> {
  return captureFetch<MissionOut>(`/capture/missions/${missionId}/stop`, {
    method: "POST",
  });
}

/**
 * Request a stop for ONE host's task of a mission (issue #32): only that
 * task flips to the NV-internal "stopping" state — the whole-mission stop
 * (stopMission above) is unchanged. The agent's frames still drive the
 * actual transition. 404 when the mission is foreign/missing or has no
 * task for agent_cn; 409 when THAT task is already terminal.
 */
export async function stopMissionTask(
  missionId: string,
  agentCn: string,
): Promise<MissionOut> {
  return captureFetch<MissionOut>(
    `/capture/missions/${missionId}/stop/${encodeURIComponent(agentCn)}`,
    { method: "POST" },
  );
}

/**
 * SSE stream URL for one mission's live merged topology
 * (GET /capture/missions/{id}/stream). Same API-base convention as every
 * other capture call: `/api` in dev (Vite proxy), `/backend/api` in prod.
 * Auth is the JWT cookie — same-origin EventSource sends it by default.
 */
export function missionStreamUrl(missionId: string): string {
  return `${API_BASE}/capture/missions/${missionId}/stream`;
}
