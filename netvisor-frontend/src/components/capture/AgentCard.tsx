/** One capture agent host: capability sheet + click-path filter selection. */

import type { CaptureAgentOut } from "@/types/capture.types";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import { Cpu, MonitorSmartphone, Trash2 } from "lucide-react";

/** Per-host filter selection state (all click-driven — nothing typed). */
export interface HostSelection {
  interfaces: string[];
  ports: number[];
  captureAll: boolean;
}

export const EMPTY_HOST_SELECTION: HostSelection = {
  interfaces: [],
  ports: [],
  captureAll: false,
};

/**
 * One removable "selected" chip — label + trashcan. The whole chip removes
 * that single element. Same trashcan language as TopologyFilters: rose on
 * hover, scale-down press feedback, blue-tinted body like the active
 * capture-everything toggle (selected = blue family in this card).
 */
function SelectedChip({
  label,
  onRemove,
  removeLabel,
}: {
  label: string;
  onRemove: () => void;
  removeLabel: string;
}) {
  return (
    <button
      type="button"
      onClick={onRemove}
      title={removeLabel}
      aria-label={removeLabel}
      className={cn(
        "flex items-center gap-1 px-2 py-1 rounded-md text-xs border transition-all active:scale-[0.95]",
        "bg-blue-950/40 border-blue-600/60 text-blue-300",
        "hover:border-rose-700 hover:text-rose-300",
      )}
    >
      <span className="max-w-[10rem] truncate">{label}</span>
      <Trash2 className="h-3 w-3 shrink-0" />
    </button>
  );
}

interface AgentCardProps {
  agent: CaptureAgentOut;
  selection: HostSelection;
  onChange: (next: HostSelection) => void;
}

/** Status dot + localized label for the agent connection state. */
function AgentStatus({ status }: { status: string }) {
  const { t } = useI18n();
  const online = status === "online";
  const offline = status === "offline";
  return (
    <span className="flex items-center gap-1.5 text-xs">
      <span
        className={cn(
          "h-2 w-2 rounded-full",
          online && "bg-emerald-400 animate-pulse",
          offline && "bg-zinc-500",
          !online && !offline && "border border-zinc-500",
        )}
      />
      <span className={cn(online ? "text-emerald-300" : "text-zinc-400")}>
        {online ? t("agentStatusOnline") : offline ? t("agentStatusOffline") : t("agentStatusUnknown")}
      </span>
    </span>
  );
}

export function AgentCard({ agent, selection, onChange }: AgentCardProps) {
  const { t } = useI18n();
  const capabilities = agent.capabilities;
  const interfaces = capabilities?.interfaces ?? [];
  const listeners = capabilities?.listeners ?? [];

  // Listeners may repeat a port for tcp+udp — group by port number (the
  // structured filter and the approved-ports allowlist are port-scoped).
  const portProtos = new Map<number, Set<string>>();
  for (const l of listeners) {
    const set = portProtos.get(l.port) ?? new Set<string>();
    set.add(l.proto);
    portProtos.set(l.port, set);
  }
  const ports = [...portProtos.keys()].sort((a, b) => a - b);

  // Approved-ports allowlist (PROTOCOL.md §9) — only enforced when the
  // agent list actually serves the manifest; otherwise the backend
  // validation errors surface on submit.
  const approvedPorts = agent.approved_manifest?.approved_ports;
  // Backend semantics: capture_all is accepted only when the manifest
  // sets allow_unfiltered_capture truthy (no manifest = unknown — the
  // attempt is allowed and the backend validation decides).
  const captureAllAllowed =
    agent.approved_manifest == null ||
    agent.approved_manifest.allow_unfiltered_capture === true;

  const toggleInterface = (name: string) => {
    if (selection.captureAll) return;
    onChange(
      selection.interfaces.includes(name)
        ? { ...selection, interfaces: selection.interfaces.filter((i) => i !== name) }
        : { ...selection, interfaces: [...selection.interfaces, name] },
    );
  };

  const togglePort = (port: number) => {
    if (selection.captureAll) return;
    onChange(
      selection.ports.includes(port)
        ? { ...selection, ports: selection.ports.filter((p) => p !== port) }
        : { ...selection, ports: [...selection.ports, port] },
    );
  };

  // Removal from the selected-chips summary — works even while
  // capture-everything is on (pruning ignored picks is safe cleanup).
  const removeInterface = (name: string) => {
    onChange({ ...selection, interfaces: selection.interfaces.filter((i) => i !== name) });
  };

  const removePort = (port: number) => {
    onChange({ ...selection, ports: selection.ports.filter((p) => p !== port) });
  };

  // Per-host clear-all (the analogue of TopologyFilters' per-section
  // trashcans): wipes interface and port picks in one click. captureAll is
  // intentionally left alone — it has its own toggle, and turning capture
  // off is a semantic decision, not a cleanup.
  const clearHostSelection = () => {
    onChange({ ...selection, interfaces: [], ports: [] });
  };

  const toggleCaptureAll = () => {
    // capture-everything = empty filter: the port/interface picks stop
    // applying (they stay in state but are disabled and ignored).
    onChange({ ...selection, captureAll: !selection.captureAll });
  };

  const usable = selection.captureAll || selection.ports.length > 0;

  // Anything picked for this host — drives the selected-chips row and the
  // clear-all trashcan (same conditional-visibility rule as TopologyFilters'
  // per-section trashcans: shown only when there is something to clear).
  const hasPicks = selection.interfaces.length > 0 || selection.ports.length > 0;

  return (
    <div className="bg-zinc-900 border border-zinc-800 rounded-lg p-4 space-y-3">
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <MonitorSmartphone className="h-5 w-5 text-blue-500 shrink-0" />
          <div className="min-w-0">
            <p className="text-sm font-medium text-zinc-200 truncate">
              {agent.display_hostname?.trim() || agent.cn}
            </p>
            <p className="text-xs text-zinc-500 truncate" title={agent.cn}>
              {agent.cn}
            </p>
          </div>
        </div>
        <AgentStatus status={agent.status} />
      </div>

      {/* Capture-everything toggle (= capture_all, empty filter) */}
      <label
        className={cn(
          "flex items-start gap-2 rounded-lg border p-2.5 cursor-pointer select-none transition-colors",
          selection.captureAll
            ? "border-blue-600/60 bg-blue-950/40"
            : "border-zinc-700/60 hover:border-zinc-600",
        )}
      >
        <input
          type="checkbox"
          checked={selection.captureAll}
          onChange={toggleCaptureAll}
          disabled={!captureAllAllowed}
          className="mt-0.5 w-3.5 h-3.5 accent-blue-600 cursor-pointer disabled:cursor-not-allowed"
        />
        <span className="min-w-0">
          <span className="block text-sm text-zinc-200">{t("captureAll")}</span>
          <span className="block text-[11px] text-zinc-500">
            {!captureAllAllowed ? t("captureAllNotAllowed") : t("captureAllHint")}
          </span>
        </span>
      </label>

      {/* Interfaces (disabled while capture-everything is on) */}
      <div className={cn("space-y-1.5", selection.captureAll && "opacity-40")}>
        <p className="text-[11px] font-medium uppercase tracking-wide text-zinc-500">
          {t("captureInterfacesTitle")}
        </p>
        {interfaces.length === 0 ? (
          <p className="text-xs text-zinc-600">{t("captureNoInterfaces")}</p>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {interfaces.map((iface) => {
              const selected = selection.interfaces.includes(iface.name);
              const ipLabel = iface.ips?.length ? iface.ips.join(", ") : undefined;
              return (
                <button
                  key={iface.name}
                  type="button"
                  onClick={() => toggleInterface(iface.name)}
                  disabled={selection.captureAll}
                  title={
                    ipLabel
                      ? `${iface.name} — ${ipLabel}${iface.mtu ? ` · MTU ${iface.mtu}` : ""}`
                      : iface.mtu
                        ? `${iface.name} · MTU ${iface.mtu}`
                        : iface.name
                  }
                  className={cn(
                    "px-2 py-1 rounded-md text-xs transition-colors disabled:cursor-not-allowed",
                    selected
                      ? "bg-blue-600 text-white"
                      : "bg-zinc-800 text-zinc-300 hover:bg-zinc-700",
                    iface.oper_state && iface.oper_state !== "up" && !selected && "opacity-60",
                  )}
                >
                  {iface.name}
                  {iface.oper_state && iface.oper_state !== "up" && (
                    <span className="ml-1 text-[10px] lowercase">({iface.oper_state})</span>
                  )}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Listening ports (disabled while capture-everything is on) */}
      <div className={cn("space-y-1.5", selection.captureAll && "opacity-40")}>
        <p className="text-[11px] font-medium uppercase tracking-wide text-zinc-500">
          {t("capturePortsTitle")}
        </p>
        {ports.length === 0 ? (
          <p className="text-xs text-zinc-600">{t("captureNoPorts")}</p>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {ports.map((port) => {
              const selected = selection.ports.includes(port);
              const approved = approvedPorts == null || approvedPorts.includes(port);
              const protos = [...portProtos.get(port) ?? []].join("+");
              return (
                <button
                  key={port}
                  type="button"
                  onClick={() => togglePort(port)}
                  disabled={selection.captureAll || !approved}
                  title={
                    approved
                      ? t("captureClickPort")
                      : t("capturePortNotApproved")
                  }
                  className={cn(
                    "px-2 py-1 rounded-md text-xs transition-colors",
                    selected
                      ? "bg-blue-600 text-white"
                      : approved
                        ? "bg-zinc-800 text-zinc-300 hover:bg-zinc-700"
                        : "bg-zinc-800/60 text-zinc-500 cursor-not-allowed",
                  )}
                >
                  {protos}/{port}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Selected-elements summary — the TopologyFilters interaction language:
          every pick gets its own chip with a trashcan removing that single
          element, and the heading carries one clear-all trashcan for the host,
          shown only when there is anything to clear.
          While capture-everything is on the picks are ignored — choice made:
          keep the row VISIBLE but dimmed (same opacity-40 rule as the two
          sections above) with an explicit hint, instead of hiding it. That
          mirrors how the click-target sections behave (dimmed, not removed)
          and keeps the underlying state discoverable; the remove buttons stay
          enabled because pruning ignored picks is safe cleanup. */}
      {hasPicks && (
        <div className={cn("space-y-1.5", selection.captureAll && "opacity-40")}>
          <div className="flex items-center gap-1.5">
            <p className="flex-1 text-[11px] font-medium uppercase tracking-wide text-zinc-500">
              {t("captureSelectionTitle")}
            </p>
            <button
              type="button"
              onClick={clearHostSelection}
              title={t("captureClearHostFilters")}
              aria-label={t("captureClearHostFilters")}
              className="text-zinc-600 hover:text-rose-400 transition-colors active:scale-90"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {selection.interfaces.map((name) => (
              <SelectedChip
                key={`iface:${name}`}
                label={name}
                onRemove={() => removeInterface(name)}
                removeLabel={t("captureRemoveElement").replace("{element}", name)}
              />
            ))}
            {selection.ports.map((port) => {
              // Same proto grouping label as the click-target chips.
              const protos = [...portProtos.get(port) ?? []].join("+");
              const label = `${protos}/${port}`;
              return (
                <SelectedChip
                  key={`port:${port}`}
                  label={label}
                  onRemove={() => removePort(port)}
                  removeLabel={t("captureRemoveElement").replace("{element}", label)}
                />
              );
            })}
          </div>
          {selection.captureAll && (
            <p className="text-[10px] text-zinc-600">{t("captureSelectionIgnoredHint")}</p>
          )}
        </div>
      )}

      {/* Per-host outcome summary */}
      <div
        className={cn(
          "flex items-center gap-1.5 text-[11px]",
          usable ? "text-zinc-500" : "text-amber-400",
        )}
      >
        <Cpu className="h-3 w-3 shrink-0" />
        <span>
          {selection.captureAll
            ? t("captureSummaryAll")
            : usable
              ? t("captureSummarySelected")
                  .replace("{ports}", String(selection.ports.length))
                  .replace("{ifaces}", String(selection.interfaces.length))
              : t("captureSummaryNothing")}
        </span>
      </div>
    </div>
  );
}
