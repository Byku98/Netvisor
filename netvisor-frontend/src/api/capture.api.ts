/** Capture API client — live-capture agents + owner-scoped missions. */

import type {
  CaptureAgentOut,
  MissionCreateRequest,
  MissionOut,
} from "@/types/capture.types";

const API_BASE = import.meta.env.VITE_API_URL ?? "/api";

/** Error carrying the HTTP status so views can react (401 → sign-in hint). */
export class CaptureApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function captureFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, init);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const detail = (error as { detail?: string }).detail;
    throw new CaptureApiError(
      response.status,
      detail ?? `Capture request failed (${response.status})`,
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
 * SSE stream URL for one mission's live merged topology
 * (GET /capture/missions/{id}/stream). Same API-base convention as every
 * other capture call: `/api` in dev (Vite proxy), `/backend/api` in prod.
 * Auth is the JWT cookie — same-origin EventSource sends it by default.
 */
export function missionStreamUrl(missionId: string): string {
  return `${API_BASE}/capture/missions/${missionId}/stream`;
}
