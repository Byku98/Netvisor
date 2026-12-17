/**
 * Shared slide-in panel plumbing — markdown rendering, the one-click Apply
 * card and the resize/width plumbing live as shared modules so the chat
 * panel and the one-click analysis panel stay visually identical.
 *
 * This module carries the duplicated panel mechanics: width bounds,
 * compact token formatting and the drag-to-resize behavior (drag the left
 * handle; clamped to the shared bounds).
 */
import { useCallback, useEffect, useRef, useState } from "react";

/** Panel width bounds (px). */
export const PANEL_MIN = 280;
export const PANEL_MAX = 640;
export const PANEL_DEFAULT = 380;

/** Format a token count compactly: 1234 → "1.2k". */
export function formatTokens(n: number): string {
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

/** Drag-to-resize plumbing shared by the AI slide-in panels. */
export function usePanelResize(): { width: number; startResize: (e: React.PointerEvent) => void } {
  const [width, setWidth] = useState(PANEL_DEFAULT);
  const resizing = useRef(false);

  const startResize = useCallback((e: React.PointerEvent) => {
    e.preventDefault();
    resizing.current = true;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  }, []);

  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      if (!resizing.current) return;
      setWidth(Math.min(PANEL_MAX, Math.max(PANEL_MIN, window.innerWidth - e.clientX)));
    };
    const onUp = () => {
      if (!resizing.current) return;
      resizing.current = false;
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
  }, []);

  return { width, startResize };
}