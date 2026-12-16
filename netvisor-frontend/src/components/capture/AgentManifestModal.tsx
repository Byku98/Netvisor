/**
 * Manifest view modal for one capture agent (issue #52) — displays the
 * agent's approved allowlist manifest (ports, interfaces, notes).
 *
 * SECURITY DECISION: the manifest is deliberately READ-ONLY in the UI.
 * Manifests are updated manually on the server (via the API — e.g. curl
 * against PUT /api/capture/agents/{cn}/manifest), never from the browser.
 * The backend PUT endpoint stays available for those server-side updates;
 * the UI offers no form for it on purpose.
 *
 * Modal shell follows LoginModal (fixed overlay, zinc panel); the token
 * classes remap under html.light, so the light theme follows automatically.
 */

import type { CaptureAgentOut } from "@/types/capture.types";
import { useI18n } from "@/i18n";
import { X } from "lucide-react";

interface AgentManifestModalProps {
  agent: CaptureAgentOut;
  onClose: () => void;
}

export function AgentManifestModal({ agent, onClose }: AgentManifestModalProps) {
  const { t } = useI18n();
  const manifest = agent.approved_manifest ?? null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center">
      {/* Backdrop */}
      <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" onClick={onClose} />

      {/* Modal — scrollable: a long stored manifest must not overflow the screen. */}
      <div className="relative max-h-[90vh] w-full max-w-md mx-4 overflow-y-auto rounded-xl border border-zinc-700 bg-zinc-900 p-6 shadow-2xl">
        {/* Close button */}
        <button
          type="button"
          onClick={onClose}
          className="absolute top-4 right-4 text-zinc-500 transition-colors hover:text-zinc-300"
        >
          <X className="h-5 w-5" />
        </button>

        {/* Title */}
        <h2 className="text-xl font-bold text-zinc-100">{t("captureManifestTitle")}</h2>
        <p className="truncate text-xs text-zinc-500" title={agent.cn}>
          {agent.cn}
        </p>
        <p className="mt-1 mb-4 text-sm text-zinc-500">{t("captureManifestSubtitle")}</p>

        {/* Stored manifest — what the host currently captures under. Hosts
            without an approved manifest get an explicit empty state (the
            dropdowns already flag them "(not approved)"). */}
        {manifest != null ? (
          <div className="mb-4 space-y-2 rounded-lg border border-zinc-800 bg-zinc-800/50 p-3 text-xs">
            <p className="text-[11px] font-medium uppercase tracking-wide text-zinc-500">
              {t("captureManifestCurrentTitle")}
            </p>
            <div className="flex gap-2">
              <span className="w-28 shrink-0 text-zinc-500">{t("captureManifestPortsLabel")}</span>
              <span className="min-w-0 flex-1 break-words text-zinc-300" title={(manifest.approved_ports ?? []).join(", ") || undefined}>
                {(manifest.approved_ports ?? []).join(", ") || t("captureManifestNone")}
              </span>
            </div>
            <div className="flex gap-2">
              <span className="w-28 shrink-0 text-zinc-500">{t("captureManifestInterfacesLabel")}</span>
              <span className="min-w-0 flex-1 break-words text-zinc-300" title={(manifest.approved_interfaces ?? []).join(", ") || undefined}>
                {(manifest.approved_interfaces ?? []).join(", ") || t("captureManifestNone")}
              </span>
            </div>
            {manifest.notes && (
              <div className="flex gap-2">
                <span className="w-28 shrink-0 text-zinc-500">{t("captureManifestNotesLabel")}</span>
                <span className="min-w-0 flex-1 whitespace-pre-wrap break-words text-zinc-300">{manifest.notes}</span>
              </div>
            )}
          </div>
        ) : (
          <div className="mb-4 rounded-lg border border-zinc-800 bg-zinc-800/50 p-3 text-xs text-zinc-400">
            {t("captureManifestEmpty")}
          </div>
        )}

        {/* Security note: the UI never edits manifests — server-side only. */}
        <p className="text-[11px] text-zinc-500">{t("captureManifestReadOnlyHint")}</p>
      </div>
    </div>
  );
}
