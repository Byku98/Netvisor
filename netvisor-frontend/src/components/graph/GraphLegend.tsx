import { useI18n } from "@/i18n";
import { cn } from "@/lib/utils";

/** Node type color legend for the network graph. */
const NODE_TYPES = [
  { type: "Router", color: "bg-amber-500", icon: "🔀" },
  { type: "Switch", color: "bg-violet-500", icon: "🔌" },
  { type: "Server", color: "bg-blue-500", icon: "🖧" },
  { type: "Firewall", color: "bg-red-500", icon: "🛡" },
  { type: "Client", color: "bg-green-500", icon: "👤" },
  { type: "ARP-only host (probe target)", color: "bg-pink-500", icon: "📡" },
  { type: "Unknown", color: "bg-gray-500", icon: "?" },
];

/**
 * Legend showing node type color mapping.
 * Displayed alongside the network graph.
 */
export function GraphLegend() {
  const { t } = useI18n();
  return (
    <div className="space-y-2">
      <h4 className="text-xs font-medium text-zinc-400 uppercase tracking-wider">
        Device Types
      </h4>
      <div className="space-y-1.5">
        {NODE_TYPES.map(({ type, color, icon }) => (
          <div key={type} className="flex items-center gap-2">
            <div className={cn("w-3 h-3 rounded-full flex items-center justify-center", color)}>
              <span className="text-[8px] leading-none">{icon}</span>
            </div>
            <span className="text-xs text-zinc-400">{type}</span>
          </div>
        ))}
      </div>
      <div className="pt-2 border-t border-zinc-800">
        <h4 className="text-xs font-medium text-zinc-400 uppercase tracking-wider mb-1.5">
          Edge Weight
        </h4>
        <p className="text-xs text-zinc-500">
          Thicker lines = more packets between hosts
        </p>
      </div>
      {/* Discoverability hint for the hover classification tooltip (issue #49 M2) */}
      <p className="text-xs text-zinc-500">{t("legendHoverHint")}</p>
    </div>
  );
}