import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { renderHook } from "@testing-library/react";
import { useRef } from "react";
import { useCytoscapeResize } from "@/hooks/use-cytoscape-resize";

class FakeResizeObserver {
  static instances: FakeResizeObserver[] = [];
  callback: ResizeObserverCallback;
  observe = vi.fn();
  unobserve = vi.fn();
  disconnect = vi.fn();

  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
    FakeResizeObserver.instances.push(this);
  }

  trigger() {
    this.callback([], this as unknown as ResizeObserver);
  }
}

describe("useCytoscapeResize", () => {
  let frames: Map<number, FrameRequestCallback>;
  let nextFrameId: number;
  let resize: Mock<() => void>;

  const flushFrame = () => {
    const pending = [...frames.values()];
    frames.clear();
    pending.forEach((cb) => cb(0));
  };

  beforeEach(() => {
    FakeResizeObserver.instances = [];
    frames = new Map();
    nextFrameId = 1;
    resize = vi.fn<() => void>();
    vi.stubGlobal("ResizeObserver", FakeResizeObserver);
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      const id = nextFrameId++;
      frames.set(id, cb);
      return id;
    });
    vi.stubGlobal("cancelAnimationFrame", (id: number) => {
      frames.delete(id);
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("observes the container and rAF-debounces resize calls", () => {
    const { unmount } = renderHook(() => {
      const containerRef = useRef<HTMLDivElement | null>(document.createElement("div"));
      const cyRef = useRef<{ resize(): void } | null>(null);
      cyRef.current = { resize };
      useCytoscapeResize(containerRef, cyRef);
    });

    expect(FakeResizeObserver.instances).toHaveLength(1);
    const observer = FakeResizeObserver.instances[0];
    expect(observer.observe).toHaveBeenCalledTimes(1);

    // Burst of container size changes coalesces into a single frame.
    observer.trigger();
    observer.trigger();
    observer.trigger();
    expect(resize).not.toHaveBeenCalled();
    expect(frames.size).toBe(1);

    flushFrame();
    expect(resize).toHaveBeenCalledTimes(1);

    // A later change schedules a new frame.
    observer.trigger();
    flushFrame();
    expect(resize).toHaveBeenCalledTimes(2);

    unmount();
    expect(observer.disconnect).toHaveBeenCalledTimes(1);
  });

  it("does not call resize after unmount", () => {
    const { unmount } = renderHook(() => {
      const containerRef = useRef<HTMLDivElement | null>(document.createElement("div"));
      const cyRef = useRef<{ resize(): void } | null>(null);
      cyRef.current = { resize };
      useCytoscapeResize(containerRef, cyRef);
    });

    const observer = FakeResizeObserver.instances[0];
    observer.trigger();
    unmount();
    expect(frames.size).toBe(0);
    flushFrame();
    expect(resize).not.toHaveBeenCalled();
  });

  it("is a no-op while the cytoscape instance is not initialized", () => {
    renderHook(() => {
      const containerRef = useRef<HTMLDivElement | null>(document.createElement("div"));
      const cyRef = useRef<{ resize(): void } | null>(null);
      useCytoscapeResize(containerRef, cyRef);
    });

    const observer = FakeResizeObserver.instances[0];
    observer.trigger();
    expect(() => flushFrame()).not.toThrow();
  });

  it("falls back to the window resize listener without ResizeObserver", () => {
    vi.stubGlobal("ResizeObserver", undefined);
    const { unmount } = renderHook(() => {
      const containerRef = useRef<HTMLDivElement | null>(document.createElement("div"));
      const cyRef = useRef<{ resize(): void } | null>(null);
      cyRef.current = { resize };
      useCytoscapeResize(containerRef, cyRef);
    });

    window.dispatchEvent(new Event("resize"));
    flushFrame();
    expect(resize).toHaveBeenCalledTimes(1);

    unmount();
    window.dispatchEvent(new Event("resize"));
    flushFrame();
    expect(resize).toHaveBeenCalledTimes(1);
  });
});
