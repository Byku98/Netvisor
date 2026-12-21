import { describe, expect, it } from "vitest";
import { droppedIntentLabel } from "@/components/ai/InsightsCard";

describe("droppedIntentLabel", () => {
  it("returns string intents as-is", () => {
    expect(droppedIntentLabel("bad intent")).toBe("bad intent");
  });

  it("serializes object intents instead of [object Object]", () => {
    expect(droppedIntentLabel({ type: "port", value: "99999" })).toBe(
      '{"type":"port","value":"99999"}',
    );
  });

  it("falls back for non-serializable bare values", () => {
    expect(droppedIntentLabel(42)).toBe("42");
    expect(droppedIntentLabel(undefined)).toBe("undefined");
  });
});
