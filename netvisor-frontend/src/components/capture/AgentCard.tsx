/**
 * One capture agent host: a slim list row — include checkbox + identity,
 * the two filter dropdowns (always visible; disabled with a "select the
 * host first" placeholder until the host is included) and the connection
 * status at the far right. The expanded area below the row (selected
 * picks, hints, summary) belongs to included hosts only.
 */

import { useEffect, useRef, useState } from "react";
import type { CaptureAgentOut } from "@/types/capture.types";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import { relativeTimeParts } from "@/lib/format";
import { formatDateTime } from "@/components/capture/capture-status";
import { AgentManifestModal } from "@/components/capture/AgentManifestModal";
import {
  Check,
  ChevronDown,
  Cpu,
  FileCheck2,
  MonitorSmartphone,
  Trash2,
} from "lucide-react";

/**
 * Per-host filter selection state (all dropdown-driven — nothing typed).
 * SEMANTICS: empty arrays = capture everything. `interfaces: []` resolves
 * to all approved interfaces and `ports: []` to no port filter
 * (capture_all) — the backend derives capture_all from the empty port
 * list. (The row's include checkbox is mission membership, not a filter.)
 */
export interface HostSelection {
  interfaces: string[];
  ports: number[];
}

export const EMPTY_HOST_SELECTION: HostSelection = {
  interfaces: [],
  ports: [],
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
  /** Optional muted prefix in the trigger (section name) so inline
   *  triggers stay identifiable once a count replaces the placeholder. */
  leading?: string;
  /** Disabled trigger: visible but not openable (host not included in
   *  the mission yet). */
  disabled?: boolean;
  options: Array<DropdownOption<T>>;
  selected: T[];
  onToggle: (value: T) => void;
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
  leading,
  disabled,
  options,
  selected,
  onToggle,
}: MultiSelectDropdownProps<T>) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  // Close on outside click / Escape.
  useEffect(() => {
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
  }, [open]);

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
        aria-haspopup="listbox"
        aria-expanded={open}
        disabled={disabled}
        className={cn(
          "flex w-full items-center gap-2 rounded-lg border border-zinc-700",
          "bg-zinc-800 px-3 py-2 text-sm text-zinc-200 outline-none focus:border-blue-500",
          "cursor-pointer disabled:cursor-not-allowed disabled:opacity-60",
        )}
      >
        {leading && (
          <span className="shrink-0 text-[10px] font-medium uppercase tracking-wide text-zinc-500">
            {leading}
          </span>
        )}
        <span
          className={cn(
            "min-w-0 flex-1 truncate text-left",
            selected.length === 0 && "text-zinc-500",
          )}
        >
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
 * One element of the selected list — label + its own trashcan removing
 * exactly that element. Same color language as the former chips (blue
 * family = selected in this card, rose on hover for the remove action),
 * rendered as a compact removable pill (flex-wrap keeps long labels from
 * overflowing the row).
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
    <div className="flex max-w-full items-center justify-between gap-2 rounded-md border border-blue-600/60 bg-blue-950/40 px-2 py-1">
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
  /** Whether this host is included in the next mission (row checkbox). */
  included: boolean;
  /** Called with the next include state when the row checkbox toggles. */
  onIncludedChange: (included: boolean) => void;
  onChange: (next: HostSelection) => void;
}

/**
 * Status dot + localized label for the agent connection state. An offline
 * agent with a known last-seen timestamp shows an "idle — last seen" hint
 * instead of the flat "Offline" label (issue #40); the muted dot stays.
 */
function AgentStatus({
  status,
  lastSeenAt,
}: {
  status: string;
  lastSeenAt?: string | null;
}) {
  const { t } = useI18n();
  const online = status === "online";
  const offline = status === "offline";
  const relative = offline ? relativeTimeParts(lastSeenAt) : null;
  let lastSeenLabel: string | null = null;
  if (relative) {
    switch (relative.unit) {
      case "just_now":
        lastSeenLabel = t("agentStatusLastSeenJustNow");
        break;
      case "minutes":
        lastSeenLabel = t("agentStatusLastSeenMinutes").replace(
          "{n}",
          String(relative.count),
        );
        break;
      case "hours":
        lastSeenLabel = t("agentStatusLastSeenHours").replace(
          "{n}",
          String(relative.count),
        );
        break;
      case "days":
        lastSeenLabel =
          relative.count === 1
            ? t("agentStatusLastSeenDay")
            : t("agentStatusLastSeenDays").replace("{n}", String(relative.count));
        break;
    }
  }
  const label = online
    ? t("agentStatusOnline")
    : offline
      ? (lastSeenLabel ?? t("agentStatusOffline"))
      : t("agentStatusUnknown");
  return (
    <span
      className="flex items-center gap-1.5 text-xs"
      title={lastSeenLabel ? formatDateTime(lastSeenAt) : undefined}
    >
      <span
        className={cn(
          "h-2 w-2 rounded-full",
          online && "bg-emerald-400 animate-pulse",
          offline && "bg-zinc-500",
          !online && !offline && "border border-zinc-500",
        )}
      />
      <span className={cn("whitespace-nowrap", online ? "text-emerald-300" : "text-zinc-400")}>
        {label}
      </span>
    </span>
  );
}

export function AgentCard({
  agent,
  selection,
  included,
  onIncludedChange,
  onChange,
}: AgentCardProps) {
  const { t } = useI18n();
  const [manifestOpen, setManifestOpen] = useState(false);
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
  // validation errors surface on submit. Manifest presence itself is the
  // whole approval state (no status field, no revoke — approval = replace).
  const hasManifest = agent.approved_manifest != null;
  const approvedPorts = agent.approved_manifest?.approved_ports;
  // Same policy for interfaces: a null/absent approved_interfaces list means
  // every reported interface is allowed; a present list gates the options.
  const approvedInterfaces = agent.approved_manifest?.approved_interfaces;
  // Whether the agent permits unfiltered capture (empty port list =
  // capture_all, derived by the backend). A manifest that does not set
  // allow_unfiltered_capture truthy means the attempt will be refused —
  // surface an inline hint when the user leaves ports empty (no manifest =
  // unknown — the attempt is allowed and the backend validation decides).
  const unfilteredAllowed =
    agent.approved_manifest == null ||
    agent.approved_manifest.allow_unfiltered_capture === true;

  const toggleInterface = (name: string) => {
    onChange(
      selection.interfaces.includes(name)
        ? { ...selection, interfaces: selection.interfaces.filter((i) => i !== name) }
        : { ...selection, interfaces: [...selection.interfaces, name] },
    );
  };

  const togglePort = (port: number) => {
    onChange(
      selection.ports.includes(port)
        ? { ...selection, ports: selection.ports.filter((p) => p !== port) }
        : { ...selection, ports: [...selection.ports, port] },
    );
  };

  // Removal from the selected list.
  const removeInterface = (name: string) => {
    onChange({ ...selection, interfaces: selection.interfaces.filter((i) => i !== name) });
  };

  const removePort = (port: number) => {
    onChange({ ...selection, ports: selection.ports.filter((p) => p !== port) });
  };

  // Per-host clear-all (the analogue of TopologyFilters' per-section
  // trashcans): wipes interface and port picks in one click. An empty
  // selection is a valid state (= capture everything), so clearing is
  // always safe.
  const clearHostSelection = () => {
    onChange({ ...selection, interfaces: [], ports: [] });
  };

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

  const online = agent.status === "online";
  /**
   * Checkbox lock rule: an online host toggles freely; a host that is
   * offline / never-connected can only be UNchecked (a selection made
   * while it was online must survive a liveness flip — see CapturePage),
   * so the checkbox only locks while there is nothing to unlock.
   */
  const canToggle = online || included;

  return (
    <div className="bg-zinc-900 border border-zinc-800 rounded-lg">
      {/* Main row — include checkbox, identity, the two filter dropdowns
          (always visible; disabled with a "select the host first"
          placeholder while the host is not included) and the connection
          status at the far right. flex-wrap drops the dropdowns/status
          onto their own line when the row gets too narrow. */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-3 py-2">
        <span
          className="flex shrink-0"
          title={canToggle ? t("captureIncludeHost") : t("captureAgentOfflineHint")}
        >
          <input
            type="checkbox"
            className={cn(
              "h-3.5 w-3.5 accent-blue-600",
              canToggle ? "cursor-pointer" : "cursor-not-allowed",
            )}
            checked={included}
            disabled={!canToggle}
            onChange={(e) => onIncludedChange(e.target.checked)}
            aria-label={t("captureIncludeHost")}
          />
        </span>
        <MonitorSmartphone className="h-4 w-4 shrink-0 text-blue-500" />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium text-zinc-200">
            {agent.display_hostname?.trim() || agent.cn}
          </p>
          <p className="truncate text-[11px] text-zinc-500" title={agent.cn}>
            {agent.cn}
          </p>
        </div>
        {/* Manifest affordance (issue #52): opens the READ-ONLY manifest
            view for this host. SECURITY: manifests are deliberately not
            editable from the UI — approval/updates happen manually on the
            server via the API, never in the browser. Hosts without a
            manifest open the same modal, which shows a "no manifest
            approved yet" empty state. */}
        <button
          type="button"
          onClick={() => setManifestOpen(true)}
          title={t("captureManifestViewTitle")}
          className={cn(
            "flex shrink-0 items-center gap-1.5 rounded-lg border px-2 py-1 text-[11px] transition-colors",
            hasManifest
              ? "border-blue-600/40 bg-blue-950/40 text-blue-300 hover:bg-blue-900/40"
              : "border-zinc-700 bg-zinc-800 text-zinc-400 hover:bg-zinc-700 hover:text-zinc-200",
          )}
        >
          <FileCheck2 className="h-3.5 w-3.5 shrink-0" />
          {t("captureManifestView")}
        </button>
        <div className="flex shrink-0 items-center gap-2">
          {/* Interfaces dropdown — disabled until the host is included;
              hosts with no reported interfaces keep the muted note. */}
          {interfaces.length === 0 ? (
            <p
              className="w-52 truncate text-xs text-zinc-600"
              title={t("captureNoInterfaces")}
            >
              {t("captureNoInterfaces")}
            </p>
          ) : (
            <div className="w-52">
              <MultiSelectDropdown
                leading={t("captureInterfacesTitle")}
                placeholder={
                  included ? t("captureSelectInterfaces") : t("captureSelectHostFirst")
                }
                disabled={!included}
                options={interfaceOptions}
                selected={selection.interfaces}
                onToggle={toggleInterface}
              />
            </div>
          )}
          {/* Listening ports dropdown — same include gating. */}
          {ports.length === 0 ? (
            <p
              className="w-56 truncate text-xs text-zinc-600"
              title={t("captureNoPorts")}
            >
              {t("captureNoPorts")}
            </p>
          ) : (
            <div className="w-56">
              <MultiSelectDropdown
                leading={t("capturePortsTitle")}
                placeholder={
                  included ? t("captureSelectPorts") : t("captureSelectHostFirst")
                }
                disabled={!included}
                options={portOptions}
                selected={selection.ports}
                onToggle={togglePort}
              />
            </div>
          )}
        </div>
        <span className="shrink-0">
          <AgentStatus status={agent.status} lastSeenAt={agent.last_seen_at} />
        </span>
      </div>

      {/* Expanded area — only for included hosts: per-host skip note,
          selected elements, hints and the outcome summary. Not-included
          hosts stay a single slim row. */}
      {included && (
        <div className="space-y-2 border-t border-zinc-800 px-3 py-2">
          {/* An included host whose liveness flipped offline stays checked
              but is skipped until it reports online again. */}
          {!online && (
            <p className="text-[11px] text-amber-400">
              {t("captureIncludedOfflineHint")}
            </p>
          )}

          {/* Selected-elements list — one removable pill per pick (label +
              its own trashcan), plus the per-host clear-all trashcan in
              the heading, shown only when there is anything to clear. */}
          {hasPicks && (
            <div className="space-y-1.5">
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
            </div>
          )}

          {/* Inline hints. Empty selection = capture everything. A
              manifest without allow_unfiltered_capture refuses empty port
              lists, so leaving the ports dropdown empty on such a host
              gets a heads-up. */}
          {selection.interfaces.length === 0 && selection.ports.length === 0 && (
            <p className="text-[11px] text-zinc-500">{t("captureEmptySelectionHint")}</p>
          )}
          {!unfilteredAllowed && selection.ports.length === 0 && (
            <p className="text-[11px] text-amber-400">
              {t("captureUnfilteredNotAllowedHint")}
            </p>
          )}

          {/* Per-host outcome summary */}
          <div className="flex items-center gap-1.5 text-[11px] text-zinc-500">
            <Cpu className="h-3 w-3 shrink-0" />
            <span>
              {selection.interfaces.length === 0 && selection.ports.length === 0
                ? t("captureSummaryAll")
                : selection.interfaces.length === 0
                  ? t("captureSummaryPortsOnly")
                  : selection.ports.length === 0
                    ? t("captureSummaryInterfacesOnly")
                    : t("captureSummarySelected")
                        .replace("{ports}", String(selection.ports.length))
                        .replace("{ifaces}", String(selection.interfaces.length))}
            </span>
          </div>
        </div>
      )}

      {/* Manifest view modal (mounted only while open). */}
      {manifestOpen && (
        <AgentManifestModal
          agent={agent}
          onClose={() => setManifestOpen(false)}
        />
      )}
    </div>
  );
}
