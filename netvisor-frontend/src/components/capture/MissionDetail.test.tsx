import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MissionDetail } from "@/components/capture/MissionDetail";
import { useI18n } from "@/i18n";
import type { MissionOut, MissionTaskOut } from "@/types/capture.types";

vi.mock("@/api/mission-stream", () => ({
  createMissionStream: vi.fn(() => ({
    addEventListener: vi.fn(),
    close: vi.fn(),
    readyState: 0,
  })),
}));

function makeTask(overrides: Partial<MissionTaskOut> = {}): MissionTaskOut {
  return {
    id: 1,
    agent_cn: "agent-1",
    state: "completed",
    filter_json: { proto: "any", capture_all: true },
    interfaces: ["eth0"],
    detail: { packets: 100, bytes: 1024 },
    ...overrides,
  };
}

function makeMission(overrides: Partial<MissionOut> = {}): MissionOut {
  return {
    id: "mission-12345678",
    reason: "Office capture",
    state: "completed",
    created_at: "2026-12-21T10:00:00Z",
    started_at: "2026-12-21T10:00:10Z",
    ended_at: "2026-12-21T10:02:15Z",
    requested_duration_sec: 900,
    bundled_bytes: 2048,
    session_id: "session-1",
    session_filename: "Office capture",
    tasks: [
      makeTask({ id: 1, agent_cn: "agent-1", detail: { packets: 100, chunks_dropped: 7 } }),
      makeTask({ id: 2, agent_cn: "agent-2", detail: { packets: 200 } }),
    ],
    ...overrides,
  };
}

function renderDetail(mission: MissionOut) {
  const props = {
    stoppingTaskCns: new Set<string>(),
    onStopTask: vi.fn(),
    onOpenSession: vi.fn(),
    onNewMission: vi.fn(),
    onBack: vi.fn(),
  };
  render(<MissionDetail mission={mission} {...props} />);
  return props;
}

describe("MissionDetail post-completion flow", () => {
  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
  });

  it("shows the capture summary and three actions for a completed mission with a session", () => {
    const props = renderDetail(makeMission());

    expect(screen.getByText("Capture summary")).toBeInTheDocument();
    expect(screen.getByText("Session:")).toBeInTheDocument();
    // Summary hosts + per-host tasks section.
    expect(screen.getAllByText("Hosts")).toHaveLength(2);
    expect(screen.getAllByText("Hosts")[0].parentElement).toHaveTextContent("2");
    expect(screen.getByText("2 min 5 s")).toBeInTheDocument();
    expect(screen.getByText((300).toLocaleString())).toBeInTheDocument();
    expect(screen.getByText("2.0 KB")).toBeInTheDocument();
    expect(screen.getByText("Chunks dropped").parentElement).toHaveTextContent("7");

    const browse = screen.getByRole("button", { name: "Browse captured traffic" });
    fireEvent.click(browse);
    expect(props.onOpenSession).toHaveBeenCalledWith("session-1");

    const exportLink = screen.getByRole("link", { name: "Export" });
    expect(exportLink).toHaveAttribute("href", "/api/sessions/session-1/export");
    expect(exportLink).toHaveAttribute("download");

    const startNew = screen.getByRole("button", { name: "Start new capture" });
    fireEvent.click(startNew);
    expect(props.onNewMission).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(props.onBack).toHaveBeenCalledTimes(1);
  });

  it("hides browse and export without a session, but keeps start new capture", () => {
    const props = renderDetail(
      makeMission({
        session_id: null,
        session_filename: null,
        tasks: [makeTask({ detail: null })],
      }),
    );

    expect(screen.getByText("Capture summary")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Browse captured traffic" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Export" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Start new capture" }));
    expect(props.onNewMission).toHaveBeenCalledTimes(1);
  });

  it("hides export when the session filename is missing", () => {
    renderDetail(makeMission({ session_filename: null }));

    expect(screen.getByRole("button", { name: "Browse captured traffic" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Export" })).not.toBeInTheDocument();
  });

  it("does not render the completed summary for a live mission", () => {
    renderDetail(makeMission({ state: "running", session_id: null, session_filename: null }));

    expect(screen.queryByText("Capture summary")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start new capture" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Browse captured traffic" })).not.toBeInTheDocument();
    expect(screen.getByText("Hosts")).toBeInTheDocument();
  });

  it("renders the post-completion flow in Polish", () => {
    useI18n.setState({ lang: "pl" });
    renderDetail(makeMission());

    expect(screen.getByText("Podsumowanie przechwytywania")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Przeglądaj przechwycony ruch" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Eksportuj" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rozpocznij nowe przechwytywanie" })).toBeInTheDocument();
  });
});
