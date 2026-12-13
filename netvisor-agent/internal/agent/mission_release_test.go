package agent

// Two-phase synchronized start tests (issue #16): an accepted mission is
// PREPARED (filter + buffer) but opens NO packet source until the
// mission_release frame arrives; a release that never arrives aborts the
// prepared mission after arm_timeout + grace (audit mission_release_timeout,
// buffer still empty); a release for an unknown mission answers with the
// terminal failed status exactly like an unknown mission_stop.

import (
	"encoding/json"
	"fmt"
	"testing"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
)

const testMissionID = "11111111-2222-3333-4444-555555555555"

// fastReleaseTimeout configures a short arm phase for the timeout tests:
// abort 1 s after the accept (no grace).
func (h *harness) fastReleaseTimeout() {
	h.ag.d.Cfg.ArmTimeoutSeconds = 1
	h.ag.d.Cfg.ReleaseGraceSeconds = 0
}

// acceptPrepared offers a valid mission and waits for the accept audit:
// the mission is then PREPARED (starting) on the harness agent.
func acceptPrepared(t *testing.T, h *harness) {
	t.Helper()
	h.ag.offer(h.signedMission(nil), "netvisor-mission-service")
	waitFor(t, 3*time.Second, "mission to be accepted", func() bool {
		return h.audit.contains("mission_accept")
	})
}

// openSources returns how many packet sources the harness has opened.
func (h *harness) openSources() int {
	h.sourcesMu.Lock()
	defer h.sourcesMu.Unlock()
	return len(h.sources)
}

func (h *harness) activeMissions() int {
	h.ag.mu.Lock()
	defer h.ag.mu.Unlock()
	return h.ag.active
}

func TestPrepareDoesNotOpenSources(t *testing.T) {
	h := newHarness(t)
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	acceptPrepared(t, h)

	time.Sleep(300 * time.Millisecond)
	if opened := h.openSources(); opened != 0 {
		t.Fatalf("prepared mission opened %d packet source(s) before the release", opened)
	}
	if h.audit.contains("mission_start") {
		t.Fatal("prepared mission must not audit mission_start before the release")
	}
	if ms := h.ag.missions[testMissionID]; ms == nil || ms.getState() != StateStarting {
		t.Fatalf("mission must sit in starting while armed, got %+v", ms)
	}
	if active := h.activeMissions(); active != 1 {
		t.Fatalf("armed mission must hold the concurrency slot, active=%d", active)
	}
	// On the wire: exactly the accept frame, no status yet.
	frames := parseFrames(t, fb.snapshot())
	if len(frames[protocol.FrameMissionAccept]) != 1 {
		t.Fatalf("want exactly one mission_accept, got %d", len(frames[protocol.FrameMissionAccept]))
	}
	if len(frames[protocol.FrameMissionStatus]) != 0 {
		t.Fatalf("armed mission must not report status before the release, got %d", len(frames[protocol.FrameMissionStatus]))
	}
}

func TestReleaseOpensAndStreams(t *testing.T) {
	h := newHarness(t)
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	acceptPrepared(t, h)
	h.ag.releaseMission(testMissionID)

	waitFor(t, 3*time.Second, "capture to open on release", func() bool {
		return h.audit.contains("mission_start")
	})
	if opened := h.openSources(); opened == 0 {
		t.Fatal("release must open the packet sources")
	}
	// The mission's first status frame after the release reports running.
	var status protocol.MissionStatus
	waitFor(t, 3*time.Second, "mission_status(running) frame", func() bool {
		for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionStatus] {
			status = protocol.MissionStatus{}
			if err := json.Unmarshal(raw, &status); err != nil {
				t.Fatalf("mission_status is not valid JSON: %v", err)
			}
			return status.MissionID == testMissionID
		}
		return false
	})
	if status.State != string(StateRunning) {
		t.Fatalf("post-release status = %q, want running", status.State)
	}
	// Clean up: the mission runs until stopped.
	h.ag.stopMission(testMissionID)
	waitFor(t, 3*time.Second, "mission to stop", func() bool {
		ms := h.ag.missions[testMissionID]
		return ms != nil && ms.getState() == StateStopped
	})
}

func TestReleaseTimeoutAbortsAndAudits(t *testing.T) {
	h := newHarness(t)
	h.fastReleaseTimeout() // abort 1 s after the accept
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	acceptPrepared(t, h)
	// No release ever arrives: the agent must abort the prepared mission
	// itself and free the slot.
	waitFor(t, 5*time.Second, "release-timeout abort", func() bool {
		return h.audit.contains("mission_release_timeout")
	})
	if !h.audit.contains("mission_failed") {
		t.Fatal("release-timeout abort must end the mission as failed")
	}
	if opened := h.openSources(); opened != 0 {
		t.Fatalf("aborted prepared mission opened %d packet source(s)", opened)
	}
	if active := h.activeMissions(); active != 0 {
		t.Fatalf("aborted mission must free the concurrency slot, active=%d", active)
	}
	// NV is told: terminal status(failed) + mission_complete(failed) so
	// the task slot frees NV-side too.
	var complete protocol.MissionComplete
	waitFor(t, 3*time.Second, "mission_complete(failed) frame", func() bool {
		for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionComplete] {
			complete = protocol.MissionComplete{}
			if err := json.Unmarshal(raw, &complete); err != nil {
				t.Fatalf("mission_complete is not valid JSON: %v", err)
			}
			return complete.MissionID == testMissionID
		}
		return false
	})
	if complete.State != string(StateFailed) {
		t.Fatalf("mission_complete state = %q, want failed", complete.State)
	}
}

func TestReleaseUnknownMissionSendsFailedStatus(t *testing.T) {
	h := newHarness(t)
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	const unknownID = "99999999-8888-7777-6666-555555555555"
	h.ag.releaseMission(unknownID)

	if !h.audit.contains("mission_release_unknown") {
		t.Fatal("releasing an unknown mission must keep its audit event")
	}
	var status protocol.MissionStatus
	waitFor(t, 3*time.Second, "mission_status frame on the wire", func() bool {
		for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionStatus] {
			status = protocol.MissionStatus{}
			if err := json.Unmarshal(raw, &status); err != nil {
				t.Fatalf("mission_status is not valid JSON: %v", err)
			}
			return status.MissionID == unknownID
		}
		return false
	})
	if status.State != "failed" {
		t.Fatalf("mission_status state = %q, want failed", status.State)
	}
	if status.Detail != "mission unknown to this agent (agent restarted?)" {
		t.Fatalf("unknown-release detail = %q", status.Detail)
	}
}

func TestStopDuringArmStopsPreparedMission(t *testing.T) {
	h := newHarness(t)
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	acceptPrepared(t, h)
	// User stop while the mission is still armed (never released): the
	// prepared mission is aborted, reported stopped, nothing opened.
	h.ag.stopMission(testMissionID)
	waitFor(t, 3*time.Second, "armed mission to stop", func() bool {
		ms := h.ag.missions[testMissionID]
		return ms != nil && ms.getState() == StateStopped
	})
	if opened := h.openSources(); opened != 0 {
		t.Fatalf("stopped armed mission opened %d packet source(s)", opened)
	}
	if active := h.activeMissions(); active != 0 {
		t.Fatalf("stopped armed mission must free the concurrency slot, active=%d", active)
	}
	var complete protocol.MissionComplete
	waitFor(t, 3*time.Second, "mission_complete(stopped) frame", func() bool {
		for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionComplete] {
			complete = protocol.MissionComplete{}
			if err := json.Unmarshal(raw, &complete); err != nil {
				t.Fatalf("mission_complete is not valid JSON: %v", err)
			}
			return complete.MissionID == testMissionID
		}
		return false
	})
	if complete.State != string(StateStopped) {
		t.Fatalf("mission_complete state = %q, want stopped", complete.State)
	}
}

func TestDuplicateReleaseIsIdempotent(t *testing.T) {
	h := newHarness(t)
	acceptPrepared(t, h)
	h.ag.releaseMission(testMissionID)
	// Duplicate releases must neither panic, re-open sources, nor
	// double-report: the release signal closes exactly once.
	h.ag.releaseMission(testMissionID)
	h.ag.releaseMission(testMissionID)
	waitFor(t, 3*time.Second, "capture to open on release", func() bool {
		return h.audit.contains("mission_start")
	})
	h.ag.stopMission(testMissionID)
	waitFor(t, 3*time.Second, "mission to stop", func() bool {
		ms := h.ag.missions[testMissionID]
		return ms != nil && ms.getState() == StateStopped
	})
	if opened := h.openSources(); opened != 1 {
		t.Fatalf("duplicate releases opened %d source(s), want exactly 1", opened)
	}
}

// TestStopAndReleaseRaceNeverOpensCapture pins the stop+release select
// race (issue #16 review): when mission_stop and mission_release are both
// select-ready, Go may pick either branch — the release branch must NOT
// open packet sources under the already-cancelled mission context. The
// sequence stop-then-release is fired back-to-back for many missions so
// both schedules occur across the run; the asserted invariants hold under
// EITHER schedule: no packet source is ever opened, every mission
// converges to terminal stopped, and NV receives exactly one
// mission_complete(stopped) per mission (no status(running), no
// double-report).
func TestStopAndReleaseRaceNeverOpensCapture(t *testing.T) {
	const iterations = 40
	h := newHarness(t)
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))
	// The race loop arms many missions at once; the default concurrency
	// cap (2) would refuse most offers as busy before they ever arm.
	h.ag.d.Cfg.MaxConcurrent = iterations
	ids := make([]string, 0, iterations)
	for i := 0; i < iterations; i++ {
		id := fmt.Sprintf("race-%02d-11111111-2222-3333-4444-555555555555", i)
		ids = append(ids, id)
		h.ag.offer(
			h.signedMission(func(p *protocol.MissionPayload) { p.MissionID = id }),
			"netvisor-mission-service",
		)
		// Stop and release fire back-to-back: both select cases become
		// ready before (or while) supervisePrepared wakes.
		h.ag.stopMission(id)
		h.ag.releaseMission(id)
	}

	// Every mission must converge to terminal stopped.
	waitFor(t, 10*time.Second, "all raced missions to reach terminal stopped", func() bool {
		for _, id := range ids {
			ms := h.ag.missions[id]
			if ms == nil || ms.getState() != StateStopped {
				return false
			}
		}
		return true
	})
	if opened := h.openSources(); opened != 0 {
		t.Fatalf("the stop+release race opened %d packet source(s), want 0", opened)
	}
	if !h.audit.contains("mission_accept") {
		t.Fatal("the raced missions must have been accepted first")
	}
	if h.audit.contains("mission_start") {
		t.Fatal("no raced mission may audit mission_start (capture never opened)")
	}

	// Wire invariants per mission: exactly one mission_complete(stopped),
	// and no mission_status ever reported running. NOTE: finishMission
	// sets the terminal state under the mission lock BEFORE it writes the
	// closing frames, so the state check above does not imply the frames
	// have landed — poll the WIRE for one complete frame per mission
	// (an unparseable tail means a frame is still being written: keep
	// polling).
	var statuses []protocol.MissionStatus
	waitFor(t, 10*time.Second, "one mission_complete(stopped) per raced mission", func() bool {
		completes := map[string]int{}
		for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionComplete] {
			var complete protocol.MissionComplete
			if err := json.Unmarshal(raw, &complete); err != nil {
				return false // frame still being written
			}
			completes[complete.MissionID]++
		}
		for _, id := range ids {
			if completes[id] != 1 {
				return false
			}
		}
		statuses = nil
		for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionStatus] {
			var status protocol.MissionStatus
			if err := json.Unmarshal(raw, &status); err != nil {
				return false // frame still being written
			}
			statuses = append(statuses, status)
		}
		return true
	})
	for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionComplete] {
		var complete protocol.MissionComplete
		if err := json.Unmarshal(raw, &complete); err != nil {
			t.Fatalf("mission_complete is not valid JSON: %v", err)
		}
		if complete.State != string(StateStopped) {
			t.Fatalf("mission %s complete state = %q, want stopped", complete.MissionID, complete.State)
		}
	}
	for _, status := range statuses {
		if status.State == string(StateRunning) {
			t.Fatalf("mission %s reported running — the capture blinked open", status.MissionID)
		}
	}
}
