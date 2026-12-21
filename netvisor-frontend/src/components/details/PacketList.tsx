import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, AlertTriangle } from "lucide-react";
import { fetchPackets } from "@/api/sessions.api";
import type { FilteredPacket } from "@/api/sessions.api";
import { useUiStore } from "@/stores/ui.store";
import { useI18n } from "@/i18n";
import { getPacketColor } from "@/lib/protocol-colors";
import { cn } from "@/lib/utils";
import { formatPacketLength } from "@/lib/format";

const PAGE_SIZE = 30;

interface PacketListProps {
  /** Session ID for API calls. */
  sessionId: string;
  /** Either-side (or single-side per ipDirection) IP filter. */
  ip?: string | null;
  /** Match direction for the generic `ip` filter ("any" = either side). */
  ipDirection?: "src" | "dst" | "any";
  /** Filter by source IP (e.g. edge source). */
  srcIp?: string | null;
  /** Filter by destination IP (e.g. edge target). */
  dstIp?: string | null;
}

/**
 * Compact packet list for the right sidebar (node/edge drill-down).
 * Wireshark-style rows; clicking a row opens the full packet dissection view.
 * Owns its scroll container: reaching the bottom auto-loads the next page,
 * with a "Load more" button as an explicit fallback.
 */
export function PacketList({
  sessionId,
  ip,
  ipDirection,
  srcIp,
  dstIp,
}: PacketListProps) {
  const [packets, setPackets] = useState<FilteredPacket[]>([]);
  const [totalPackets, setTotalPackets] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const generationRef = useRef(0);
  const loadingMoreRef = useRef(false);

  const setSelectedPacket = useUiStore((s) => s.setSelectedPacket);
  const selectedPacketIndex = useUiStore((s) => s.selectedPacketIndex);
  const followedStream = useUiStore((s) => s.followedStream);
  const filterFlags = useUiStore((s) => s.filters.flags);
  const filterAnalysis = useUiStore((s) => s.filters.analysis);
  const filterNewHostsWindowS = useUiStore((s) => s.filters.newHostsWindowS);
  const { t } = useI18n();

  const filterOptions = {
    ip: ip || undefined,
    ipDirection: ip ? ipDirection ?? "any" : undefined,
    srcIp: srcIp || undefined,
    dstIp: dstIp || undefined,
    stream: followedStream ?? undefined,
    flags: filterFlags.length > 0 ? filterFlags : undefined,
    analysis: filterAnalysis.length > 0 ? filterAnalysis : undefined,
    newHostsWindowS: filterNewHostsWindowS ?? undefined,
  };

  // First page — resets whenever the data context (filters) changes
  const contextKey = [
    sessionId,
    ip ?? "",
    ipDirection ?? "",
    srcIp ?? "",
    dstIp ?? "",
    followedStream ?? "",
    filterFlags.join(","),
    filterAnalysis.join(","),
    filterNewHostsWindowS ?? "",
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
      ip: ip || undefined,
      ipDirection: ip ? ipDirection ?? "any" : undefined,
      srcIp: srcIp || undefined,
      dstIp: dstIp || undefined,
      stream: followedStream ?? undefined,
      flags: filterFlags.length > 0 ? filterFlags : undefined,
      analysis: filterAnalysis.length > 0 ? filterAnalysis : undefined,
      newHostsWindowS: filterNewHostsWindowS ?? undefined,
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
  }, [contextKey]);

  // Load the next page (scroll sentinel or the "Load more" button)
  const loadMore = useCallback(() => {
    if (loading || loadingMoreRef.current) return;
    if (totalPackets === 0 || packets.length >= totalPackets) return;
    const generation = generationRef.current;
    const nextPage = page + 1;
    loadingMoreRef.current = true;
    setLoadingMore(true);
    setError(null);
    fetchPackets(sessionId, {
      ...filterOptions,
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
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    loading,
    page,
    packets.length,
    totalPackets,
    sessionId,
    ip,
    ipDirection,
    srcIp,
    dstIp,
    followedStream,
    filterFlags,
    filterAnalysis,
    filterNewHostsWindowS,
  ]);

  // Scroll sentinel: trigger loadMore ~120px before the bottom
  const handleScroll = (e: React.UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 120) {
      loadMore();
    }
  };

  const filterActive = !!(
    ip ||
    srcIp ||
    dstIp ||
    followedStream != null ||
    filterFlags.length > 0 ||
    filterAnalysis.length > 0 ||
    filterNewHostsWindowS != null
  );

  return (
    <div className="h-full min-h-0 flex flex-col">
      {/* Status line */}
      <div className="flex items-center justify-between px-3 py-1.5 text-[11px] text-zinc-500 border-b border-zinc-800/50 shrink-0">
        <span>
          {loading
            ? t("loadingPacketsShort")
            : t(totalPackets === 1 ? "packetsOfTotalOne" : "packetsOfTotal")
                .replace("{shown}", packets.length.toLocaleString())
                .replace("{total}", totalPackets.toLocaleString())}
        </span>
      </div>

      {/* Error state */}
      {error && (
        <div className="flex items-center gap-2 px-3 py-2 text-xs text-amber-400 bg-amber-950/20 shrink-0">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          {error}
        </div>
      )}

      {/* Rows — appending pages as you scroll */}
      <div
        ref={scrollRef}
        className="flex-1 min-h-0 overflow-y-auto"
        onScroll={handleScroll}
      >
        {loading ? (
          <div className="flex items-center justify-center p-6">
            <Loader2 className="h-4 w-4 animate-spin text-zinc-500" />
          </div>
        ) : packets.length === 0 ? (
          <div className="p-4 text-center">
            <p className="text-xs text-zinc-500">
              {filterActive ? t("noPacketsMatch") : t("noPackets")}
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
                    "w-full grid grid-cols-[2.25rem_5.5rem_1fr_3.5rem] gap-1.5 px-2.5 py-1.5 text-[11px] text-left border-b border-zinc-800/50 transition-colors",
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
                  <span className="flex items-center gap-1 min-w-0">
                    <span className={cn("w-1.5 h-1.5 rounded-full shrink-0", color.dot)} />
                    <span className={cn("font-medium shrink-0", color.text)}>
                      {pkt.protocol}
                    </span>
                    <span className="text-zinc-400 font-mono truncate">
                      {pkt.srcIp}{pkt.srcPort != null && `:${pkt.srcPort}`} &rarr; {pkt.dstIp}{pkt.dstPort != null && `:${pkt.dstPort}`}
                    </span>
                  </span>
                  <span className="text-right text-zinc-500 font-mono">
                    {formatPacketLength(pkt.length)}
                  </span>
                  <span className="col-span-4 text-zinc-500 truncate pl-1" title={pkt.info}>
                    {pkt.info}
                  </span>
                </button>
              );
            })}
            {loadingMore && (
              <div className="flex items-center justify-center p-2">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-zinc-500" />
              </div>
            )}
          </>
        )}
      </div>

      {/* Explicit load-more fallback (scroll sentinel also triggers) */}
      {!loading && packets.length > 0 && packets.length < totalPackets && (
        <div className="px-2 py-1.5 border-t border-zinc-800/50 shrink-0">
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
      {!loading && packets.length > 0 && packets.length >= totalPackets && totalPackets > PAGE_SIZE && (
        <div className="px-3 py-1.5 text-center text-[10px] text-zinc-600 border-t border-zinc-800/50 shrink-0">
          {t("endOfList").replace("{total}", totalPackets.toLocaleString())}
        </div>
      )}
    </div>
  );
}
