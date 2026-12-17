import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// Explicit DOM cleanup between tests; Vitest globals are disabled, so
// Testing Library's automatic afterEach hook is not registered.
afterEach(() => {
  cleanup();
});
