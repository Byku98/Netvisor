import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import cytoscape, { type Core, type EventObject } from "cytoscape";
import dagre from "cytoscape-dagre";
import fcose from "cytoscape-fcose";
import type { NetworkNode, TopologyResponse } from "@/types/network.types";
import { useUiStore } from "@/stores/ui.store";
import { useI18n } from "@/i18n";
import {
  formatConf,
  formatVendor,
  hostnameSourceFamily,
} from "@/lib/host-evidence";

interface NetworkGraphProps {
  /** Full topology response from the backend. */
  topology: TopologyResponse;
  /** Filtered Cytoscape elements to render. */
  elements: {
    nodes: Array<{ data: Record<string, unknown> }>;
    edges: Array<{ data: Record<string, unknown> }>;
  };
}

/** Color map for node types. */
const NODE_COLORS: Record<string, string> = {
  router: "#f59e0b",
  switch: "#8b5cf6",
  server: "#3b82f6",
  firewall: "#ef4444",
  client: "#22c55e",
  arp: "#ec4899",
  unknown: "#6b7280",
};

/**
 * SVG icons for each device type — rendered as Cytoscape node backgrounds.
 * 32×32 viewBox with the glyph inside a ~24×24 safe area: node backgrounds are
 * clipped to the ellipse shape, so edge-adjacent strokes would get cut otherwise.
 */
const NODE_ICONS: Record<string, string> = {
  // Router (Cisco-style): circle with counter-flowing arrows
  router: `data:image/svg+xml;utf8,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="white" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="16" cy="16" r="12.5"/><path d="M8.5 12.5h11.5"/><path d="M17 9.5l3.5 3-3.5 3"/><path d="M23.5 19.5H12"/><path d="M15 16.5l-3.5 3 3.5 3"/></svg>')}`,
  // Switch: box with staggered pass-through arrows
  switch: `data:image/svg+xml;utf8,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="white" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="9.5" width="25" height="13" rx="2"/><path d="M7 13.5h5.5"/><path d="M10.5 11.5l2.5 2-2.5 2"/><path d="M25 18.5h-5.5"/><path d="M21.5 16.5L19 18.5l2.5 2"/></svg>')}`,
  // Server: two rack units with status LEDs
  server: `data:image/svg+xml;utf8,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="white" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="5.5" width="20" height="9.5" rx="1.5"/><rect x="6" y="17" width="20" height="9.5" rx="1.5"/><circle cx="9.5" cy="10.2" r="1" fill="white" stroke="none"/><circle cx="9.5" cy="21.7" r="1" fill="white" stroke="none"/><path d="M14 9h9"/><path d="M14 12h6"/><path d="M14 20.5h9"/><path d="M14 23.5h6"/></svg>')}`,
  // Firewall: staggered brick wall
  firewall: `data:image/svg+xml;utf8,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="white" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4.5" y="7.5" width="23" height="17" rx="1.5"/><path d="M4.5 12.8h23"/><path d="M4.5 18.2h23"/><path d="M13 7.5v5.3"/><path d="M19 12.8v5.4"/><path d="M13 18.2v5.3"/></svg>')}`,
  // Client: desktop workstation
  client: `data:image/svg+xml;utf8,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="white" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="6" width="22" height="14" rx="2"/><path d="M9.5 16.5l3.5-4 3 3 4-5.5 3 4.5" /><path d="M16 20v4.5"/><path d="M10.5 24.5h11"/></svg>')}`,
  // ARP-only host: broadcast probe — center dot with radiating arcs
  arp: `data:image/svg+xml;utf8,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="white" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="16" cy="16" r="1.6" fill="white" stroke="none"/><path d="M19.89 12.11a5.5 5.5 0 0 1 0 7.78"/><path d="M12.11 12.11a5.5 5.5 0 0 0 0 7.78"/><path d="M22.72 9.28a9.5 9.5 0 0 1 0 13.44"/><path d="M9.28 9.28a9.5 9.5 0 0 0 0 13.44"/></svg>')}`,
  // Unknown: question-mark badge
  unknown: `data:image/svg+xml;utf8,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="white" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="16" cy="16" r="12.5"/><path d="M12.7 12.9a3.4 3.4 0 0 1 6.6 1.1c0 2.2-3.3 2.6-3.3 4.6"/><line x1="16" y1="22.2" x2="16.01" y2="22.2"/></svg>')}`,
};

/** Traffic heat color: gray (quiet) -> blue (busy) -> amber (hot). */
function trafficHeat(t: number): string {
  if (t > 0.66) return "#f59e0b";
  if (t > 0.33) return "#3b82f6";
  return "#52525b";
}

/**
 * Hover tooltip snapshot (issue #49 M2 trust surface): the classification
 * fields the overlay renders, captured at mouseover in rendered (screen)
 * coordinates plus the guarded node data. Nulls mean "field absent" —
 * pre-#49 cached topologies and evidence-free ARP phantoms carry nulls.
 */
interface HoverTip {
  x: number;
  y: number;
  vendor: string | null;
  confidence: number | null;
  hostname: string | null;
  hostnameConfidence: number | null;
  hostnameSource: string | null;
}

/** Compact packet count: 1234 -> "1.2k". */
function fmtCount(n: number): string {
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

/**
 * Build Cytoscape stylesheet, theme-aware (light mode needs dark text/selection
 * colors). When trafficView is on, edges get heat colors + packet-count labels
 * and node labels gain their total packet count.
 */
function getStylesheet(
  theme: "dark" | "light",
  trafficView = false,
  maxWeight = 1,
) {
  const labelColor = theme === "light" ? "#3f3f46" : "#e4e4e7";
  const selectionColor = theme === "light" ? "#18181b" : "#ffffff";
  const edgeColor = theme === "light" ? "#a1a1aa" : "#52525b";
  // AI Graph Highlight accent — green reads as "AI is pointing here" in both themes.
  const highlightColor = theme === "light" ? "#16a34a" : "#4ade80";
  return [
    {
      selector: "node",
      style: {
        label: (ele: cytoscape.NodeSingular) => {
          const base = ele.data("label") as string;
          if (!trafficView) return base;
          const pkts = ele.data("totalPackets") as number | undefined;
          return pkts != null ? `${base}
${fmtCount(pkts)} pkts` : base;
        },
        "text-wrap": "wrap",
        "background-color": (ele: cytoscape.NodeSingular) =>
          NODE_COLORS[ele.data("type") as string] ?? NODE_COLORS.unknown,
        "background-image": (ele: cytoscape.NodeSingular) => {
          const type = ele.data("type") as string;
          return NODE_ICONS[type] ?? NODE_ICONS.unknown;
        },
        "background-fit": "cover",
        // Clip the icon to the node ellipse — without this the SVG corners
        // poke outside the circle
        "background-clip": "node",
        "border-width": 2,
        "border-color": (ele: cytoscape.NodeSingular) => {
          const color = NODE_COLORS[ele.data("type") as string] ?? NODE_COLORS.unknown;
          // Darken the border slightly
          return color;
        },
        color: labelColor,
        "text-valign": "bottom",
        "text-margin-y": 5,
        "font-size": "11px",
        width: (ele: cytoscape.NodeSingular) =>
          Math.max(32, Math.min(70, (ele.data("totalPackets") as number) / 10 + 20)),
        height: (ele: cytoscape.NodeSingular) =>
          Math.max(32, Math.min(70, (ele.data("totalPackets") as number) / 10 + 20)),
      },
    },
    {
      selector: "node:selected",
      style: {
        "border-width": 3,
        "border-color": selectionColor,
        "background-color": (ele: cytoscape.NodeSingular) =>
          NODE_COLORS[ele.data("type") as string] ?? NODE_COLORS.unknown,
      },
    },
    {
      selector: "edge",
      style: {
        // Constant line width (weight shows via heat color + labels, not
        // thickness) — Cytoscape scales arrow size with edge width, so a
        // variable width also grew the arrows.
        width: 4,
        "line-color": (ele: cytoscape.EdgeSingular) =>
          trafficView
            ? trafficHeat((ele.data("weight") as number) / Math.max(1, maxWeight))
            : edgeColor,
        "target-arrow-color": (ele: cytoscape.EdgeSingular) =>
          trafficView
            ? trafficHeat((ele.data("weight") as number) / Math.max(1, maxWeight))
            : edgeColor,
        "target-arrow-shape": "triangle",
        "arrow-scale": 0.8,
        "curve-style": "bezier",
        opacity: trafficView ? 0.9 : 0.7,
        // Traffic labels: packet counts on edges worth mentioning
        // (>= 12% of the busiest edge, or every edge when the graph is small)
        label: (ele: cytoscape.EdgeSingular) => {
          if (!trafficView) return "";
          const w = ele.data("weight") as number;
          return w >= Math.max(2, maxWeight * 0.12) ? `${fmtCount(w)} pkts` : "";
        },
        "text-rotation": "autorotate",
        "font-size": "9px",
        color: "#e4e4e7",
        "text-background-color": "#18181b",
        "text-background-opacity": 0.75,
        "text-background-padding": 2,
        "text-background-shape": "roundrectangle",
      },
    },
    {
      selector: "edge:selected",
      style: {
        "line-color": selectionColor,
        "target-arrow-color": selectionColor,
        width: 5,
        opacity: 1,
      },
    },
    // AI Graph Highlight (greenfield styling layer — classes only, never
    // prunes, never touches selection). Placed LAST so it wins over the
    // base/traffic-weights styles at equal specificity. Theme-driven palette.
    {
      selector: "node.ai-highlight",
      style: {
        "border-width": 4,
        "border-color": highlightColor,
      },
    },
    {
      selector: "edge.ai-highlight-edge",
      style: {
        "line-color": highlightColor,
        "target-arrow-color": highlightColor,
        width: 5,
        opacity: 1,
      },
    },
    // Stream focus (yellow marker layer — classes only). Placed LAST so it
    // wins over the base/traffic-weights styles at equal specificity. Static
    // amber border/line: no pulse, no animation, no edge width override
    // (width stays whatever the base edge style gives).
    {
      selector: "node.stream-focus",
      style: {
        "border-width": 4,
        "border-color": "#f59e0b",
      },
    },
    {
      selector: "edge.stream-focus-edge",
      style: {
        "line-color": "#f59e0b",
        "target-arrow-color": "#f59e0b",
      },
    },
  ];
}

/**
 * Map element definitions for Cytoscape.
 */
function toCyElements(
  elements: NetworkGraphProps["elements"],
): cytoscape.ElementDefinition[] {
  return [...elements.nodes, ...elements.edges];
}

/**
 * Push nodes out of the bounding box of `root` (the just-dragged node),
 * then cascade so newly-displaced nodes don't land on top of others.
 * Axis-aligned: each push moves a node along the smaller-penetration axis
 * until the boxes just touch. The dragged node itself is never moved —
 * the user placed it where they wanted it.
 */
function resolveOverlaps(root: cytoscape.NodeSingular, cy: cytoscape.Core) {
  const processed = new Set<string>([root.id()]);
  // Accumulated shifts (target positions) — the animations are visual only;
  // the cascade math must use the FINAL positions, not mid-animation ones.
  const shifts = new Map<string, { x: number; y: number }>();
  const queue: cytoscape.NodeSingular[] = [root];
  let guard = 0;

  while (queue.length && guard++ < 60) {
    const current = queue.shift() as cytoscape.NodeSingular;
    const curShift = shifts.get(current.id()) ?? { x: 0, y: 0 };
    const a = current.boundingBox({ includeLabels: false, includeOverlays: false });
    a.x1 += curShift.x;
    a.y1 += curShift.y;

    cy.nodes().forEach((other) => {
      if (processed.has(other.id())) return;
      const otherShift = shifts.get(other.id()) ?? { x: 0, y: 0 };
      const b = other.boundingBox({ includeLabels: false, includeOverlays: false });
      b.x1 += otherShift.x;
      b.y1 += otherShift.y;

      const dx = b.x1 + b.w / 2 - (a.x1 + a.w / 2);
      const dy = b.y1 + b.h / 2 - (a.y1 + a.h / 2);
      // Penetration depth on each axis (negative = no overlap)
      const overlapX = (a.w + b.w) / 2 - Math.abs(dx);
      const overlapY = (a.h + b.h) / 2 - Math.abs(dy);
      if (overlapX <= 0 || overlapY <= 0) return;

      // Push the other node out along the axis of least penetration —
      // animated so it visibly "escapes" instead of teleporting
      const pos = other.position();
      const shift =
        overlapX < overlapY
          ? { x: dx >= 0 ? overlapX : -overlapX, y: 0 }
          : { x: 0, y: dy >= 0 ? overlapY : -overlapY };
      const target = { x: pos.x + shift.x, y: pos.y + shift.y };
      other
        .stop()
        .animate({ position: target }, { duration: 250, easing: "ease-out" });

      processed.add(other.id());
      shifts.set(other.id(), { x: otherShift.x + shift.x, y: otherShift.y + shift.y });
      queue.push(other); // its new spot may now overlap something else
    });
  }
}

/** Register layout extensions. */
cytoscape.use(dagre);
cytoscape.use(fcose);

/** Context-strip descriptions — shown at the top of the graph when a layout is selected. */
export const LAYOUT_INFO: Record<string, { title: string; desc: string }> = {
  fcose: {
    title: "Force",
    desc: "physics-based — connected nodes attract, all nodes repel; traffic clusters form naturally",
  },
  dagre: {
    title: "Dagre",
    desc: "hierarchical top-down — best for spotting flow direction between hosts",
  },
};

/** Get layout options for the given algorithm.
 *
 * Collision-aware spacing throughout: nodes vary 32–70px (traffic-sized), so
 * every layout gets explicit separation + avoid-overlap + auto-fit padding —
 * otherwise nodes stack on top of each other, especially on dense captures.
 *
 * fcose (force-directed) replaced the stock cose: cose's overlap resolution
 * is weak and nodes visibly stack; fcose has proper separation constraints.
 */
function getLayoutOptions(layoutName: string): cytoscape.LayoutOptions {
  const base = {
    animate: true,
    animationDuration: 500,
    // Auto-fit after layout with generous padding — uses the full viewport
    // instead of clustering everything in the middle.
    fit: true,
    padding: 40,
  };

  switch (layoutName) {
    case "dagre":
      // nodeSep/rankSep: horizontal + vertical gaps between nodes/ranks
      return {
        ...base,
        name: "dagre",
        nodeSep: 60,
        edgeSep: 20,
        rankSep: 90,
      } as unknown as cytoscape.LayoutOptions;
    case "fcose":
    default:
      return {
        ...base,
        name: "fcose",
        // "proof" = most iterations, best-quality layout
        quality: "proof",
        randomize: true,
        // nodeSeparation: minimum distance constraint between any two nodes
        nodeSeparation: 110,
        // nodeRepulsion: force pushing overlapping nodes apart
        nodeRepulsion: 8000,
        idealEdgeLength: 150,
      } as unknown as cytoscape.LayoutOptions;
  }
}

/**
 * Renders the interactive network graph using Cytoscape.js.
 * Handles node/edge selection, layout changes, and resize.
 */
export function NetworkGraph({ topology, elements }: NetworkGraphProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const cyRef = useRef<Core | null>(null);

  const graphLayout = useUiStore((s) => s.graphLayout);
  const setSelectedNode = useUiStore((s) => s.setSelectedNode);
  const setSelectedEdge = useUiStore((s) => s.setSelectedEdge);
  const theme = useUiStore((s) => s.theme);
  const trafficView = useUiStore((s) => s.trafficView);
  const aiHighlight = useUiStore((s) => s.aiHighlight);
  const streamFocus = useUiStore((s) => s.streamFocus);
  const { t } = useI18n();

  // Hover tooltip (issue #49 M2): shows only when the node carries vendor or
  // hostname data — ARP phantoms with zero evidence stay silent, consistent
  // with the legend explaining them. 300ms hover delay avoids popping on
  // every mouse crossing of a dense graph.
  const [hoverTip, setHoverTip] = useState<HoverTip | null>(null);
  const hoverTimerRef = useRef<number | null>(null);

  /** Cancel a pending tooltip and hide the visible one. */
  const clearHoverTip = useCallback(() => {
    if (hoverTimerRef.current != null) {
      window.clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = null;
    }
    setHoverTip(null);
  }, []);

  /** Schedule a tooltip 300ms out; re-hovering replaces the pending one. */
  const scheduleHoverTip = useCallback(
    (tip: HoverTip) => {
      if (hoverTimerRef.current != null) window.clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = window.setTimeout(() => setHoverTip(tip), 300);
    },
    [],
  );

  /** Compact "(conf X)" helper shared by both tooltip lines (null = omitted). */
  const confPart = (value: number | null | undefined): string | null =>
    value == null ? null : `${t("nodeConfWord")} ${formatConf(value)}`;

  // Busiest edge in the current set — drives the heat color scale
  const maxWeight = useMemo(
    () =>
      Math.max(
        1,
        ...elements.edges.map((e) => (e.data.weight as number) ?? 0),
      ),
    [elements.edges],
  );

  // AI Graph Highlight targets, validated against the FULL topology: unknown
  // node ids are silently skipped, edge pairs are matched by the direction-
  // normalized "min-max" id (dropped when no such edge exists). Targets
  // currently pruned out of the filtered view are silent no-ops.
  const aiHighlightIds = useMemo(() => {
    if (!aiHighlight) return null;
    const nodeIds = new Set(topology.elements.nodes.map((n) => n.data.id));
    const edgeIds = new Set(topology.elements.edges.map((e) => e.data.id));
    const nodes = new Set(aiHighlight.nodes.filter((id) => nodeIds.has(id)));
    const edges = new Set(
      aiHighlight.edges
        .map(([a, b]) => (a <= b ? `${a}-${b}` : `${b}-${a}`))
        .filter((id) => edgeIds.has(id)),
    );
    return { nodes, edges };
  }, [aiHighlight, topology]);

  /** Toggle the ai-highlight classes to match the validated target set. */
  const applyAiHighlight = useCallback(
    (cy: Core) => {
      cy.elements().removeClass("ai-highlight ai-highlight-edge");
      if (!aiHighlightIds) return;
      cy.nodes().forEach((n) => {
        if (aiHighlightIds.nodes.has(n.id())) n.addClass("ai-highlight");
      });
      cy.edges().forEach((e) => {
        if (aiHighlightIds.edges.has(e.id())) e.addClass("ai-highlight-edge");
      });
    },
    [aiHighlightIds],
  );

  // Dedicated highlight styling effect — classes only: never adds/removes
  // elements, never touches selection. Re-runs when the highlight changes
  // and after the visible element set changes (filters).
  const applyAiHighlightRef = useRef(applyAiHighlight);
  useEffect(() => {
    applyAiHighlightRef.current = applyAiHighlight;
    const cy = cyRef.current;
    if (!cy) return;
    applyAiHighlight(cy);
  }, [applyAiHighlight, elements]);

  // Stream focus targets, validated against the FULL topology (same rules as
  // the AI highlight): the source node must exist, the edge is matched by the
  // direction-normalized "min-max" id. A missing edge is a silent skip — the
  // node marker still renders.
  const streamFocusIds = useMemo(() => {
    if (!streamFocus) return null;
    const nodeIds = new Set(topology.elements.nodes.map((n) => n.data.id));
    if (!nodeIds.has(streamFocus.srcIp)) return null;
    const edgeIds = new Set(topology.elements.edges.map((e) => e.data.id));
    const { srcIp, dstIp } = streamFocus;
    const edgeId = srcIp <= dstIp ? `${srcIp}-${dstIp}` : `${dstIp}-${srcIp}`;
    return { node: srcIp, edge: edgeIds.has(edgeId) ? edgeId : null };
  }, [streamFocus, topology]);

  /** Toggle the stream-focus classes to match the validated target set. */
  const applyStreamFocus = useCallback(
    (cy: Core) => {
      cy.elements().removeClass("stream-focus stream-focus-edge");
      if (!streamFocusIds) return;
      cy.nodes().forEach((n) => {
        if (n.id() === streamFocusIds.node) n.addClass("stream-focus");
      });
      if (streamFocusIds.edge) {
        cy.edges().forEach((e) => {
          if (e.id() === streamFocusIds.edge) e.addClass("stream-focus-edge");
        });
      }
    },
    [streamFocusIds],
  );

  // Dedicated stream-focus styling effect — classes only, mirroring the
  // AI-highlight re-application points (focus change, filter re-add, remount).
  const applyStreamFocusRef = useRef(applyStreamFocus);
  useEffect(() => {
    applyStreamFocusRef.current = applyStreamFocus;
    const cy = cyRef.current;
    if (!cy) return;
    applyStreamFocus(cy);
  }, [applyStreamFocus, elements]);

  // Camera guard: center on the focus node only when the focus object is NEW
  // (or after the graph was re-initialized) — not on every filter re-apply.
  const lastFocusCameraRef = useRef<{ focus: NonNullable<typeof streamFocus> } | null>(null);

  /** Animated center on the focus node — never zooms out (min zoom 1.2). */
  const animateFocusCamera = useCallback((cy: Core, focus: NonNullable<typeof streamFocus>) => {
    const target = cy.getElementById(focus.srcIp);
    if (target.empty()) return;
    cy.animate(
      { center: { eles: target }, zoom: Math.max(cy.zoom(), 1.2) },
      { duration: 500 },
    );
  }, []);

  // Camera effect — runs on focus change and after the visible element set
  // changes; the guard ref keeps it to one animation per focus object.
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    if (!streamFocus) {
      lastFocusCameraRef.current = null;
      return;
    }
    if (lastFocusCameraRef.current?.focus === streamFocus) return;
    lastFocusCameraRef.current = { focus: streamFocus };
    animateFocusCamera(cy, streamFocus);
  }, [streamFocus, elements, animateFocusCamera]);

  // Initialize Cytoscape
  useEffect(() => {
    if (!containerRef.current) return;

    const cy = cytoscape({
      container: containerRef.current,
      elements: toCyElements(elements),
      style: getStylesheet(theme) as unknown as cytoscape.StylesheetCSS[],
      layout: getLayoutOptions(graphLayout),
      minZoom: 0.2,
      maxZoom: 5,
      // Wheel/pinch zoom is driven by our own smoothed handler below —
      // cytoscape's built-in one jumps per wheel tick and anchors at the
      // cursor, which made zooming out drift the graph toward the corner.
      userZoomingEnabled: false,
    });

    cyRef.current = cy;
    // Re-apply an active AI Graph Highlight / stream focus after a remount
    // (the dedicated effects run before init on mount — cyRef is still null
    // there). A remount also re-arms the focus camera guard.
    applyAiHighlightRef.current(cy);
    applyStreamFocusRef.current(cy);
    // A remount re-arms the focus camera: an active focus animates again.
    const remountFocus = useUiStore.getState().streamFocus;
    if (remountFocus) {
      lastFocusCameraRef.current = { focus: remountFocus };
      animateFocusCamera(cy, remountFocus);
    } else {
      lastFocusCameraRef.current = null;
    }

    // Node click
    cy.on("tap", "node", (evt: EventObject) => {
      const nodeId = evt.target.data("id") as string;
      setSelectedNode(nodeId);
      // Tapping a node other than the focus source clears the stream focus.
      const focus = useUiStore.getState().streamFocus;
      if (focus && nodeId !== focus.srcIp) {
        useUiStore.getState().setStreamFocus(null);
      }
    });

    // Edge click
    cy.on("tap", "edge", (evt: EventObject) => {
      const edgeId = evt.target.data("id") as string;
      setSelectedEdge(edgeId);
      // Tapping an edge other than the focus edge clears the stream focus.
      const focus = useUiStore.getState().streamFocus;
      if (focus) {
        const { srcIp, dstIp } = focus;
        const focusEdgeId = srcIp <= dstIp ? `${srcIp}-${dstIp}` : `${dstIp}-${srcIp}`;
        if (edgeId !== focusEdgeId) {
          useUiStore.getState().setStreamFocus(null);
        }
      }
    });

    // Background click — deselect
    cy.on("tap", (evt: EventObject) => {
      if (evt.target === cy) {
        setSelectedNode(null);
        setSelectedEdge(null);
        clearHoverTip();
      }
    });

    // Node hover tooltip (issue #49 M2): only nodes carrying vendor or
    // hostname evidence get one. Guards keep pre-#49 cached topologies
    // (absent/null fields) silent.
    cy.on("mouseover", "node", (evt: EventObject) => {
      const d = evt.target.data() as Partial<NetworkNode>;
      const vendor = d.vendor ?? null;
      const hostname = d.hostname ?? null;
      if (!vendor && !hostname) return;
      const evidence = d.hostnameEvidence ?? [];
      // hostname is the backend's best candidate — the trail is ranked
      // best-first, so the matching entry carries its source.
      const best =
        evidence.find((e) => hostname != null && e.name === hostname) ??
        evidence[0] ??
        null;
      const bb = evt.target.renderedBoundingBox({
        includeLabels: false,
        includeOverlays: false,
      });
      scheduleHoverTip({
        x: (bb.x1 + bb.x2) / 2,
        y: bb.y1,
        vendor,
        confidence: typeof d.confidence === "number" ? d.confidence : null,
        hostname,
        hostnameConfidence:
          typeof d.hostnameConfidence === "number" ? d.hostnameConfidence : null,
        hostnameSource: best?.source ?? null,
      });
    });
    cy.on("mouseout", "node", clearHoverTip);
    // Pan/zoom, grabbing or dragging a node leaves the tip anchored at a
    // stale point — hide it; it returns on the next hover.
    cy.on("pan zoom", clearHoverTip);
    cy.on("drag grab", "node", clearHoverTip);

    // Drag collision resolution: when a node is dropped ("free"), push any
    // nodes it would overlap away — the dragged node keeps its drop position.
    cy.on("free", "node", (evt: EventObject) => {
      resolveOverlaps(evt.target as cytoscape.NodeSingular, cy);
    });

    return () => {
      clearHoverTip();
      cy.destroy();
      cyRef.current = null;
    };
    // Only re-create when topology changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [topology.sessionId]);

  // Update elements when filters change.
  // Guards so switching filter MODES or typing doesn't re-layout the graph:
  // 1) skip entirely when the visible node/edge ID set is unchanged (a mode
  //    toggle commits a new filters object but often filters nothing new)
  // 2) debounce actual changes — typing bursts settle into ONE re-layout
  // Layout-algorithm switches are handled separately below (same ID set!).
  const lastLayoutRef = useRef(graphLayout);
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;

    const newIds = new Set(
      [...elements.nodes, ...elements.edges].map((e) => e.data.id as string),
    );
    const currentIds = new Set(cy.elements().map((e) => e.id()));
    const unchanged =
      newIds.size === currentIds.size &&
      [...newIds].every((id) => currentIds.has(id));
    if (unchanged) return;

    const timer = setTimeout(() => {
      // Replaced elements may include the hovered node — drop the tip first.
      clearHoverTip();
      cy.elements().remove();
      cy.add(toCyElements(elements));
      // Fresh elements carry no classes — re-apply the AI Graph Highlight
      // and the stream focus (via the refs: always the latest targets, even
      // if either changed during the debounce window).
      applyAiHighlightRef.current(cy);
      applyStreamFocusRef.current(cy);
      cy.layout(getLayoutOptions(graphLayout)).run();
      lastLayoutRef.current = graphLayout;
    }, 400);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [elements]);

  // Layout-algorithm switch: re-run the layout on the EXISTING elements.
  // Separate effect — the ID set doesn't change when switching cose↔dagre↔
  // (the removed grid/circle layouts never change the element set either).
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    if (lastLayoutRef.current === graphLayout) return;
    lastLayoutRef.current = graphLayout;
    // The layout animates to new positions — a visible tooltip would pin at
    // stale renderedBoundingBox coords until the animation settles.
    clearHoverTip();
    cy.layout(getLayoutOptions(graphLayout)).run();
  }, [graphLayout]);

  // Re-apply stylesheet on theme change, traffic-view toggle, or weight change
  useEffect(() => {
    cyRef.current
      ?.style(
        getStylesheet(theme, trafficView, maxWeight) as unknown as cytoscape.StylesheetCSS[],
      )
      .update();
  }, [theme, trafficView, maxWeight]);

  // Handle resize
  useEffect(() => {
    const handleResize = () => {
      cyRef.current?.resize();
    };
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, []);

  // Zoom controls (exposed via callbacks for GraphControls)
  // ── Smooth center-anchored zoom ─────────────────────────────
  // Each step eases the zoom level over ~120ms (rAF); consecutive wheel
  // ticks chain into one fluid movement. Zooming is anchored at the
  // VIEWPORT CENTER so zooming out keeps the graph centered instead of
  // drifting toward the corner (the original user complaint).
  const zoomRafRef = useRef<number | null>(null);

  const smoothZoomTo = useCallback(
    (
      targetLevel: number,
      duration = 120,
      anchor?: { x: number; y: number },
    ) => {
    const cy = cyRef.current;
    if (!cy) return;
    const clamped = Math.max(0.2, Math.min(5, targetLevel));
    const start = cy.zoom();
    if (Math.abs(clamped - start) < 0.001) return;
    // Anchor defaults to the viewport center; wheel zoom passes the cursor —
    // zooming toward/away from the mouse is the more interactive feel.
    const center = anchor ?? { x: cy.width() / 2, y: cy.height() / 2 };
    const startTime = performance.now();
    if (zoomRafRef.current != null) cancelAnimationFrame(zoomRafRef.current);
    const step = (now: number) => {
      const t = Math.min(1, (now - startTime) / duration);
      const eased = 1 - Math.pow(1 - t, 3); // ease-out cubic
      cyRef.current?.zoom({ level: start + (clamped - start) * eased, renderedPosition: center });
      if (t < 1) zoomRafRef.current = requestAnimationFrame(step);
      else zoomRafRef.current = null;
    };
    zoomRafRef.current = requestAnimationFrame(step);
    },
    [],
  );

  const handleZoomIn = useCallback(() => smoothZoomTo(cyRef.current!.zoom() * 1.3, 200), [smoothZoomTo]);

  const handleZoomOut = useCallback(() => smoothZoomTo(cyRef.current!.zoom() / 1.3, 200), [smoothZoomTo]);

  // Wheel handler — gentle per-tick factor, works for wheel + trackpad pinch
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const cy = cyRef.current;
      if (!cy) return;
      const factor = Math.pow(1.0015, -e.deltaY);
      // Anchor where the mouse is — zoom toward/away from the cursor
      const rect = el.getBoundingClientRect();
      const anchor = { x: e.clientX - rect.left, y: e.clientY - rect.top };
      smoothZoomTo(cy.zoom() * factor, 120, anchor);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      el.removeEventListener("wheel", onWheel);
      if (zoomRafRef.current != null) cancelAnimationFrame(zoomRafRef.current);
    };
  }, [smoothZoomTo]);

  const handleFit = useCallback(() => {
    cyRef.current?.fit(undefined, 50);
  }, []);

  return (
    <div className="relative w-full h-full">
      <div ref={containerRef} className="w-full h-full" />
      {/* Hover tooltip (issue #49 M2) — pinned just above the node, screen */}
      {/* coords from renderedBoundingBox, never intercepts pointer events */}
      {hoverTip && (
        <div
          className="pointer-events-none absolute z-40 max-w-56
                     bg-zinc-800/95 border border-zinc-700 rounded px-2.5 py-1.5
                     shadow-lg text-[11px] leading-snug text-left"
          style={{
            left: hoverTip.x,
            top: hoverTip.y,
            transform: "translate(-50%, calc(-100% - 6px))",
          }}
        >
          {hoverTip.vendor != null && (
            <p className="font-medium text-zinc-200">
              {t("nodeTipVendorDevice").replace(
                "{vendor}",
                formatVendor(hoverTip.vendor),
              )}
              {confPart(hoverTip.confidence) &&
                ` (${confPart(hoverTip.confidence)})`}
            </p>
          )}
          {hoverTip.hostname != null && (
            <p className="break-all">
              {t("nodeTipKnownAs")}{" "}
              <span className="font-mono">{hoverTip.hostname}</span>
              {hoverTip.hostnameSource &&
                ` (${hostnameSourceFamily(hoverTip.hostnameSource, t)}${
                  confPart(hoverTip.hostnameConfidence)
                    ? `, ${confPart(hoverTip.hostnameConfidence)}`
                    : ""
                })`}
            </p>
          )}
        </div>
      )}
      {/* Zoom/Fit buttons overlay — anchored bottom-left so right panels never cover them */}
      <div className="absolute bottom-3 left-3 flex flex-col gap-1">
        <button
          onClick={handleZoomIn}
          className="bg-zinc-800 hover:bg-zinc-700 text-zinc-300 w-8 h-8 rounded text-sm font-bold border border-zinc-700 transition-colors active:scale-90"
          title="Zoom in"
        >
          +
        </button>
        <button
          onClick={handleZoomOut}
          className="bg-zinc-800 hover:bg-zinc-700 text-zinc-300 w-8 h-8 rounded text-sm font-bold border border-zinc-700 transition-colors active:scale-90"
          title="Zoom out"
        >
          &minus;
        </button>
        <button
          onClick={handleFit}
          className="bg-zinc-800 hover:bg-zinc-700 text-zinc-300 w-8 h-8 rounded text-xs border border-zinc-700 transition-colors active:scale-90"
          title="Fit to screen"
        >
          ⊞
        </button>
      </div>
    </div>
  );
}
