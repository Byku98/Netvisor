/**
 * Manifest approve/view modal for one capture agent (issue #52) — the UI
 * for PUT /api/capture/agents/{cn}/manifest. Mounted only while open (the
 * parent conditionally renders it), so the form always seeds from the
 * agent's CURRENT manifest: an absent manifest opens as a first approval,
 * an existing one pre-fills the replace form and shows the stored lists.
 *
 * Semantics note: approval is a FULL REPLACE upsert (the backend never
 * merges) and always stores allow_unfiltered_capture=False — that key is
 * deliberately not sent (the backend schema forbids extra keys). An empty
 * approval (no ports, no interfaces) is valid and is the only way to deny
 * capture on a host, since there is no dedicated revoke endpoint — the UI
 * says so instead of blocking it. Modal shell follows LoginModal (fixed
 * overlay, zinc panel); the token classes remap under html.light, so the
 * light theme follows automatically.
 */

import { useState } from "react";
import type { AgentManifestRequest, CaptureAgentOut } from "@/types/capture.types";
import { approveAgentManifest } from "@/api/capture.api";
import { useI18n } from "@/i18n";
import { Loader2, X } from "lucide-react";

/** Backend cap for approved ports (schemas/capture.py _MAX_APPROVED_PORTS). */
const MAX_PORTS = 64;
/** Backend cap for approved interfaces (_MAX_APPROVED_INTERFACES). */
const MAX_INTERFACES = 32;

/** Tagged parse result — ports must be whole numbers in 1-65535. */
function parsePortsInput(raw: string): {
  ports: number[];
  error: "invalid" | "tooMany" | null;
} {
  const tokens = raw.split(/[\s,]+/).filter(Boolean);
  const ports: number[] = [];
  for (const token of tokens) {
    if (!/^\d+$/.test(token)) return { ports: [], error: "invalid" };
    const port = Number(token);
    if (port < 1 || port > 65535) return { ports: [], error: "invalid" };
    if (!ports.includes(port)) ports.push(port);
  }
  if (ports.length > MAX_PORTS) return { ports: [], error: "tooMany" };
  return { ports, error: null };
}

/** Tagged parse result — interface names, comma/space separated. Backend
 *  strips + rejects empty names; splitting on whitespace already drops those. */
function parseInterfacesInput(raw: string): {
  interfaces: string[];
  error: "tooMany" | null;
} {
  const interfaces = [...new Set(raw.split(/[\s,]+/).filter(Boolean))];
  if (interfaces.length > MAX_INTERFACES) return { interfaces: [], error: "tooMany" };
  return { interfaces, error: null };
}

interface AgentManifestModalProps {
  agent: CaptureAgentOut;
  onClose: () => void;
  /** Receives the PUT response (updated CaptureAgentOut) on success. */
  onSaved: (agent: CaptureAgentOut) => void;
}

export function AgentManifestModal({
  agent,
  onClose,
  onSaved,
}: AgentManifestModalProps) {
  const { t } = useI18n();
  const manifest = agent.approved_manifest ?? null;

  const [portsInput, setPortsInput] = useState(() =>
    manifest?.approved_ports?.length ? manifest.approved_ports.join(", ") : "",
  );
  const [interfacesInput, setInterfacesInput] = useState(() =>
    manifest?.approved_interfaces?.length
      ? manifest.approved_interfaces.join(", ")
      : "",
  );
  const [notesInput, setNotesInput] = useState(() => manifest?.notes ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const parsedPorts = parsePortsInput(portsInput);
  const parsedInterfaces = parseInterfacesInput(interfacesInput);
  const trimmedNotes = notesInput.trim();
  const canSave = !saving && parsedPorts.error == null && parsedInterfaces.error == null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canSave) return;
    setSaving(true);
    setError(null);
    const body: AgentManifestRequest = {
      approved_ports: parsedPorts.ports,
      approved_interfaces: parsedInterfaces.interfaces,
    };
    if (trimmedNotes) body.notes = trimmedNotes; // empty → key omitted (backend stores null)
    try {
      const updated = await approveAgentManifest(agent.cn, body);
      onSaved(updated);
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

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

        {/* Stored manifest (replace case) — what the agent currently has. */}
        {manifest != null && (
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
            <p className="text-[11px] text-amber-400">{t("captureManifestReplaceWarning")}</p>
          </div>
        )}

        {/* Error */}
        {error && (
          <div className="mb-4 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm break-words text-red-400">
            {error}
          </div>
        )}

        {/* Form */}
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className="mb-1 block text-xs font-medium text-zinc-400" htmlFor="manifest-ports">
              {t("captureManifestPortsLabel")}
            </label>
            <input
              id="manifest-ports"
              type="text"
              value={portsInput}
              onChange={(e) => setPortsInput(e.target.value)}
              placeholder={t("captureManifestPortsPlaceholder")}
              className="w-full rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-2 text-sm text-zinc-200 placeholder-zinc-600 outline-none transition-colors focus:border-blue-500"
            />
            {parsedPorts.error ? (
              <p className="mt-1 text-[11px] text-rose-400">
                {parsedPorts.error === "invalid"
                  ? t("captureManifestPortsInvalid")
                  : t("captureManifestPortsTooMany")}
              </p>
            ) : (
              <p className="mt-1 text-[11px] text-zinc-600">{t("captureManifestPortsHint")}</p>
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs font-medium text-zinc-400" htmlFor="manifest-interfaces">
              {t("captureManifestInterfacesLabel")}
            </label>
            <input
              id="manifest-interfaces"
              type="text"
              value={interfacesInput}
              onChange={(e) => setInterfacesInput(e.target.value)}
              placeholder={t("captureManifestInterfacesPlaceholder")}
              className="w-full rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-2 text-sm text-zinc-200 placeholder-zinc-600 outline-none transition-colors focus:border-blue-500"
            />
            {parsedInterfaces.error ? (
              <p className="mt-1 text-[11px] text-rose-400">{t("captureManifestInterfacesTooMany")}</p>
            ) : (
              <p className="mt-1 text-[11px] text-zinc-600">{t("captureManifestInterfacesHint")}</p>
            )}
          </div>

          <div>
            <label className="mb-1 block text-xs font-medium text-zinc-400" htmlFor="manifest-notes">
              {t("captureManifestNotesLabel")}
            </label>
            <textarea
              id="manifest-notes"
              value={notesInput}
              onChange={(e) => setNotesInput(e.target.value)}
              maxLength={500}
              rows={2}
              className="w-full resize-none rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-2 text-sm text-zinc-200 outline-none transition-colors focus:border-blue-500"
            />
            <p className="mt-1 text-[11px] text-zinc-600">{t("captureManifestNotesHint")}</p>
          </div>

          {/* Approving nothing is valid (de-facto revoke — no separate endpoint) but must not be silent. */}
          {parsedPorts.ports.length === 0 && parsedInterfaces.interfaces.length === 0 && (
            <p className="text-[11px] text-zinc-500">{t("captureManifestEmptyNote")}</p>
          )}

          <button
            type="submit"
            disabled={!canSave}
            className="flex w-full items-center justify-center gap-2 rounded-lg bg-blue-600 py-2.5 text-sm font-medium text-white transition-colors hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {saving && <Loader2 className="h-4 w-4 animate-spin" />}
            {saving
              ? t("captureManifestSaving")
              : manifest != null
                ? t("captureManifestReplace")
                : t("captureManifestApprove")}
          </button>
        </form>
      </div>
    </div>
  );
}