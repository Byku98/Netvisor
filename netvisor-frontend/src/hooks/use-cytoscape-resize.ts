import { useEffect, type RefObject } from "react";

/** Minimal Cytoscape surface needed to keep the canvas sized to its container. */
interface ResizableGraph {
  resize(): void;
}

/**
 * Keep a Cytoscape canvas matched to its container's size.
 *
 * Observes the container with a ResizeObserver and coalesces bursts of size
 * changes into one rAF-debounced `cy.resize()` call. This covers container
 * size changes that a window resize listener misses (sidebar open/close,
 * sidebar drag-resize, initial mount). Falls back to a window `resize`
 * listener only when ResizeObserver is unavailable.
 *
 * Resize is size-only: the current pan/zoom viewport is preserved, so a
 * container resize never fights the user's navigation. Re-fitting stays an
 * explicit action (the Fit button or a new layout run).
 */
export function useCytoscapeResize(
  containerRef: RefObject<HTMLElement | null>,
  cyRef: RefObject<ResizableGraph | null>,
): void {
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    let frame: number | null = null;
    let disposed = false;

    const schedule = () => {
      if (disposed || frame != null) return;
      frame = requestAnimationFrame(() => {
        frame = null;
        if (disposed) return;
        cyRef.current?.resize();
      });
    };

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(schedule);
      observer.observe(container);
    } else {
      window.addEventListener("resize", schedule);
    }

    return () => {
      disposed = true;
      if (frame != null) cancelAnimationFrame(frame);
      if (observer) observer.disconnect();
      else window.removeEventListener("resize", schedule);
    };
  }, [containerRef, cyRef]);
}
