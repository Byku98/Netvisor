/** One capture agent host: capability sheet + dropdown-based filter selection. */

import { useEffect, useRef, useState } from "react";
import type { CaptureAgentOut } from "@/types/capture.types";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import { Check, ChevronDown, Cpu, MonitorSmartphone, Trash2 } from "lucide-react";

/** Per-host filter selection state (all dropdown-driven — nothing typed). */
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

/** One option row of the multi-select dropdown. */
interface DropdownOption<T> {
  value: T;
  label: string;
  /** Disabled rows render dimmed and cannot be picked (allowlist / link state). */
  disabled?: boolean;
  /** Optional hover tooltip (interface details, not-approved reason). */
  title?: string;
}

interface MultiSelectDropdownProps<T> {
  /** Trigger label shown while nothing is picked. */
  placeholder: string;
  options: Array<DropdownOption<T>>;
  selected: T[];
  onToggle: (value: T) => void;
  /** Whole control off — capture-everything ignores both pickers. */
  disabled?: boolean;
}

/**
 * Multi-select dropdown with checkbox rows.
 *
 * Pattern note: the app's reference dropdowns — the former PacketFilterBar
 * protocol/port selects (deleted when the packet table landed), the mission
 * duration select on this very page and the AI model select — are all plain
 * native <select> elements styled with bg-zinc-800 / border-zinc-700 /
 * rounded-lg / focus:border-blue-500. There is no shared custom dropdown
 * component to reuse, and a native <select multiple> cannot deliver the
 * required UX (checkbox rows, per-option disabled "(not approved)" labels)
 * without ctrl-click clunkiness. So this local component re-creates the
 * native select's LOOK with the same token classes — the zinc scale remaps
 * under html.light in index.css, so the light theme follows automatically —
 * and adds checkbox rows for multi-pick.
 */
function MultiSelectDropdown<T extends string | number>({
  placeholder,
  options,
  selected,
  onToggle,
  disabled = false,
}: MultiSelectDropdownProps<T>) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  // Close on outside click / Escape; force-close when the control gets
  // disabled (capture-everything turned on while the panel was open).
  useEffect(() => {
    if (disabled) {
      setOpen(false);
      return;
    }
    if (!open) return;
    const onDocMouseDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDocMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open, disabled]);

  // Trigger label: placeholder while empty, otherwise the picked count.
  // Multi-select convention — individual labels live in the panel and in
  // the selected list below, and a count keeps the trigger stable against
  // long option labels (interface name + IPs).
  const triggerLabel =
    selected.length > 0
      ? t("captureDropdownCount").replace("{n}", String(selected.length))
      : placeholder;

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        className={cn(
          "flex w-full items-center justify-between gap-2 rounded-lg border border-zinc-700",
          "bg-zinc-800 px-3 py-2 text-sm text-zinc-200 outline-none focus:border-blue-500",
          "cursor-pointer disabled:cursor-not-allowed",
        )}
      >
        <span className={cn("min-w-0 truncate", selected.length === 0 && "text-zinc-500")}>
          {triggerLabel}
        </span>
        <ChevronDown
          className={cn(
            "h-4 w-4 shrink-0 text-zinc-500 transition-transform",
            open && "rotate-180",
          )}
        />
      </button>
      {open && (
        <div
          role="listbox"
          className="absolute z-20 mt-1 max-h-56 w-full overflow-y-auto rounded-lg border border-zinc-700 bg-zinc-800 shadow-xl"
        >
          {options.map((opt) => {
            const checked = selected.includes(opt.value);
            return (
              <button
                key={String(opt.value)}
                type="button"
                role="option"
                aria-selected={checked}
                disabled={opt.disabled}
                onClick={() => onToggle(opt.value)}
                className={cn(
                  "flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs text-zinc-200",
                  "transition-colors hover:bg-zinc-700/60",
                  "disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-transparent",
                )}
              >
                {/* Visual checkbox — a real <input> inside a <button> would
                    nest interactive elements; the row button IS the control. */}
                <span
                  className={cn(
                    "flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-sm border transition-colors",
                    checked ? "border-blue-600 bg-blue-600 text-white" : "border-zinc-600",
                  )}
                >
                  {checked && <Check className="h-2.5 w-2.5" />}
                </span>
                <span className="min-w-0 flex-1 truncate" title={opt.title ?? opt.label}>
                  {opt.label}
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

/**
 * One row of the selected list — label + its own trashcan removing exactly
 * that element. Same color language as the former chips (blue family =
 * selected in this card, rose on hover for the remove action), but as a
 * full-width row instead of an inline chip.
 */
function SelectedRow({
  label,
  onRemove,
  removeLabel,
}: {
  label: string;
  onRemove: () => void;
  removeLabel: string;
}) {
  return (
    <div className="flex items-center justify-between gap-2 rounded-md border border-blue-600/60 bg-blue-950/40 px-2 py-1">
      <span className="min-w-0 truncate text-xs text-blue-300" title={label}>
        {label}
      </span>
      <button
        type="button"
        onClick={onRemove}
        title={removeLabel}
        aria-label={removeLabel}
        className="shrink-0 text-blue-400/70 transition-colors hover:text-rose-400 active:scale-90"
      >
        <Trash2 className="h-3 w-3" />
      </button>
    </div>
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
  // Same policy for interfaces: a null/absent approved_interfaces list means
  // every reported interface is allowed; a present list gates the options.
  const approvedInterfaces = agent.approved_manifest?.approved_interfaces;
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

  // Removal from the selected list — works even while capture-everything is
  // on (pruning ignored picks is safe cleanup).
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

  // Anything picked for this host — drives the selected list and the
  // clear-all trashcan (same conditional-visibility rule as TopologyFilters'
  // per-section trashcans: shown only when there is something to clear).
  const hasPicks = selection.interfaces.length > 0 || selection.ports.length > 0;

  // Interface dropdown options. Decision (down interfaces): SHOWN but
  // disabled, not excluded — the capability sheet stays transparent (the
  // user sees every interface the host reported, with its state) and the
  // policy matches the not-approved ports below; a down link cannot carry
  // traffic, so it is not selectable. Option label format: "wlp1s0 (up) —
  // 192.168.1.125"; MTU details stay on the row tooltip.
  const interfaceOptions = interfaces.map((iface) => {
    const allowed = approvedInterfaces == null || approvedInterfaces.includes(iface.name);
    const linkUp = !iface.oper_state || iface.oper_state === "up";
    const ipLabel = iface.ips?.length ? iface.ips.join(", ") : undefined;
    return {
      value: iface.name,
      label:
        `${iface.name}${iface.oper_state ? ` (${iface.oper_state})` : ""}` +
        (ipLabel ? ` — ${ipLabel}` : "") +
        (allowed ? "" : ` ${t("captureNotApprovedSuffix")}`),
      disabled: !allowed || !linkUp,
      title: ipLabel
        ? `${iface.name} — ${ipLabel}${iface.mtu ? ` · MTU ${iface.mtu}` : ""}`
        : iface.mtu
          ? `${iface.name} · MTU ${iface.mtu}`
          : iface.name,
    };
  });

  // Port dropdown options — same "tcp/443" grouping label as before. Ports
  // outside the approved allowlist stay VISIBLE but disabled with an
  // explicit "(not approved)" suffix: the user sees the full listener list
  // and why a port cannot be picked.
  const portOptions = ports.map((port) => {
    const approved = approvedPorts == null || approvedPorts.includes(port);
    const protos = [...portProtos.get(port) ?? []].join("+");
    return {
      value: port,
      label: `${protos}/${port}${approved ? "" : ` ${t("captureNotApprovedSuffix")}`}`,
      disabled: !approved,
      title: approved ? undefined : t("capturePortNotApproved"),
    };
  });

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

      {/* Interfaces multi-select dropdown (disabled while capture-everything is on) */}
      <div className={cn("space-y-1.5", selection.captureAll && "opacity-40")}>
        <p className="text-[11px] font-medium uppercase tracking-wide text-zinc-500">
          {t("captureInterfacesTitle")}
        </p>
        {interfaces.length === 0 ? (
          <p className="text-xs text-zinc-600">{t("captureNoInterfaces")}</p>
        ) : (
          <MultiSelectDropdown
            placeholder={t("captureSelectInterfaces")}
            options={interfaceOptions}
            selected={selection.interfaces}
            onToggle={toggleInterface}
            disabled={selection.captureAll}
          />
        )}
      </div>

      {/* Listening ports multi-select dropdown (disabled while capture-everything is on) */}
      <div className={cn("space-y-1.5", selection.captureAll && "opacity-40")}>
        <p className="text-[11px] font-medium uppercase tracking-wide text-zinc-500">
          {t("capturePortsTitle")}
        </p>
        {ports.length === 0 ? (
          <p className="text-xs text-zinc-600">{t("captureNoPorts")}</p>
        ) : (
          <MultiSelectDropdown
            placeholder={t("captureSelectPorts")}
            options={portOptions}
            selected={selection.ports}
            onToggle={togglePort}
            disabled={selection.captureAll}
          />
        )}
      </div>

      {/* Selected-elements list — one removable row per pick (label + its
          own trashcan), plus the per-host clear-all trashcan in the heading,
          shown only when there is anything to clear.
          While capture-everything is on the picks are ignored — choice made:
          keep the list VISIBLE but dimmed (same opacity-40 rule as the two
          dropdown sections above) with an explicit hint, instead of hiding
          it. That mirrors how the dropdown sections behave (dimmed, not
          removed) and keeps the underlying state discoverable; the remove
          buttons stay enabled because pruning ignored picks is safe cleanup. */}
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
          <div className="space-y-1">
            {selection.interfaces.map((name) => (
              <SelectedRow
                key={`iface:${name}`}
                label={name}
                onRemove={() => removeInterface(name)}
                removeLabel={t("captureRemoveElement").replace("{element}", name)}
              />
            ))}
            {selection.ports.map((port) => {
              // Same proto grouping label as the dropdown options.
              const protos = [...portProtos.get(port) ?? []].join("+");
              const label = `${protos}/${port}`;
              return (
                <SelectedRow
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
