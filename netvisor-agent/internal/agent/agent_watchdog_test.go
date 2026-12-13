package agent

import (
	"bytes"
	"encoding/json"
	"sync"
	"testing"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
)

// frameBuffer is a mutex-guarded buffer the agent's frameSink can write
// frames into while the test parses snapshots of it.
type frameBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (f *frameBuffer) Write(p []byte) (int, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.buf.Write(p)
}

func (f *frameBuffer) snapshot() []byte {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]byte(nil), f.buf.Bytes()...)
}

// parseFrames decodes every complete frame in b.
func parseFrames(t *testing.T, b []byte) map[byte][]json.RawMessage {
	t.Helper()
	out := map[byte][]json.RawMessage{}
	dec := protocol.NewDecoder(bytes.NewReader(b))
	for {
		typ, payload, err := dec.ReadFrame()
		if err != nil {
			return out // trailing partial data is fine while polling
		}
		out[typ] = append(out[typ], payload)
	}
}

// waitFor polls cond until true or the deadline passes.
func waitFor(t *testing.T, timeout time.Duration, what string, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		if cond() {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("timed out waiting for %s", what)
}

// TestMissionOrphansWhenKeepaliveLost verifies the mission-scoped watchdog
// (decision #12): the capture keeps running after NV goes silent, then
// stops ~missed_pings intervals later, the packet source is closed, and
// the mission ends orphaned.
func TestMissionOrphansWhenKeepaliveLost(t *testing.T) {
	h := newHarness(t)
	h.fastWatchdog() // 1 s interval, 1 missed ping

	m := h.signedMission(nil)
	h.ag.offer(m, "netvisor-mission-service") // offer counts as an NV frame
	// Two-phase start: the capture (and its watchdog) open on release.
	h.ag.releaseMission("11111111-2222-3333-4444-555555555555")
	waitFor(t, 3*time.Second, "mission to reach running", func() bool {
		return h.audit.contains("mission_start")
	})

	// NV goes silent: advance the fake clock past the trip threshold.
	h.advance(2 * time.Second)
	waitFor(t, 5*time.Second, "mission to be orphaned", func() bool {
		ms := h.ag.missions["11111111-2222-3333-4444-555555555555"]
		return ms != nil && ms.getState() == StateOrphaned
	})
	for _, src := range h.sources {
		if !src.wasClosed.Load() {
			t.Fatalf("capture on %s must be closed after orphaning", src.Name())
		}
	}
	if !h.audit.contains("watchdog_tripped") || !h.audit.contains("mission_orphaned") {
		t.Fatal("watchdog trip and orphaning must be audited")
	}
}

// TestMissionCleanStopTearsDownWatchdog verifies: (a) a clean NV stop ends
// the mission with the final mission_complete frame carrying stats, and
// (b) the watchdog is torn down with the mission — advancing the clock
// afterwards never orphans it.
func TestMissionCleanStopTearsDownWatchdog(t *testing.T) {
	h := newHarness(t)
	h.fastWatchdog()
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	m := h.signedMission(nil)
	h.ag.offer(m, "netvisor-mission-service")
	// Two-phase start: the capture (and its watchdog) open on release.
	h.ag.releaseMission("11111111-2222-3333-4444-555555555555")
	waitFor(t, 3*time.Second, "mission to reach running", func() bool {
		return h.audit.contains("mission_start")
	})

	h.ag.stopMission("11111111-2222-3333-4444-555555555555")
	waitFor(t, 3*time.Second, "mission to stop", func() bool {
		ms := h.ag.missions["11111111-2222-3333-4444-555555555555"]
		return ms != nil && ms.getState() == StateStopped
	})

	// Finalization signal: the terminal mission_status must be followed by
	// mission_complete with the closing stats (PROTOCOL.md §3).
	var complete protocol.MissionComplete
	waitFor(t, 3*time.Second, "mission_complete frame", func() bool {
		for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionComplete] {
			complete = protocol.MissionComplete{}
			if err := json.Unmarshal(raw, &complete); err != nil {
				t.Fatalf("mission_complete is not valid JSON: %v", err)
			}
			return complete.MissionID == "11111111-2222-3333-4444-555555555555"
		}
		return false
	})
	if complete.State != "stopped" {
		t.Fatalf("mission_complete state = %q, want stopped", complete.State)
	}
	if complete.Packets != 0 || complete.ChunksSent != 0 || complete.ChunksDropped != 0 {
		t.Fatalf("completion stats unexpected: %+v", complete)
	}

	// Watchdog torn down: keepalive starvation AFTER the terminal state
	// must not move the mission to orphaned.
	h.advance(30 * time.Second)
	time.Sleep(300 * time.Millisecond) // give a (torn-down) loop a chance to misbehave
	ms := h.ag.missions["11111111-2222-3333-4444-555555555555"]
	if ms.getState() != StateStopped {
		t.Fatalf("terminal mission drifted to %q — watchdog not torn down", ms.getState())
	}
}

// TestReconnectResetsParkedChunks verifies the PROTOCOL.md §4 promise:
// when a new NV connection attaches, parked buffered chunks are un-parked
// with a fresh attempt window (ResetAttempts on reconnect).
func TestReconnectResetsParkedChunks(t *testing.T) {
	h := newHarness(t)
	m := h.signedMission(nil)
	ms := h.ag.newMission(m)
	h.ag.mu.Lock()
	h.ag.missions[ms.id] = ms
	h.ag.mu.Unlock()

	now := h.currentTime()
	ms.buf.Add(0, []byte("chunk-0"), now)
	ms.buf.Add(1, []byte("chunk-1"), now)
	for i := 0; i < 4; i++ { // exhaust the retry window -> parked
		ms.buf.MarkFailed(0)
	}
	if ch, ok := ms.buf.Next(); !ok || ch.Seq != 1 {
		t.Fatalf("precondition: parked chunk 0 must be skipped, got %+v", ch)
	}

	h.ag.onReconnect()

	// Both chunks must now be deliverable, oldest first, with fresh
	// attempt counters.
	ch, ok := ms.buf.Next()
	if !ok || ch.Seq != 0 {
		t.Fatalf("reconnect must un-park chunk 0, got %+v", ch)
	}
	if !ms.buf.Ack(0) {
		t.Fatal("chunk 0 must be ackable after reconnect")
	}
	ch, ok = ms.buf.Next()
	if !ok || ch.Seq != 1 {
		t.Fatalf("chunk 1 must survive reconnect, got %+v", ch)
	}
	if !ms.buf.Ack(1) || ms.buf.Len() != 0 {
		t.Fatal("buffer must be empty after acking both chunks")
	}
}
