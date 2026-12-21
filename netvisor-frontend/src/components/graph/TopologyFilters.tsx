import { useEffect, useState } from "react";
import {
  Filter,
  RotateCcw,
  Trash2,
  Crosshair,
  Check,
  Search,
  X,
  Globe,
  Home,
  ShieldAlert,
  MailOpen,
  Waypoints,
  Ban,
  AppWindow,
  Sparkles,
  Clock,
  Flag,
  RefreshCw,
  UserPlus,
} from "lucide-react";
import { useUiStore } from "@/stores/ui.store";
import { useConfigStore } from "@/stores/config.store";
import { useAiAnalysisStore } from "@/stores/aiAnalysis.store";
import { useAiStore, selectAiReady } from "@/stores/ai.store";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";
import { formatClock, parseClockText, resolveAnchorEpoch } from "@/lib/time-filter";

/** Color mapping for known protocols. */
const PROTOCOL_COLORS: Record<string, { bg: string; active: string; text: string }> = {
  TCP:   { bg: "bg-blue-900/40",   active: "bg-blue-600",   text: "text-blue-300"   },
  UDP:   { bg: "bg-purple-900/40", active: "bg-purple-600", text: "text-purple-300" },
  HTTP:  { bg: "bg-green-900/40",  active: "bg-green-600",  text: "text-green-300"  },
  HTTPS: { bg: "bg-emerald-900/40", active: "bg-emerald-600", text: "text-emerald-300" },
  TLS:   { bg: "bg-emerald-900/40", active: "bg-emerald-600", text: "text-emerald-300" },
  DNS:   { bg: "bg-yellow-900/40", active: "bg-yellow-600", text: "text-yellow-300" },
  ICMP:  { bg: "bg-orange-900/40", active: "bg-orange-600", text: "text-orange-300" },
  ARP:   { bg: "bg-pink-900/40",   active: "bg-pink-600",   text: "text-pink-300"   },
  SSH:   { bg: "bg-cyan-900/40",   active: "bg-cyan-600",   text: "text-cyan-300"   },
  FTP:   { bg: "bg-rose-900/40",   active: "bg-rose-600",   text: "text-rose-300"   },
  SMTP:  { bg: "bg-indigo-900/40", active: "bg-indigo-600", text: "text-indigo-300" },
  DHCP:  { bg: "bg-teal-900/40",   active: "bg-teal-600",   text: "text-teal-300"   },
  OTHER: { bg: "bg-zinc-800",      active: "bg-zinc-600",   text: "text-zinc-300"   },
};

function getProtocolStyle(proto: string) {
  return PROTOCOL_COLORS[proto.toUpperCase()] ?? PROTOCOL_COLORS.OTHER;
}

/** TCP flag chips (include-only toggles) — lowercase values match the API. */
const TCP_FLAGS = ["ack", "psh", "rst", "fin", "syn"] as const;

/** Default new-hosts quick-filter window in seconds (issue #91). */
const NEW_HOSTS_WINDOW_S = 30;

/** Section heading. */
function SectionHeading({
  icon: Icon,
  children,
  onClear,
  showClear = false,
  clearTitle = "Clear this section",
  action,
}: {
  icon: typeof Filter;
  children: React.ReactNode;
  /** Clear this section back to defaults — shown only when the section has an applied filter. */
  onClear?: () => void;
  showClear?: boolean;
  /** Trashcan hover hint (i18n-able; sections without one keep the default). */
  clearTitle?: string;
  /** Small icon action rendered before the clear button (e.g. one-click analyze). */
  action?: React.ReactNode;
}) {
  return (
    <p className="text-[11px] text-zinc-500 uppercase tracking-wider flex items-center gap-1.5">
      <Icon className="h-3 w-3" />
      <span className="flex-1">{children}</span>
      {action}
      {showClear && onClear && (
        <button
          onClick={onClear}
          title={clearTitle}
          className="text-zinc-600 hover:text-rose-400 transition-colors active:scale-90"
        >
          <Trash2 className="h-3.5 w-3.5" />
        </button>
      )}
    </p>
  );
}

/** Segmented control (small 2-3 option switch). */
function Segmented<T extends string>({
  value,
  options,
  onChange,
}: {
  value: T;
  options: Array<{ value: T; label: string }>;
  onChange: (v: T) => void;
}) {
  return (
    <div className="flex rounded-lg bg-zinc-800 p-0.5">
      {options.map((opt) => (
        <button
          key={opt.value}
          onClick={() => onChange(opt.value)}
          className={cn(
            "flex-1 px-2 py-1 rounded-md text-[11px] font-medium transition-all active:scale-[0.97]",
            value === opt.value
              ? "bg-blue-600 text-white"
              : "text-zinc-400 hover:text-zinc-200",
          )}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
}

interface TopologyFiltersProps {
  /** Current session id — enables the one-click analysis affordance on the stream-focus row. */
  sessionId: string;
  /** All unique protocols found in the current topology. */
  availableProtocols: string[];
  /** Dominant local subnet in CIDR (computed from topology), e.g. "192.168.1.0/24". */
  localSubnet: string | null;
  /** Capture time range from the session stats (ISO strings) — anchors the clock inputs; null when unknown. */
  captureTimeRange?: { start: string; end: string } | null;
}

/**
 * Global filter panel — applies to the packet table and (partially) the graph.
 * Wireshark-grade filters, newbie-friendly UI: no expressions, just toggles.
 */
export function TopologyFilters({
  sessionId,
  availableProtocols,
  localSubnet,
  captureTimeRange,
}: TopologyFiltersProps) {
  const filters = useUiStore((s) => s.filters);
  const { t } = useI18n();
  const toggleProtocol = useUiStore((s) => s.toggleProtocol);
  const protoMode = useUiStore((s) => s.protoMode);
  const setProtoMode = useUiStore((s) => s.setProtoMode);
  const setFilters = useUiStore((s) => s.setFilters);
  const setFollowedStream = useUiStore((s) => s.setFollowedStream);
  // One-click analysis of the followed stream (issue #45).
  const analyzeStream = useAiAnalysisStore((s) => s.analyzeStream);
  const analysisLoading = useAiAnalysisStore((s) => s.loading);
  const aiReady = useAiStore(selectAiReady);
  // Active AI Graph Highlight — its clearance lives in the bottom clearance cluster.
  const aiHighlight = useUiStore((s) => s.aiHighlight);
  const clearAiHighlight = useUiStore((s) => s.clearAiHighlight);
  // Active stream focus — same clearance cluster, amber dot ties the row to
  // the yellow graph marker. The row also hosts the one-click stream
  // analysis (analyzeStream needs the followed stream NUMBER).
  const streamFocus = useUiStore((s) => s.streamFocus);
  const setStreamFocus = useUiStore((s) => s.setStreamFocus);
  const followedStream = useUiStore((s) => s.followedStream);
  // Fields covered by the packet search — served by GET /api/config at boot
  // (single source of truth; empty on older backends → no hint rendered).
  const searchFields = useConfigStore((s) => s.searchFields);

  // Friendly localized labels for the searched fields. srcIp/dstIp collapse
  // to one "IPs" label, srcPort/dstPort to "ports"; unknown future keys fall
  // back to their raw name. The field list itself is never hardcoded here —
  // it always comes from the backend config.
  const searchFieldLabel = (field: string): string => {
    switch (field) {
      case "info":
        return t("searchFieldInfo");
      case "srcIp":
      case "dstIp":
        return t("searchFieldIps");
      case "srcPort":
      case "dstPort":
        return t("searchFieldPorts");
      case "protocol":
        return t("searchFieldProtocol");
      case "payloadText":
        return t("searchFieldPayloadText");
      case "hexBytes":
        return t("searchFieldHexBytes");
      default:
        return field;
    }
  };
  const searchFieldsSummary = (() => {
    if (searchFields.length === 0) return null;
    const labels: string[] = [];
    for (const field of searchFields) {
      const label = searchFieldLabel(field);
      if (!labels.includes(label)) labels.push(label);
    }
    return labels.length > 0 ? labels.join(", ") : null;
  })();

  const hasActiveFilters =
    filters.protocols.length > 0 ||
    filters.excludedProtocols.length > 0 ||
    filters.ip !== "" ||
    filters.srcIp !== "" ||
    filters.dstIp !== "" ||
    filters.subnetScope !== "all" ||
    filters.port !== "" ||
    filters.srcPort !== "" ||
    filters.dstPort !== "" ||
    filters.search !== "" ||
    filters.synOnly ||
    filters.rstOnly ||
    filters.flags.length > 0 ||
    filters.analysis.length > 0 ||
    filters.newHostsWindowS != null ||
    filters.timeFrom != null ||
    filters.timeTo != null;

  // ── Any / Specify modes (UI-only concept; store stays value-driven) ──
  const [ipMode, setIpMode] = useState<"any" | "custom">(
    filters.srcIp || filters.dstIp ? "custom" : "any",
  );
  const [portMode, setPortMode] = useState<"any" | "custom">(
    filters.srcPort || filters.dstPort ? "custom" : "any",
  );


  // ── Local input state (drafts — applied on Apply / Enter, NOT live) ──
  const [searchText, setSearchText] = useState(filters.search);
  const [ipText, setIpText] = useState(filters.ip);
  const [srcIpText, setSrcIpText] = useState(filters.srcIp);
  const [dstIpText, setDstIpText] = useState(filters.dstIp);
  const [portText, setPortText] = useState(filters.port);
  const [srcPortText, setSrcPortText] = useState(filters.srcPort);
  const [dstPortText, setDstPortText] = useState(filters.dstPort);

  // ── Time section drafts (mode is UI sugar over timeFrom/timeTo) ──
  const [timeMode, setTimeMode] = useState<"from" | "to" | "around">("from");
  // Anchor: clock input text + its resolved epoch. The epoch is kept exact
  // when set programmatically (details popover, external applies) so the
  // clock-text round-trip never loses sub-second precision.
  const [timeAnchor, setTimeAnchor] = useState<{ text: string; epoch: number | null }>({
    text: "",
    epoch: null,
  });
  const [timeWindowText, setTimeWindowText] = useState("5");

  /** Clock input edit — re-resolve the epoch against the capture's start date. */
  const handleTimeAnchorChange = (text: string) => {
    const clock = parseClockText(text);
    setTimeAnchor({
      text,
      epoch: clock != null ? resolveAnchorEpoch(clock, captureTimeRange?.start ?? null) : null,
    });
  };

  // The filter values that WOULD be applied right now, given the current
  // drafts + mode. "Any" mode feeds the either-side ip/port fields,
  // "Specify" the src/dst pairs — the inactive set is always cleared.
  const draftValues = {
    search: searchText.trim(),
    ip: ipMode === "any" ? ipText.trim() : "",
    srcIp: ipMode === "custom" ? srcIpText.trim() : "",
    dstIp: ipMode === "custom" ? dstIpText.trim() : "",
    port: portMode === "any" ? portText.trim() : "",
    srcPort: portMode === "custom" ? srcPortText.trim() : "",
    dstPort: portMode === "custom" ? dstPortText.trim() : "",
  };

  // The time filter the drafts WOULD apply (epoch pair; null/null = off).
  // From → one bound, To → the other, Around → symmetric ±N around the anchor.
  let draftTimeFrom: number | null = null;
  let draftTimeTo: number | null = null;
  if (timeAnchor.epoch != null) {
    if (timeMode === "from") {
      draftTimeFrom = timeAnchor.epoch;
    } else if (timeMode === "to") {
      draftTimeTo = timeAnchor.epoch;
    } else {
      const n = Number(timeWindowText);
      if (Number.isFinite(n) && n > 0) {
        draftTimeFrom = timeAnchor.epoch - n;
        draftTimeTo = timeAnchor.epoch + n;
      }
    }
    // Midnight rollover: a capture running past midnight can express
    // to < from as clocks — shift `to` into the next day.
    if (draftTimeFrom != null && draftTimeTo != null && draftTimeTo < draftTimeFrom) {
      draftTimeTo += 86400;
    }
  }

  // Commit the drafts — the ONLY path from typing to the graph/packets
  const applyFilters = () => setFilters({ ...draftValues, timeFrom: draftTimeFrom, timeTo: draftTimeTo });

  /** Time values equal within a microsecond (FP noise from ±window arithmetic). */
  const sameTime = (a: number | null, b: number | null) =>
    a != null && b != null ? Math.abs(a - b) < 1e-6 : a === b;

  // Dirty = drafts differ from the applied store values (drives the Apply button)
  const isDirty =
    draftValues.search !== filters.search ||
    draftValues.ip !== filters.ip ||
    draftValues.srcIp !== filters.srcIp ||
    draftValues.dstIp !== filters.dstIp ||
    draftValues.port !== filters.port ||
    draftValues.srcPort !== filters.srcPort ||
    draftValues.dstPort !== filters.dstPort ||
    !sameTime(draftTimeFrom, filters.timeFrom) ||
    !sameTime(draftTimeTo, filters.timeTo);

  /** Enter key in any text input applies the filters. */
  const handleInputKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") applyFilters();
  };

  /** Switch IP mode; clears the deactivated side's drafts (applied on Apply). */
  const handleIpMode = (mode: "any" | "custom") => {
    setIpMode(mode);
    if (mode === "any") {
      setSrcIpText("");
      setDstIpText("");
    } else {
      setIpText("");
    }
  };

  // Mirror applied filter values into the text drafts — keeps the panel
  // in sync when a filter is applied externally (e.g. clicking a node's IP
  // in the details panel). Typing never triggers this: drafts don't touch
  // the applied values until Apply.
  useEffect(() => { setIpText(filters.ip); }, [filters.ip]);
  useEffect(() => { setSrcIpText(filters.srcIp); }, [filters.srcIp]);
  useEffect(() => { setDstIpText(filters.dstIp); }, [filters.dstIp]);
  useEffect(() => { setPortText(filters.port); }, [filters.port]);
  useEffect(() => { setSrcPortText(filters.srcPort); }, [filters.srcPort]);
  useEffect(() => { setDstPortText(filters.dstPort); }, [filters.dstPort]);
  useEffect(() => { setSearchText(filters.search); }, [filters.search]);
  // Live-apply search: it's a lookup, not a graph-reshaping filter, so it
  // commits on its own ~400ms after typing stops — every other filter keeps
  // the draft/Apply convention. Only applied values (filters.search) ever
  // drive the packet table / graph pruning; the draft alone never does.
  useEffect(() => {
    if (searchText.trim() === filters.search) return;
    const id = setTimeout(() => setFilters({ search: searchText.trim() }), 400);
    return () => clearTimeout(id);
  }, [searchText, filters.search, setFilters]);
  // External IP applies also select the matching mode
  useEffect(() => { if (filters.ip) setIpMode("any"); }, [filters.ip]);
  useEffect(() => { if (filters.srcIp || filters.dstIp) setIpMode("custom"); }, [filters.srcIp, filters.dstIp]);
  useEffect(() => { if (filters.srcPort || filters.dstPort) setPortMode("custom"); }, [filters.srcPort, filters.dstPort]);
  // External time applies (AI intents, clear-all) mirror into the drafts:
  // reconstruct mode/anchor/window from the applied epoch pair.
  useEffect(() => {
    const { timeFrom, timeTo } = filters;
    if (timeFrom == null && timeTo == null) {
      setTimeAnchor({ text: "", epoch: null });
    } else if (timeFrom != null && timeTo == null) {
      setTimeMode("from");
      setTimeAnchor({ text: formatClock(timeFrom), epoch: timeFrom });
    } else if (timeTo != null && timeFrom == null) {
      setTimeMode("to");
      setTimeAnchor({ text: formatClock(timeTo), epoch: timeTo });
    } else if (timeFrom != null && timeTo != null) {
      // Around is symmetric by construction — recover anchor + window.
      const mid = (timeFrom + timeTo) / 2;
      setTimeMode("around");
      setTimeAnchor({ text: formatClock(mid), epoch: mid });
      setTimeWindowText(String((timeTo - timeFrom) / 2));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters.timeFrom, filters.timeTo]);

  // Consume a time-draft proposal from the details popover (if any) — fills
  // the drafts only; Apply commits, like every other section.
  const timeDraftProposal = useUiStore((s) => s.timeDraftProposal);
  const setTimeDraftProposal = useUiStore((s) => s.setTimeDraftProposal);
  useEffect(() => {
    if (!timeDraftProposal) return;
    setTimeMode(timeDraftProposal.mode);
    setTimeAnchor({
      text: formatClock(timeDraftProposal.anchor),
      epoch: timeDraftProposal.anchor,
    });
    if (timeDraftProposal.mode === "around") {
      setTimeWindowText(String(timeDraftProposal.windowS));
    }
    setTimeDraftProposal(null);
  }, [timeDraftProposal, setTimeDraftProposal]);

  /** Switch protocol mode; clears the list the mode deactivates. */
  const handleProtoMode = (mode: "all" | "include" | "exclude") => {
    setProtoMode(mode);
    if (mode === "all") {
      setFilters({ protocols: [], excludedProtocols: [] });
    } else if (mode === "include") {
      setFilters({ excludedProtocols: [] });
    } else {
      setFilters({ protocols: [] });
    }
  };

  /** Chip click in the current protocol mode — one click, one meaning. */
  const handleProtoChip = (proto: string) => {
    if (protoMode === "include") {
      toggleProtocol(proto); // toggles on AND off
    } else if (protoMode === "exclude") {
      const cur = filters.excludedProtocols;
      setFilters({
        excludedProtocols: cur.includes(proto)
          ? cur.filter((x) => x !== proto)
          : [...cur, proto],
      });
    }
  };

  // ── Per-section clears (X buttons) ───────────────────────────
  const clearScope = () => setFilters({ subnetScope: "all" });
  const clearIp = () => {
    setFilters({ ip: "", srcIp: "", dstIp: "" });
    setIpMode("any");
    setIpText("");
    setSrcIpText("");
    setDstIpText("");
  };
  const clearPort = () => {
    setFilters({ port: "", srcPort: "", dstPort: "" });
    setPortMode("any");
    setPortText("");
    setSrcPortText("");
    setDstPortText("");
  };
  const clearFlags = () => setFilters({ flags: [] });
  const clearProtocols = () => {
    setFilters({ protocols: [], excludedProtocols: [] });
    setProtoMode("all");
  };
  const clearTime = () => {
    setFilters({ timeFrom: null, timeTo: null });
    setTimeAnchor({ text: "", epoch: null });
  };

  // Section "modified from default" = an APPLIED filter exists in that section
  const scopeActive = filters.subnetScope !== "all";
  const ipActive = !!(filters.ip || filters.srcIp || filters.dstIp);
  const portActive = !!(filters.port || filters.srcPort || filters.dstPort);
  const flagsActive = filters.flags.length > 0;
  const protocolsActive = filters.protocols.length > 0 || filters.excludedProtocols.length > 0;
  const timeActive = filters.timeFrom != null || filters.timeTo != null;

  // Capture's clock range (UTC) — the reference frame for the clock inputs.
  const captureRangeHint = (() => {
    if (!captureTimeRange) return null;
    const start = new Date(captureTimeRange.start).getTime();
    const end = new Date(captureTimeRange.end).getTime();
    if (!Number.isFinite(start) || !Number.isFinite(end)) return null;
    return `${formatClock(start / 1000)} – ${formatClock(end / 1000)}`;
  })();

  // Concrete expression of the applied time filter, in capture clock.
  const timeExpression =
    filters.timeFrom != null && filters.timeTo != null
      ? `time >= ${formatClock(filters.timeFrom)} && time <= ${formatClock(filters.timeTo)}`
      : filters.timeFrom != null
        ? `time >= ${formatClock(filters.timeFrom)}`
        : filters.timeTo != null
          ? `time <= ${formatClock(filters.timeTo)}`
          : null;

  // Quick-filters section: active when any preset-applied filter kind is set.
  // Its trashcan clears exactly what the presets can apply (not IP/port/search).
  const analysisActive = filters.analysis.length > 0;
  const newHostsActive = filters.newHostsWindowS != null;
  const qfActive =
    protocolsActive || filters.synOnly || filters.rstOnly || flagsActive || analysisActive || newHostsActive;
  const clearQuickFilters = () => {
    setFilters({
      protocols: [],
      excludedProtocols: [],
      synOnly: false,
      rstOnly: false,
      flags: [],
      analysis: [],
      newHostsWindowS: null,
    });
    setProtoMode("all");
  };

  /** Switch port mode; clears whichever side is being deactivated. */
  const handlePortMode = (mode: "any" | "custom") => {
    setPortMode(mode);
    if (mode === "any") {
      setSrcPortText("");
      setDstPortText("");
    } else {
      setPortText("");
    }
  };

  // ── Quick recipes ─────────────────────────────────────────────
  // Only presets that combine DIFFERENT filter kinds earn a button here —
  // anything reachable with one control (scope, single protocol chip) stays out.
  const _NOISE_PROTOCOLS = ["ARP", "DHCP", "MDNS", "SSDP"];
  const _PLAINTEXT_PROTOCOLS = ["HTTP", "FTP", "SMTP", "TELNET"];
  // TLS label differs by packet engine: tshark reports "TLS" (Wireshark
  // Protocol column), scapy reports "HTTPS" (port 443). Use whichever the
  // loaded capture actually contains so the preset matches real data.
  const tlsLabel = availableProtocols.some((p) => p.toUpperCase() === "TLS")
    ? "TLS"
    : "HTTPS";
  /** True when at least one of `wanted` exists in the loaded capture. */
  const hasAnyProto = (...wanted: string[]) =>
    availableProtocols.some((p) => wanted.includes(p.toUpperCase()));

  const recipes: Array<{
    label: string;
    description: string;
    /** Concrete filter expression this preset applies — shown when active. */
    expression: string;
    icon: typeof Filter;
    /** Required protocols absent from this capture — button greyed out. */
    disabled: boolean;
    apply: () => void;
    active: boolean;
  }> = [
    {
      label: t("presetPlaintext"),
      description: t("presetPlaintextDesc"),
      expression: `include: ${_PLAINTEXT_PROTOCOLS.join(", ")}`,
      icon: MailOpen,
      disabled: !hasAnyProto(..._PLAINTEXT_PROTOCOLS),
      active:
        filters.protocols.length === 4 &&
        ["http", "ftp", "smtp", "telnet"].every((p) =>
          filters.protocols.some((x) => x.toLowerCase() === p),
        ),
      apply: () => {
        const isOn =
          filters.protocols.length === 4 &&
          ["http", "ftp", "smtp", "telnet"].every((p) =>
            filters.protocols.some((x) => x.toLowerCase() === p),
          );
        setFilters({
          protocols: isOn ? [] : [..._PLAINTEXT_PROTOCOLS],
          excludedProtocols: [],
        });
        setProtoMode("include");
      },
    },
    {
      label: t("presetHideNoise"),
      description: t("presetHideNoiseDesc"),
      expression: `exclude: ${_NOISE_PROTOCOLS.join(", ")}`,
      icon: ShieldAlert,
      disabled: !hasAnyProto(..._NOISE_PROTOCOLS),
      active:
        _NOISE_PROTOCOLS.every((p) => filters.excludedProtocols.includes(p)) &&
        filters.protocols.length === 0,
      apply: () => {
        const isOn =
          _NOISE_PROTOCOLS.every((p) => filters.excludedProtocols.includes(p)) &&
          filters.protocols.length === 0;
        setFilters({
          protocols: [],
          excludedProtocols: isOn ? [] : [..._NOISE_PROTOCOLS],
        });
        setProtoMode("exclude");
      },
    },
    {
      label: t("presetWebBrowsing"),
      description: t("presetWebBrowsingDesc"),
      expression: `include: DNS, HTTP, ${tlsLabel}`,
      icon: AppWindow,
      disabled: !hasAnyProto("DNS", "HTTP", "TLS", "HTTPS"),
      active:
        filters.protocols.length === 3 &&
        ["dns", "http"].every((p) =>
          filters.protocols.some((x) => x.toLowerCase() === p),
        ) &&
        filters.protocols.some(
          (x) => x.toLowerCase() === "tls" || x.toLowerCase() === "https",
        ),
      apply: () => {
        const isOn =
          filters.protocols.length === 3 &&
          ["dns", "http"].every((p) =>
            filters.protocols.some((x) => x.toLowerCase() === p),
          ) &&
          filters.protocols.some(
            (x) => x.toLowerCase() === "tls" || x.toLowerCase() === "https",
          );
        setFilters({
          protocols: isOn ? [] : ["DNS", "HTTP", tlsLabel],
          excludedProtocols: [],
        });
        setProtoMode("include");
      },
    },
    {
      label: t("presetPortScans"),
      description: t("presetPortScansDesc"),
      expression: "tcp.flags.syn == 1",
      icon: Crosshair,
      disabled: !hasAnyProto("TCP"),
      active: filters.flags.includes("syn"),
      apply: () => {
        const isOn = filters.flags.includes("syn");
        setFilters({
          flags: isOn ? filters.flags.filter((f) => f !== "syn") : [...filters.flags, "syn"],
        });
      },
    },
    {
      label: t("presetRejected"),
      description: t("presetRejectedDesc"),
      expression: "tcp.flags.reset == 1",
      icon: Ban,
      disabled: !hasAnyProto("TCP"),
      active: filters.flags.includes("rst"),
      apply: () => {
        const isOn = filters.flags.includes("rst");
        setFilters({
          flags: isOn ? filters.flags.filter((f) => f !== "rst") : [...filters.flags, "rst"],
        });
      },
    },
    {
      label: t("presetRetransmissions"),
      description: t("presetRetransmissionsDesc"),
      expression: "analysis == retransmissions",
      icon: RefreshCw,
      disabled: !hasAnyProto("TCP"),
      active: filters.analysis.includes("retransmissions"),
      apply: () => {
        const isOn = filters.analysis.includes("retransmissions");
        setFilters({
          analysis: isOn
            ? filters.analysis.filter((a) => a !== "retransmissions")
            : [...filters.analysis, "retransmissions"],
        });
      },
    },
    {
      label: t("presetNewHosts"),
      description: t("presetNewHostsDesc"),
      expression: `new_hosts_window_s == ${filters.newHostsWindowS ?? NEW_HOSTS_WINDOW_S}`,
      icon: UserPlus,
      disabled: false,
      active: filters.newHostsWindowS != null,
      apply: () => {
        const isOn = filters.newHostsWindowS != null;
        setFilters({ newHostsWindowS: isOn ? null : NEW_HOSTS_WINDOW_S });
      },
    },
  ];

  // Empty state: no protocols — presets can't match anything pre-PCAP,
  // so they only render in the main path below.
  if (availableProtocols.length === 0) {
    return (
      <div className="space-y-2">
        <h4 className="text-xs font-medium text-zinc-400 uppercase tracking-wider flex items-center gap-1.5">
          <Filter className="h-3 w-3" />
          {t("filters")}
        </h4>
        <p className="text-xs text-zinc-500">{t("loadPcapHint")}</p>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <h4 className="text-xs font-medium text-zinc-400 uppercase tracking-wider flex items-center gap-1.5">
          <Filter className="h-3 w-3" />
          {t("filters")}
          {hasActiveFilters && (
            <span className="ml-1 px-1.5 py-0.5 bg-blue-600 text-white text-[10px] rounded-full font-bold">
              {(
                (filters.protocols.length > 0 || filters.excludedProtocols.length > 0 ? 1 : 0) +
                (filters.ip !== "" ? 1 : 0) +
                (filters.srcIp !== "" ? 1 : 0) +
                (filters.dstIp !== "" ? 1 : 0) +
                (filters.subnetScope !== "all" ? 1 : 0) +
                (filters.port !== "" ? 1 : 0) +
                (filters.srcPort !== "" ? 1 : 0) +
                (filters.dstPort !== "" ? 1 : 0) +
                (filters.search !== "" ? 1 : 0) +
                (filters.synOnly ? 1 : 0) +
                (filters.rstOnly ? 1 : 0) +
                (filters.flags.length > 0 ? 1 : 0) +
                (filters.analysis.length > 0 ? 1 : 0) +
                (filters.newHostsWindowS != null ? 1 : 0) +
                (filters.timeFrom != null || filters.timeTo != null ? 1 : 0)
              )}
            </span>
          )}
        </h4>
      </div>

      {/* ── Search ── */}
      <div className="space-y-2">
        <SectionHeading icon={Search}>{t("search")}</SectionHeading>
        <div className="relative">
          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-zinc-500" />
          <input
            type="text"
 onKeyDown={handleInputKeyDown}
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
            placeholder={t("searchPlaceholder")}
            className="w-full bg-zinc-800 text-zinc-200 text-xs rounded-lg pl-8 pr-7 py-2
                       border border-zinc-700 focus:border-blue-500 focus:outline-none
                       placeholder:text-zinc-500"
          />
          {searchText && (
            <button
              onClick={() => {
                setSearchText("");
                setFilters({ search: "" });
              }}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-zinc-500 hover:text-zinc-300 transition-colors active:scale-90"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
        {searchFieldsSummary && (
          <p className="text-[10px] text-zinc-600">
            {t("searchScopeLabel")} {searchFieldsSummary}
          </p>
        )}
      </div>

      {/* ── Scope (All / Local / External) ── */}
      <div className="space-y-2">
        <SectionHeading icon={Home} showClear={scopeActive} onClear={clearScope}>{t("scope")}</SectionHeading>
        <Segmented
          value={filters.subnetScope}
          onChange={(v) => setFilters({ subnetScope: v })}
          options={[
            { value: "all", label: t("all") },
            { value: "local", label: localSubnet ? `${t("local")} (${localSubnet.split("/")[0]})` : t("local") },
            { value: "external", label: t("external") },
          ]}
        />
      </div>

      {/* ── IP / Device ── */}
      <div className="space-y-2">
        <SectionHeading icon={Globe} showClear={ipActive} onClear={clearIp}>{t("ipDevice")}</SectionHeading>
        <Segmented
          value={ipMode}
          onChange={handleIpMode}
          options={[
            { value: "any", label: t("anyIp") },
            { value: "custom", label: t("specify") },
          ]}
        />
        {ipMode === "any" ? (
          <div className="relative">
            <input
              type="text"
 onKeyDown={handleInputKeyDown}
              value={ipText}
              onChange={(e) => setIpText(e.target.value)}
              placeholder={t("ipAnyPlaceholder")}
              className="w-full bg-zinc-800 text-zinc-200 text-xs rounded-lg px-2.5 py-2
                         border border-zinc-700 focus:border-blue-500 focus:outline-none
                         placeholder:text-zinc-500 font-mono"
            />
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-2">
            <div>
              <span className="block text-[10px] text-zinc-500 mb-1">{t("srcIp")}</span>
              <input
                type="text"
 onKeyDown={handleInputKeyDown}
                value={srcIpText}
                onChange={(e) => setSrcIpText(e.target.value)}
                placeholder={t("anyPlaceholder")}
                className="w-full bg-zinc-800 text-zinc-200 text-xs rounded-lg px-2.5 py-2
                           border border-zinc-700 focus:border-blue-500 focus:outline-none
                           placeholder:text-zinc-500 font-mono"
              />
            </div>
            <div>
              <span className="block text-[10px] text-zinc-500 mb-1">{t("dstIp")}</span>
              <input
                type="text"
 onKeyDown={handleInputKeyDown}
                value={dstIpText}
                onChange={(e) => setDstIpText(e.target.value)}
                placeholder={t("anyPlaceholder")}
                className="w-full bg-zinc-800 text-zinc-200 text-xs rounded-lg px-2.5 py-2
                           border border-zinc-700 focus:border-blue-500 focus:outline-none
                           placeholder:text-zinc-500 font-mono"
              />
            </div>
          </div>
        )}
        <p className="text-[10px] text-zinc-600">
          {t("ipHint")}
        </p>
      </div>

      {/* ── Port ── */}
      <div className="space-y-2">
        <SectionHeading icon={Waypoints} showClear={portActive} onClear={clearPort}>{t("port")}</SectionHeading>
        <Segmented
          value={portMode}
          onChange={handlePortMode}
          options={[
            { value: "any", label: t("anyPort") },
            { value: "custom", label: t("specify") },
          ]}
        />
        {portMode === "any" ? (
          <input
            type="text"
 onKeyDown={handleInputKeyDown}
            inputMode="numeric"
            value={portText}
            onChange={(e) => setPortText(e.target.value)}
            placeholder={t("portAnyPlaceholder")}
            className="w-full bg-zinc-800 text-zinc-200 text-xs rounded-lg px-2.5 py-2
                       border border-zinc-700 focus:border-blue-500 focus:outline-none
                       placeholder:text-zinc-500 font-mono"
          />
        ) : (
          <div className="grid grid-cols-2 gap-2">
            <div>
              <span className="block text-[10px] text-zinc-500 mb-1">{t("srcPort")}</span>
              <input
                type="text"
 onKeyDown={handleInputKeyDown}
                inputMode="numeric"
                value={srcPortText}
                onChange={(e) => setSrcPortText(e.target.value)}
                placeholder={t("anyPlaceholder")}
                className="w-full bg-zinc-800 text-zinc-200 text-xs rounded-lg px-2.5 py-2
                           border border-zinc-700 focus:border-blue-500 focus:outline-none
                           placeholder:text-zinc-500 font-mono"
              />
            </div>
            <div>
              <span className="block text-[10px] text-zinc-500 mb-1">{t("dstPort")}</span>
              <input
                type="text"
 onKeyDown={handleInputKeyDown}
                inputMode="numeric"
                value={dstPortText}
                onChange={(e) => setDstPortText(e.target.value)}
                placeholder={t("anyPlaceholder")}
                className="w-full bg-zinc-800 text-zinc-200 text-xs rounded-lg px-2.5 py-2
                           border border-zinc-700 focus:border-blue-500 focus:outline-none
                           placeholder:text-zinc-500 font-mono"
              />
            </div>
          </div>
        )}
        <p className="text-[10px] text-zinc-600">
          {t("portHint")}
        </p>
      </div>

      {/* ── Time ── */}
      <div className="space-y-2">
        <SectionHeading icon={Clock} showClear={timeActive} onClear={clearTime}>{t("time")}</SectionHeading>
        <Segmented
          value={timeMode}
          onChange={(v) => setTimeMode(v)}
          options={[
            { value: "from", label: t("timeModeFrom") },
            { value: "to", label: t("timeModeTo") },
            { value: "around", label: t("timeModeAround") },
          ]}
        />
        <input
          type="text"
          onKeyDown={handleInputKeyDown}
          value={timeAnchor.text}
          onChange={(e) => handleTimeAnchorChange(e.target.value)}
          placeholder={t("timeAnchorPlaceholder")}
          className="w-full bg-zinc-800 text-zinc-200 text-xs rounded-lg px-2.5 py-2
                     border border-zinc-700 focus:border-blue-500 focus:outline-none
                     placeholder:text-zinc-500 font-mono"
        />
        {timeMode === "around" && (
          <div className="flex items-center gap-1.5">
            <span className="text-[10px] text-zinc-500">±</span>
            <input
              type="text"
              onKeyDown={handleInputKeyDown}
              inputMode="decimal"
              value={timeWindowText}
              onChange={(e) => setTimeWindowText(e.target.value)}
              placeholder="5"
              className="w-14 bg-zinc-800 text-zinc-200 text-xs rounded-lg px-2 py-2
                         border border-zinc-700 focus:border-blue-500 focus:outline-none
                         placeholder:text-zinc-500 font-mono text-center"
            />
            <span className="text-[10px] text-zinc-500">s</span>
          </div>
        )}
        {captureRangeHint && (
          <p className="text-[10px] text-zinc-600">
            {t("timeCaptureRange").replace("{range}", captureRangeHint)}
          </p>
        )}
        <p className="text-[10px] text-zinc-600">{t("timeHint")}</p>
        {timeExpression && (
          <div className="border-l-2 border-blue-600/60 pl-2">
            <p className="text-[10px] text-zinc-500">
              <span className="uppercase tracking-wider">
                {t("appliedFilter")}:
              </span>{" "}
              <code className="font-mono text-blue-300">{timeExpression}</code>
            </p>
          </div>
        )}
      </div>

      {/* ── TCP flags (include-only; a packet must have ALL selected flags) ── */}
      <div className="space-y-2">
        <SectionHeading icon={Flag} showClear={flagsActive} onClear={clearFlags}>{t("tcpFlags")}</SectionHeading>
        <div className="flex flex-wrap gap-1.5">
          {TCP_FLAGS.map((flag) => {
            const active = filters.flags.includes(flag);
            return (
              <button
                key={flag}
                onClick={() => {
                  setFilters({
                    flags: active
                      ? filters.flags.filter((f) => f !== flag)
                      : [...filters.flags, flag],
                  });
                }}
                className={cn(
                  "flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium transition-all active:scale-[0.95]",
                  active
                    ? "bg-blue-600 text-white shadow-lg"
                    : "bg-zinc-800 text-zinc-300 hover:bg-zinc-700",
                )}
              >
                {active && <Check className="h-3 w-3" />}
                {flag.toUpperCase()}
              </button>
            );
          })}
        </div>
      </div>

      {/* ── Protocols ── */}
      <div className="space-y-2">
        <SectionHeading icon={Filter} showClear={protocolsActive} onClear={clearProtocols}>{t("protocols")}</SectionHeading>
        <Segmented
          value={protoMode}
          onChange={handleProtoMode}
          options={[
            { value: "all", label: t("protoModeAll") },
            { value: "include", label: t("protoModeInclude") },
            { value: "exclude", label: t("protoModeExclude") },
          ]}
        />
        {protoMode !== "all" && (
          <>
            <div className="flex flex-wrap gap-1.5">
              {availableProtocols.map((proto) => {
                const style = getProtocolStyle(proto);
                const active =
                  protoMode === "include"
                    ? filters.protocols.includes(proto)
                    : filters.excludedProtocols.includes(proto);
                return (
                  <button
                    key={proto}
                    onClick={() => handleProtoChip(proto)}
                    title={
                      protoMode === "include"
                        ? `${proto}: ${active ? "stop filtering by this" : "show only this"}`
                        : `${proto}: ${active ? "stop hiding this" : "hide this"}`
                    }
                    className={cn(
                      "flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium transition-all active:scale-[0.95]",
                      active && protoMode === "include" && [style.active, "text-white shadow-lg"],
                      active && protoMode === "exclude" && [
                        "bg-rose-900/60 text-rose-300 border border-rose-700",
                        "line-through",
                      ],
                      !active && [style.bg, style.text, "hover:brightness-125"],
                    )}
                  >
                    {active && protoMode === "include" && <Check className="h-3 w-3" />}
                    {active && protoMode === "exclude" && <X className="h-3 w-3" />}
                    {proto}
                  </button>
                );
              })}
            </div>
            <p className="text-[10px] text-zinc-600">
              {protoMode === "include" ? t("protoHintInclude") : t("protoHintExclude")}
            </p>
          </>
        )}
      </div>
      {/* ── Quick recipes ── */}
      <div className="space-y-2">
        <SectionHeading icon={ShieldAlert} showClear={qfActive} onClear={clearQuickFilters}>{t("quickFilters")}</SectionHeading>
        <div className="flex flex-wrap gap-1.5">
          {recipes.map((r) => (
            <button
              key={r.label}
              onClick={r.apply}
              disabled={r.disabled}
              title={r.disabled ? t("notInCapture") : undefined}
              className={cn(
                "flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium transition-all active:scale-[0.95]",
                r.active
                  ? "bg-blue-600 text-white shadow-lg"
                  : r.disabled
                    ? "bg-zinc-800/50 text-zinc-600 cursor-not-allowed"
                    : "bg-zinc-800 text-zinc-300 hover:bg-zinc-700",
              )}
            >
              <r.icon className="h-3 w-3" />
              {r.label}
            </button>
          ))}
        </div>
        {/* Concrete expression of every active preset — what the filter actually does */}
        {recipes
          .filter((r) => r.active)
          .map((r) => (
            <div
              key={r.label}
              className="border-l-2 border-blue-600/60 pl-2 space-y-0.5"
            >
              <p className="text-[10px] text-zinc-500">
                <span className="uppercase tracking-wider">
                  {t("appliedFilter")}:
                </span>{" "}
                <code className="font-mono text-blue-300">{r.expression}</code>
              </p>
              <p className="text-[10px] text-zinc-400 leading-relaxed">
                {r.description}
              </p>
            </div>
          ))}
        {/* Disabled presets — static reason line (hover alone is invisible on touch) */}
        {recipes
          .filter((r) => r.disabled && !r.active)
          .map((r) => (
            <p
              key={r.label}
              className="text-[10px] text-zinc-600 leading-relaxed border-l-2 border-zinc-700/60 pl-2"
            >
              <span className="font-medium text-zinc-500">{r.label}:</span>{" "}
              {t("notInCapture")}
            </p>
          ))}
      </div>

      {/* ── Apply + Reset ── */}
      <div className="space-y-1.5 pt-1">
        {isDirty && (
          <button
            onClick={applyFilters}
            className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-medium transition-all active:scale-[0.98] bg-blue-600 text-white hover:bg-blue-500 shadow-lg"
          >
            <Filter className="h-3.5 w-3.5" />
            {t("applyFilters")}
          </button>
        )}

        {/* ── AI Graph Highlight — clearance grouped with the other clearance
            actions; green dot ties the row to the green graph highlight ── */}
        {aiHighlight && (
          <SectionHeading
            icon={Sparkles}
            showClear
            onClear={clearAiHighlight}
            clearTitle={t("aiClearHighlight")}
          >
            <span className="inline-flex items-center gap-1.5">
              <span className="h-1.5 w-1.5 rounded-full bg-green-400 shrink-0" />
              {t("aiHighlight")}
            </span>
          </SectionHeading>
        )}

        {/* ── Stream focus — the ONLY cancel entry point: unfollows the
            stream (restores the full packet list) and clears the yellow
            graph marker; amber dot ties the row to the marker. The AI
            button runs the one-click AI briefing of the followed stream ── */}
        {streamFocus && (
          <SectionHeading
            icon={X}
            showClear
            onClear={() => {
              setFollowedStream(null);
              setStreamFocus(null);
            }}
            clearTitle={t("streamFocusClear")}
            action={
              followedStream != null && (
                <span
                  className="inline-flex"
                  title={!aiReady ? t("aiActionNeedsKey") : undefined}
                >
                  <button
                    onClick={() => {
                      if (aiReady) void analyzeStream(sessionId, followedStream);
                    }}
                    disabled={analysisLoading || !aiReady}
                    title={aiReady ? t("aiAnalyzeStream").replace("{n}", String(followedStream)) : undefined}
                    aria-label={t("aiAnalyzeStream").replace("{n}", String(followedStream))}
                    className="text-zinc-600 hover:text-blue-300 disabled:opacity-40 transition-colors active:scale-90"
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                  </button>
                </span>
              )
            }
          >
            <span className="inline-flex items-center gap-1.5">
              <span className="h-1.5 w-1.5 rounded-full bg-amber-400 shrink-0" />
              {t("streamFocus")}
            </span>
          </SectionHeading>
        )}

        {hasActiveFilters && (
          <button
            onClick={() => {
              setFilters({
                protocols: [],
                excludedProtocols: [],
                ip: "",
                srcIp: "",
                dstIp: "",
                subnetScope: "all",
                port: "",
                srcPort: "",
                dstPort: "",
                search: "",
                synOnly: false,
                rstOnly: false,
                flags: [],
                analysis: [],
                newHostsWindowS: null,
                timeFrom: null,
                timeTo: null,
              });
              setSearchText("");
              setIpText("");
              setSrcIpText("");
              setDstIpText("");
              setPortText("");
              setSrcPortText("");
              setDstPortText("");
              setTimeAnchor({ text: "", epoch: null });
              setIpMode("any");
              setPortMode("any");
              setProtoMode("all");
            }}
            className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-medium
                       bg-zinc-800 text-zinc-400 hover:bg-zinc-700 hover:text-zinc-200 transition-all active:scale-[0.98]"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            {t("clearAll")}
          </button>
        )}
      </div>
    </div>
  );
}
