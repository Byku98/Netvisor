package agent

// Interface degradation tests (issue #84): a capture read error or open
// failure on ONE interface of a multi-interface mission degrades the
// mission to the healthy interfaces instead of cancelling it, while a
// mission with NO live interfaces left still fails.

import (
	"encoding/json"
	"errors"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/capture"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
)

// acceptAndRelease offers a signed mission (optionally mutating its
// payload), waits for the accept audit, and sends the mission_release.
func acceptAndRelease(t *testing.T, h *harness, mutate func(*protocol.MissionPayload)) {
	t.Helper()
	h.ag.offer(h.signedMission(mutate), "netvisor-mission-service")
	waitFor(t, 3*time.Second, "mission_accept audit", func() bool {
		return h.audit.contains("mission_accept")
	})
	h.ag.releaseMission(testMissionID)
}

// waitMissionState polls the mission until it reaches want.
func waitMissionState(t *testing.T, h *harness, want MissionState) {
	t.Helper()
	waitFor(t, 5*time.Second, "mission state "+string(want), func() bool {
		ms := h.ag.missions[testMissionID]
		return ms != nil && ms.getState() == want
	})
}

// waitComplete polls the wire for the mission's mission_complete frame.
func waitComplete(t *testing.T, fb *frameBuffer) protocol.MissionComplete {
	t.Helper()
	var complete protocol.MissionComplete
	waitFor(t, 5*time.Second, "mission_complete frame", func() bool {
		for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionComplete] {
			var c protocol.MissionComplete
			if err := json.Unmarshal(raw, &c); err != nil {
				return false // frame still being written
			}
			if c.MissionID == testMissionID {
				complete = c
				return true
			}
		}
		return false
	})
	return complete
}

// TestReadErrorDegradesDeadInterface: a persistent read error on one
// interface of a two-interface mission marks that interface dead after the
// bounded reopen attempts, keeps the healthy sibling running until stop,
// and ends stopped with the base token first plus the degradation note.
func TestReadErrorDegradesDeadInterface(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0", "eth1")
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	healthy := newFakeSource("eth1")
	var mu sync.Mutex
	opens := map[string]int{}
	h.ag.d.Open = func(name string, _ capture.OpenOptions) (PacketSource, error) {
		mu.Lock()
		opens[name]++
		n := opens[name]
		mu.Unlock()
		if name == "eth0" {
			if n == 1 {
				return newFailingSource("eth0", errors.New("network is down")), nil
			}
			return nil, errors.New("reopen failed")
		}
		return healthy, nil
	}

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0", "eth1"}
	})
	waitFor(t, 5*time.Second, "capture_interface_dead audit", func() bool {
		return h.audit.contains("capture_interface_dead")
	})

	if !h.audit.contains("capture_read_error") || !h.audit.contains("iface=eth0: network is down") {
		t.Fatal("read error on eth0 must keep its audit event")
	}
	if h.audit.contains("mission_failed") {
		t.Fatal("one dead interface must not fail the mission")
	}
	if state := h.ag.missions[testMissionID].getState(); state != StateRunning {
		t.Fatalf("mission state = %q, want running after one interface died", state)
	}
	if healthy.wasClosed.Load() {
		t.Fatal("healthy sibling interface must stay open while the mission runs")
	}
	mu.Lock()
	eth0Opens := opens["eth0"]
	mu.Unlock()
	if eth0Opens != 1+readRecoveryAttempts {
		t.Fatalf("eth0 open attempts = %d, want 1 initial + %d recovery", eth0Opens, readRecoveryAttempts)
	}

	h.ag.stopMission(testMissionID)
	waitMissionState(t, h, StateStopped)
	complete := waitComplete(t, fb)
	if complete.State != string(StateStopped) {
		t.Fatalf("mission_complete state = %q, want stopped", complete.State)
	}
	if want := "stopped; degraded: eth0: network is down"; complete.Detail != want {
		t.Fatalf("mission_complete detail = %q, want %q", complete.Detail, want)
	}
	if !healthy.wasClosed.Load() {
		t.Fatal("healthy sibling must be closed at mission teardown")
	}

	// Wire invariants: exactly one mission_complete, one terminal status
	// (stopped, base token + degradation note), and no failed status.
	frames := parseFrames(t, fb.snapshot())
	if n := len(frames[protocol.FrameMissionComplete]); n != 1 {
		t.Fatalf("mission_complete frames = %d, want 1", n)
	}
	var terminalStatuses int
	for _, raw := range frames[protocol.FrameMissionStatus] {
		var st protocol.MissionStatus
		if err := json.Unmarshal(raw, &st); err != nil {
			t.Fatalf("mission_status is not valid JSON: %v", err)
		}
		if st.State == string(StateFailed) {
			t.Fatal("degraded mission must not report a failed status")
		}
		if st.State == string(StateStopped) {
			terminalStatuses++
			if want := "stopped; degraded: eth0: network is down"; st.Detail != want {
				t.Fatalf("terminal status detail = %q, want %q", st.Detail, want)
			}
		}
	}
	if terminalStatuses != 1 {
		t.Fatalf("terminal mission_status frames = %d, want 1", terminalStatuses)
	}
}

// TestReadErrorRecoveryContinuesCapture: a transient read error is
// recovered by reopening the same interface — no dead interface, no
// degradation note, and capture continues on the reopened source.
func TestReadErrorRecoveryContinuesCapture(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0")
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	reopened := newFakeSource("eth0")
	var mu sync.Mutex
	calls := 0
	h.ag.d.Open = func(name string, _ capture.OpenOptions) (PacketSource, error) {
		mu.Lock()
		calls++
		n := calls
		mu.Unlock()
		if n == 1 {
			return newFailingSource(name, errors.New("transient flap")), nil
		}
		return reopened, nil
	}

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0"}
	})
	waitFor(t, 3*time.Second, "capture_read_recovered audit", func() bool {
		return h.audit.contains("capture_read_recovered")
	})
	if h.audit.contains("capture_interface_dead") {
		t.Fatal("recovered interface must not be marked dead")
	}
	if state := h.ag.missions[testMissionID].getState(); state != StateRunning {
		t.Fatalf("mission state = %q, want running after recovery", state)
	}
	if reopened.wasClosed.Load() {
		t.Fatal("reopened source must stay open while the mission runs")
	}

	h.ag.stopMission(testMissionID)
	waitMissionState(t, h, StateStopped)
	complete := waitComplete(t, fb)
	if complete.Detail != "stopped" {
		t.Fatalf("mission_complete detail = %q, want plain stopped", complete.Detail)
	}
	if strings.Contains(complete.Detail, "degraded") {
		t.Fatalf("recovered mission must carry no degradation note: %q", complete.Detail)
	}
	if !reopened.wasClosed.Load() {
		t.Fatal("reopened source must be closed at mission teardown")
	}
}

// TestAllInterfacesDeadFailsMission: when every interface dies on read
// errors the mission still fails, with the dead interfaces in the detail.
func TestAllInterfacesDeadFailsMission(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0", "eth1")
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	var mu sync.Mutex
	opens := map[string]int{}
	h.ag.d.Open = func(name string, _ capture.OpenOptions) (PacketSource, error) {
		mu.Lock()
		opens[name]++
		n := opens[name]
		mu.Unlock()
		if n == 1 {
			return newFailingSource(name, errors.New("network is down")), nil
		}
		return nil, errors.New("reopen failed")
	}

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0", "eth1"}
	})
	waitMissionState(t, h, StateFailed)
	if !h.audit.contains("mission_failed") {
		t.Fatal("all-dead mission must be audited as failed")
	}
	complete := waitComplete(t, fb)
	if complete.State != string(StateFailed) {
		t.Fatalf("mission_complete state = %q, want failed", complete.State)
	}
	if !strings.HasPrefix(complete.Detail, "failed:") {
		t.Fatalf("all-dead detail = %q, want failed:<reason>", complete.Detail)
	}
	for _, want := range []string{"eth0: network is down", "eth1: network is down"} {
		if !strings.Contains(complete.Detail, want) {
			t.Fatalf("all-dead detail = %q, missing %q", complete.Detail, want)
		}
	}
}

// TestOpenFailureOnOneInterfaceDegrades: one interface failing to open
// while another opens fine degrades the mission; it runs to window_end and
// reports completed with the additive degradation note.
func TestOpenFailureOnOneInterfaceDegrades(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0", "eth1")
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	healthy := newFakeSource("eth1")
	h.ag.d.Open = func(name string, _ capture.OpenOptions) (PacketSource, error) {
		if name == "eth0" {
			return nil, errors.New("no such device")
		}
		return healthy, nil
	}

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0", "eth1"}
		p.WindowEnd = h.currentTime().Add(time.Second).UTC().Format(time.RFC3339)
	})
	waitFor(t, 3*time.Second, "capture_interface_dead audit", func() bool {
		return h.audit.contains("capture_interface_dead")
	})
	if state := h.ag.missions[testMissionID].getState(); state != StateRunning {
		t.Fatalf("mission state = %q, want running after one open failure", state)
	}
	if h.audit.contains("capture_read_error") {
		t.Fatal("open failure must not audit a read error")
	}

	h.advance(2 * time.Second) // cross window_end for the supervisor tick
	waitMissionState(t, h, StateCompleted)
	complete := waitComplete(t, fb)
	if complete.State != string(StateCompleted) {
		t.Fatalf("mission_complete state = %q, want completed", complete.State)
	}
	if want := "window_end; degraded: eth0: no such device"; complete.Detail != want {
		t.Fatalf("mission_complete detail = %q, want %q", complete.Detail, want)
	}
	if !healthy.wasClosed.Load() {
		t.Fatal("healthy sibling must be closed at mission teardown")
	}
}

// TestOpenFailureOnAllInterfacesFailsMission: when ZERO interfaces open the
// mission fails exactly as before with the historical open-error detail.
func TestOpenFailureOnAllInterfacesFailsMission(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0", "eth1")
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	h.ag.d.Open = func(string, capture.OpenOptions) (PacketSource, error) {
		return nil, errors.New("network is down")
	}

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0", "eth1"}
	})
	waitMissionState(t, h, StateFailed)
	if !h.audit.contains("mission_failed") {
		t.Fatal("all-open-failed mission must be audited as failed")
	}
	if h.audit.contains("capture_interface_dead") {
		t.Fatal("zero-opened mission fails as before without degrade audits")
	}
	complete := waitComplete(t, fb)
	if complete.State != string(StateFailed) {
		t.Fatalf("mission_complete state = %q, want failed", complete.State)
	}
	if want := "open eth0: network is down"; complete.Detail != want {
		t.Fatalf("mission_complete detail = %q, want %q", complete.Detail, want)
	}
}

// TestSingleInterfaceReadErrorFailsAfterRecoveryAttempts: a single-interface
// mission with a persistent read error still fails after the bounded reopen
// attempts, with the dead interface in the failed detail.
func TestSingleInterfaceReadErrorFailsAfterRecoveryAttempts(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0")
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	var mu sync.Mutex
	calls := 0
	h.ag.d.Open = func(name string, _ capture.OpenOptions) (PacketSource, error) {
		mu.Lock()
		calls++
		n := calls
		mu.Unlock()
		if n == 1 {
			return newFailingSource(name, errors.New("network is down")), nil
		}
		return nil, errors.New("reopen failed")
	}

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0"}
	})
	waitMissionState(t, h, StateFailed)
	mu.Lock()
	gotCalls := calls
	mu.Unlock()
	if gotCalls != 1+readRecoveryAttempts {
		t.Fatalf("open calls = %d, want 1 initial + %d recovery", gotCalls, readRecoveryAttempts)
	}
	if !h.audit.contains("capture_read_error") || !h.audit.contains("mission_failed") {
		t.Fatal("single-interface read error must audit read error and mission_failed")
	}
	complete := waitComplete(t, fb)
	if complete.State != string(StateFailed) {
		t.Fatalf("mission_complete state = %q, want failed", complete.State)
	}
	if want := "failed: eth0: network is down"; complete.Detail != want {
		t.Fatalf("mission_complete detail = %q, want %q", complete.Detail, want)
	}
}

// TestOfferRefusesDuplicateInterfaces: a mission listing the same interface
// twice is refused explicitly (two slots sharing a name would confuse the
// by-name dead-interface tracking and the live-source count, issue #84).
func TestOfferRefusesDuplicateInterfaces(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0")
	h.ag.offer(h.signedMission(func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0", "eth0"}
	}), "netvisor-mission-service")
	if !h.audit.contains("mission_refuse") || !h.audit.contains("duplicate interface") {
		t.Fatal("duplicate interface list must be refused with audit trail")
	}
	if h.audit.contains("mission_accept") {
		t.Fatal("duplicate interface list must not be accepted")
	}
}

// TestStopDuringRecoveryBackoffReturnsPromptly: stop must interrupt a
// source sitting in the read-recovery backoff immediately (no waiting out
// the 1 s timer), and an interface that was never declared dead leaves no
// degradation note in the terminal detail.
func TestStopDuringRecoveryBackoffReturnsPromptly(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0", "eth1")
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	healthy := newFakeSource("eth1")
	var mu sync.Mutex
	eth0Opens := 0
	h.ag.d.Open = func(name string, _ capture.OpenOptions) (PacketSource, error) {
		if name == "eth0" {
			mu.Lock()
			eth0Opens++
			n := eth0Opens
			mu.Unlock()
			if n == 1 {
				return newFailingSource("eth0", errors.New("network is down")), nil
			}
			return nil, errors.New("reopen failed")
		}
		return healthy, nil
	}

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0", "eth1"}
	})
	waitFor(t, 3*time.Second, "capture_read_error audit", func() bool {
		return h.audit.contains("capture_read_error")
	})

	start := time.Now()
	h.ag.stopMission(testMissionID)
	waitMissionState(t, h, StateStopped)
	if elapsed := time.Since(start); elapsed > 800*time.Millisecond {
		t.Fatalf("stop during recovery backoff took %s, want prompt cancellation", elapsed)
	}
	if h.audit.contains("capture_interface_dead") {
		t.Fatal("interrupted recovery must not mark the interface dead")
	}
	complete := waitComplete(t, fb)
	if complete.State != string(StateStopped) {
		t.Fatalf("mission_complete state = %q, want stopped", complete.State)
	}
	if want := "stopped"; complete.Detail != want {
		t.Fatalf("mission_complete detail = %q, want %q", complete.Detail, want)
	}
}

// TestTwoDeadInterfacesJoinedInTerminalDetail: a degraded mission that lost
// TWO interfaces (an open failure and a read error) reports both in the
// terminal detail, comma-separated after the base token.
func TestTwoDeadInterfacesJoinedInTerminalDetail(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0", "eth1", "eth2")
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	healthy := newFakeSource("eth2")
	var mu sync.Mutex
	eth0Opens := 0
	h.ag.d.Open = func(name string, _ capture.OpenOptions) (PacketSource, error) {
		switch name {
		case "eth0":
			mu.Lock()
			eth0Opens++
			n := eth0Opens
			mu.Unlock()
			if n == 1 {
				return newFailingSource("eth0", errors.New("network is down")), nil
			}
			return nil, errors.New("reopen failed")
		case "eth1":
			return nil, errors.New("no such device")
		}
		return healthy, nil
	}

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0", "eth1", "eth2"}
	})
	waitFor(t, 5*time.Second, "two capture_interface_dead audits", func() bool {
		return h.audit.count("capture_interface_dead") >= 2
	})

	h.ag.stopMission(testMissionID)
	waitMissionState(t, h, StateStopped)
	complete := waitComplete(t, fb)
	if complete.State != string(StateStopped) {
		t.Fatalf("mission_complete state = %q, want stopped", complete.State)
	}
	detail := complete.Detail
	if !strings.HasPrefix(detail, "stopped; degraded: ") {
		t.Fatalf("detail = %q, want base token first plus degraded note", detail)
	}
	for _, part := range []string{"eth0: network is down", "eth1: no such device"} {
		if !strings.Contains(detail, part) {
			t.Fatalf("detail = %q, missing %q", detail, part)
		}
	}
	if !strings.Contains(detail, ", ") {
		t.Fatalf("detail = %q, want comma-separated dead interfaces", detail)
	}
}
