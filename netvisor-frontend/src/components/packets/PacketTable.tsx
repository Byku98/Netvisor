import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, AlertTriangle, Zap, Search } from "lucide-react";
import { fetchPackets, checkTsharkStatus } from "@/api/sessions.api";
import type { FilteredPacket } from "@/api/sessions.api";
import { useUiStore } from "@/stores/ui.store";
import { useI18n } from "@/i18n";
import { getPacketColor } from "@/lib/protocol-colors";
import { cn } from "@/lib/utils";
import { formatPacketLength } from "@/lib/format";

const PAGE_SIZE = 50;

interface PacketTableProps {
  /** Session ID for API calls. */
  sessionId: string;
  /** Dominant local subnet in CIDR (for Local/External scope), e.g. "192.168.1.0/24". */
  localSubnet: string | null;
}

/**
 * Full-width Wireshark-style packet table for the main content area.
 * Shows every packet as gathered from the PCAP file, appending pages
 * as you scroll, with an explicit "Load more" button as a fallback.
 * Row click → select packet (details appear in right sidebar).
 */
export function PacketTable({ sessionId, localSubnet }: PacketTableProps) {
  const [packets, setPackets] = useState<FilteredPacket[]>([]);
  const [totalPackets, setTotalPackets] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const generationRef = useRef(0);
  const loadingMoreRef = useRef(false);
  const { t } = useI18n();

  const selectedPacketIndex = useUiStore((s) => s.selectedPacketIndex);
  const setSelectedPacket = useUiStore((s) => s.setSelectedPacket);
  const selectedProtocols = useUiStore((s) => s.filters.protocols);
  const excludedProtocols = useUiStore((s) => s.filters.excludedProtocols);
  const followedStream = useUiStore((s) => s.followedStream);
  const filterIp = useUiStore((s) => s.filters.ip);
  const filterSrcIp = useUiStore((s) => s.filters.srcIp);
  const filterDstIp = useUiStore((s) => s.filters.dstIp);
  const subnetScope = useUiStore((s) => s.filters.subnetScope);
  const filterPort = useUiStore((s) => s.filters.port);
  const filterSrcPort = useUiStore((s) => s.filters.srcPort);
  const filterDstPort = useUiStore((s) => s.filters.dstPort);
  const filterSearch = useUiStore((s) => s.filters.search);
  const synOnly = useUiStore((s) => s.filters.synOnly);
  const rstOnly = useUiStore((s) => s.filters.rstOnly);
  const filterFlags = useUiStore((s) => s.filters.flags);
  const filterAnalysis = useUiStore((s) => s.filters.analysis);
  const filterNewHostsWindowS = useUiStore((s) => s.filters.newHostsWindowS);
  const filterTimeFrom = useUiStore((s) => s.filters.timeFrom);
  const filterTimeTo = useUiStore((s) => s.filters.timeTo);
  const [sourceMode, setSourceMode] = useState<"tshark" | "scapy" | null>(null);

  // Any packet-level filter active? Drives the empty-state wording:
  // "no packets match" vs a capture that simply has no packets.
  const packetFiltersActive = !!(
    selectedProtocols.length > 0 ||
    excludedProtocols.length > 0 ||
    filterIp ||
    filterSrcIp ||
    filterDstIp ||
    subnetScope !== "all" ||
    filterPort ||
    filterSrcPort ||
    filterDstPort ||
    filterSearch ||
    synOnly ||
    rstOnly ||
    filterFlags.length > 0 ||
    filterAnalysis.length > 0 ||
    filterNewHostsWindowS != null ||
    followedStream != null ||
    filterTimeFrom != null ||
    filterTimeTo != null
  );

  useEffect(() => {
    checkTsharkStatus(sessionId)
      .then((s) => setSourceMode(s.mode))
      .catch(() => setSourceMode(null));
  }, [sessionId]);

  // First page — resets the accumulated list whenever the filter context changes
  const filterKey = [
    sessionId, selectedProtocols.join(","), excludedProtocols.join(","),
    followedStream, filterIp, filterSrcIp, filterDstIp, subnetScope, localSubnet,
    filterPort, filterSrcPort, filterDstPort, filterSearch, synOnly, rstOnly,
    filterFlags.join(","), filterAnalysis.join(","), filterNewHostsWindowS, filterTimeFrom, filterTimeTo,
  ].join("|");

  useEffect(() => {
    const generation = ++generationRef.current;
    loadingMoreRef.current = false;
    setLoading(true);
    setLoadingMore(false);
    setError(null);
    setPackets([]);
    setTotalPackets(0);
    setPage(1);
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
    fetchPackets(sessionId, {
      protocol: selectedProtocols.length > 0 ? selectedProtocols.join(",") : undefined,
      protocolExclude: excludedProtocols.length > 0 ? excludedProtocols.join(",") : undefined,
      ip: filterIp || undefined,
      srcIp: filterSrcIp || undefined,
      dstIp: filterDstIp || undefined,
      stream: followedStream ?? undefined,
      subnet: subnetScope !== "all" ? localSubnet ?? undefined : undefined,
      subnetScope: subnetScope !== "all" ? subnetScope : undefined,
      port: filterPort || undefined,
      srcPort: filterSrcPort || undefined,
      dstPort: filterDstPort || undefined,
      search: filterSearch || undefined,
      synOnly,
      rstOnly,
      flags: filterFlags.length > 0 ? filterFlags : undefined,
      analysis: filterAnalysis.length > 0 ? filterAnalysis : undefined,
      newHostsWindowS: filterNewHostsWindowS ?? undefined,
      timeFrom: filterTimeFrom ?? undefined,
      timeTo: filterTimeTo ?? undefined,
      page: 1,
      pageSize: PAGE_SIZE,
    })
      .then((data) => {
        if (generation !== generationRef.current) return;
        setPackets(data.packets);
        setTotalPackets(data.total);
      })
      .catch((err) => {
        if (generation !== generationRef.current) return;
        setError(err instanceof Error ? err.message : t("failedLoadPackets"));
      })
      .finally(() => {
        if (generation !== generationRef.current) return;
        setLoading(false);
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filterKey]);

  // Auto-load the next page (called when the table is scrolled near its end
  // or via the explicit "Load more" button)
  const loadMore = useCallback(() => {
    if (loading || loadingMoreRef.current) return;
    if (packets.length === 0 || packets.length >= totalPackets) return;
    const generation = generationRef.current;
    const nextPage = page + 1;
    loadingMoreRef.current = true;
    setLoadingMore(true);
    setError(null);
    fetchPackets(sessionId, {
      protocol: selectedProtocols.length > 0 ? selectedProtocols.join(",") : undefined,
      protocolExclude: excludedProtocols.length > 0 ? excludedProtocols.join(",") : undefined,
      ip: filterIp || undefined,
      srcIp: filterSrcIp || undefined,
      dstIp: filterDstIp || undefined,
      stream: followedStream ?? undefined,
      subnet: subnetScope !== "all" ? localSubnet ?? undefined : undefined,
      subnetScope: subnetScope !== "all" ? subnetScope : undefined,
      port: filterPort || undefined,
      srcPort: filterSrcPort || undefined,
      dstPort: filterDstPort || undefined,
      search: filterSearch || undefined,
      synOnly,
      rstOnly,
      flags: filterFlags.length > 0 ? filterFlags : undefined,
      analysis: filterAnalysis.length > 0 ? filterAnalysis : undefined,
      newHostsWindowS: filterNewHostsWindowS ?? undefined,
      timeFrom: filterTimeFrom ?? undefined,
      timeTo: filterTimeTo ?? undefined,
      page: nextPage,
      pageSize: PAGE_SIZE,
    })
      .then((data) => {
        if (generation !== generationRef.current) return;
        // Merge by packet index — guards against double-fetch races
        setPackets((prev) => {
          const seen = new Set(prev.map((p) => p.packetIndex));
          const fresh = data.packets.filter((p) => !seen.has(p.packetIndex));
          return [...prev, ...fresh];
        });
        setTotalPackets(data.total);
        setPage(nextPage);
      })
      .catch((err) => {
        if (generation !== generationRef.current) return;
        setError(err instanceof Error ? err.message : t("failedLoadPackets"));
      })
      .finally(() => {
        if (generation !== generationRef.current) return;
        loadingMoreRef.current = false;
        setLoadingMore(false);
      });
  }, [loading, page, packets.length, totalPackets, sessionId,
      selectedProtocols, excludedProtocols, followedStream, filterIp, filterSrcIp,
      filterDstIp, subnetScope, localSubnet, filterPort, filterSrcPort, filterDstPort,
      filterSearch, synOnly, rstOnly, filterFlags, filterAnalysis, filterNewHostsWindowS, filterTimeFrom, filterTimeTo, t]);

  // Scroll sentinel: trigger loadMore ~150px before the bottom
  const handleScroll = (e: React.UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 150) {
      loadMore();
    }
  };

  return (
    <div className="h-full flex flex-col bg-zinc-950">
      {/* Table header */}
      <div className="grid grid-cols-[3rem_6.5rem_11rem_11rem_4.5rem_4.5rem_1fr] gap-2 px-3 py-2 text-[11px] font-medium text-zinc-400 uppercase tracking-wider border-b border-zinc-800 bg-zinc-900 shrink-0">
        <span className="text-right">#</span>
        <span>Time</span>
        <span>Source</span>
        <span>Destination</span>
        <span>Proto</span>
        <span className="text-right">Len</span>
        <span>Info</span>
      </div>

      {/* Following stream indicator — plain text: the stream focus is
          cancelled only from the filter panel, so no button here */}
      {followedStream != null && (
        <div className="flex items-center gap-2 px-3 py-1.5 text-[11px] bg-blue-950/40 border-b border-blue-800/50 text-blue-300 shrink-0">
          <span className="w-1.5 h-1.5 rounded-full bg-blue-400 shrink-0" />
          {t("followingStream").replace("{n}", String(followedStream))}
        </div>
      )}

      {/* Status line */}
      <div className="flex items-center justify-between px-3 py-1.5 text-[11px] text-zinc-500 border-b border-zinc-800/50 shrink-0">
        <span>
          {loading
            ? t("loadingPackets")
            : t("showingPackets")
                .replace("{shown}", packets.length.toLocaleString())
                .replace("{total}", totalPackets.toLocaleString())}
          {selectedProtocols.length > 0 && !loading && (
            <span className="text-blue-400 ml-2">
              ({selectedProtocols.join(", ")})
            </span>
          )}
          {sourceMode === "scapy" && (
            <span
              className="flex items-center gap-1 text-amber-400 ml-2"
              title={t("scapyModeHint")}
            >
              <Zap className="h-3 w-3" />
              {t("scapyMode")}
            </span>
          )}
        </span>
      </div>

      {/* Error state */}
      {error && (
        <div className="flex items-center gap-2 px-3 py-2 text-xs text-amber-400 bg-amber-950/20 shrink-0">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          {error}
        </div>
      )}

      {/* Packet rows — appending pages as you scroll */}
      <div ref={scrollRef} className="flex-1 overflow-y-auto" onScroll={handleScroll}>
        {loading ? (
          <div className="flex items-center justify-center p-8">
            <Loader2 className="h-6 w-6 animate-spin text-zinc-500" />
          </div>
        ) : packets.length === 0 ? (
          <div className="p-8 text-center space-y-2">
            <Search className="h-6 w-6 mx-auto text-zinc-600" />
            <p className="text-sm text-zinc-500">
              {packetFiltersActive ? t("noPacketsMatch") : t("noPackets")}
            </p>
          </div>
        ) : (
          <>
            {packets.map((pkt) => {
              const color = getPacketColor(pkt.protocol);
              const isSelected = selectedPacketIndex === pkt.packetIndex;
              return (
                <button
                  key={pkt.packetIndex}
                  onClick={() => setSelectedPacket(isSelected ? null : pkt.packetIndex, pkt.stream)}
                  className={cn(
                    "w-full grid grid-cols-[3rem_6.5rem_11rem_11rem_4.5rem_4.5rem_1fr] gap-2 px-3 py-1.5 text-xs text-left border-b border-zinc-800/50 transition-colors",
                    color.bg,
                    isSelected
                      ? "bg-blue-950/50 ring-1 ring-inset ring-blue-500/50"
                      : "hover:bg-zinc-800/50",
                  )}
                >
                  <span className="text-right text-zinc-600 font-mono">
                    {pkt.packetIndex}
                  </span>
                  <span className="text-zinc-400 font-mono truncate">
                    {pkt.timestampFormatted}
                  </span>
                  <span className="text-zinc-300 font-mono truncate" title={pkt.srcIp}>
                    {pkt.srcIp}{pkt.srcPort != null && `:${pkt.srcPort}`}
                  </span>
                  <span className="text-zinc-300 font-mono truncate" title={pkt.dstIp}>
                    {pkt.dstIp}{pkt.dstPort != null && `:${pkt.dstPort}`}
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className={cn("w-1.5 h-1.5 rounded-full shrink-0", color.dot)} />
                    <span className={cn("font-medium truncate", color.text)}>
                      {pkt.protocol}
                    </span>
                  </span>
                  <span className="text-right text-zinc-500 font-mono">
                    {formatPacketLength(pkt.length)}
                  </span>
                  <span className="text-zinc-500 truncate" title={pkt.info}>
                    {pkt.info}
                  </span>
                </button>
              );
            })}
            {loadingMore && (
              <div className="flex items-center justify-center p-3">
                <Loader2 className="h-4 w-4 animate-spin text-zinc-500" />
              </div>
            )}
          </>
        )}
      </div>

      {/* Explicit load-more fallback (scroll sentinel also triggers) */}
      {!loading && packets.length > 0 && packets.length < totalPackets && (
        <div className="px-3 py-1.5 border-t border-zinc-800 shrink-0">
          <button
            type="button"
            onClick={loadMore}
            disabled={loadingMore}
            className="w-full flex items-center justify-center gap-1.5 px-2 py-1 rounded text-[11px] font-medium text-zinc-300 bg-zinc-800 hover:bg-zinc-700 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            {loadingMore && <Loader2 className="h-3 w-3 animate-spin" />}
            {loadingMore
              ? t("loadingMore")
              : `${t("loadMore")} (${packets.length.toLocaleString()} / ${totalPackets.toLocaleString()})`}
          </button>
        </div>
      )}

      {/* Bottom status */}
      <div className="px-3 py-1.5 text-[10px] text-zinc-600 border-t border-zinc-800 shrink-0 text-center">
        {loadingMore
          ? t("loadingMorePackets")
          : packets.length > 0 && packets.length >= totalPackets
            ? t("endOfList").replace("{total}", totalPackets.toLocaleString())
            : packets.length > 0
              ? t("scrollForMore")
                  .replace("{loaded}", packets.length.toLocaleString())
                  .replace("{total}", totalPackets.toLocaleString())
              : ""}
      </div>
    </div>
  );
}
