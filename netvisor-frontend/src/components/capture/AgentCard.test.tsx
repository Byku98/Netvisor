import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import {
  AgentCard,
  EMPTY_HOST_SELECTION,
} from "@/components/capture/AgentCard";
import { useI18n } from "@/i18n";
import type { CaptureAgentOut } from "@/types/capture.types";

function makeAgent(overrides: Partial<CaptureAgentOut>): CaptureAgentOut {
  return { cn: "agent-1", status: "offline", ...overrides };
}

function renderCard(agent: CaptureAgentOut) {
  return render(
    <AgentCard
      agent={agent}
      selection={EMPTY_HOST_SELECTION}
      included={false}
      onIncludedChange={vi.fn()}
      onChange={vi.fn()}
    />,
  );
}

describe("AgentCard status hint", () => {
  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
  });

  it("shows an idle last-seen hint for an offline agent with last_seen_at", () => {
    const threeMinutesAgo = new Date(Date.now() - 3 * 60_000 - 5_000).toISOString();
    renderCard(makeAgent({ status: "offline", last_seen_at: threeMinutesAgo }));

    expect(screen.getByText("Idle — last seen 3m ago")).toBeInTheDocument();
    expect(screen.queryByText("Offline")).not.toBeInTheDocument();
  });

  it("falls back to the flat Offline label without a usable last_seen_at", () => {
    const { unmount } = renderCard(
      makeAgent({ status: "offline", last_seen_at: null }),
    );
    expect(screen.getByText("Offline")).toBeInTheDocument();
    unmount();

    renderCard(makeAgent({ status: "offline", last_seen_at: "not-a-timestamp" }));
    expect(screen.getByText("Offline")).toBeInTheDocument();
  });

  it("keeps online and unknown rendering unchanged", () => {
    const threeMinutesAgo = new Date(Date.now() - 3 * 60_000 - 5_000).toISOString();
    const { unmount } = renderCard(
      makeAgent({ status: "online", last_seen_at: threeMinutesAgo }),
    );
    expect(screen.getByText("Online")).toBeInTheDocument();
    unmount();

    renderCard(makeAgent({ status: "unknown", last_seen_at: threeMinutesAgo }));
    expect(screen.getByText("Never connected")).toBeInTheDocument();
  });

  it("renders a localized last-seen hint in Polish", () => {
    useI18n.setState({ lang: "pl" });
    const threeMinutesAgo = new Date(Date.now() - 3 * 60_000 - 5_000).toISOString();
    renderCard(makeAgent({ status: "offline", last_seen_at: threeMinutesAgo }));

    expect(
      screen.getByText("Bezczynny — ostatnio widziany 3 min temu"),
    ).toBeInTheDocument();
  });

  it("uses the singular day wording for a one-day-old last_seen_at", () => {
    const dayAgo = new Date(Date.now() - 24 * 3600_000 - 5_000).toISOString();
    renderCard(makeAgent({ status: "offline", last_seen_at: dayAgo }));
    expect(screen.getByText("Idle — last seen 1 day ago")).toBeInTheDocument();
  });

  it("shows the localized datetime as the title tooltip", () => {
    const ts = new Date(Date.now() - 3 * 60_000 - 5_000).toISOString();
    renderCard(makeAgent({ status: "offline", last_seen_at: ts }));
    const hint = screen.getByText("Idle — last seen 3m ago");
    expect(hint.parentElement).toHaveAttribute("title", new Date(ts).toLocaleString());
  });
});

describe("AgentCard display hostname", () => {
  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
  });

  it("prefers display_hostname over the cert CN", () => {
    renderCard(makeAgent({ cn: "agent-1", display_hostname: "worker-01.lab" }));
    expect(screen.getByText("worker-01.lab")).toBeInTheDocument();
    // The cert CN stays visible as the secondary line.
    expect(screen.getByText("agent-1")).toBeInTheDocument();
  });

  it("falls back to the cert CN when display_hostname is missing or blank", () => {
    const { unmount } = renderCard(
      makeAgent({ cn: "agent-1", display_hostname: null }),
    );
    expect(screen.getAllByText("agent-1")).toHaveLength(2);
    unmount();

    renderCard(makeAgent({ cn: "agent-1", display_hostname: "   " }));
    expect(screen.getAllByText("agent-1")).toHaveLength(2);
  });
});
