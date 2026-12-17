package agent

// Dropped-chunk visibility tests (issue #77): a mission that dropped chunks
// appends "; dropped: N chunks" to its terminal detail so a "completed"
// state never silently hides data loss.

import (
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/capture"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
)

// scriptedSource emits a fixed list of one-packet-per-second frames (so a
// chunk_seconds=1 chunker rotates after every packet) and then blocks until
// Close, like a quiet interface.
type scriptedSource struct {
	name      string
	t0        time.Time
	packets   [][]byte
	closed    chan struct{}
	closeOnce sync.Once
	i         int
}

func newScriptedSource(name string, t0 time.Time, n int) *scriptedSource {
	pkts := make([][]byte, n)
	for i := range pkts {
		pkts[i] = make([]byte, 64)
	}
	return &scriptedSource{name: name, t0: t0, packets: pkts, closed: make(chan struct{})}
}

func (s *scriptedSource) Name() string { return s.name }

func (s *scriptedSource) ReadPacket() ([]byte, time.Time, error) {
	if s.i < len(s.packets) {
		pkt := s.packets[s.i]
		s.i++
		return pkt, s.t0.Add(time.Duration(s.i) * time.Second), nil
	}
	<-s.closed
	return nil, time.Time{}, errors.New("source closed")
}

func (s *scriptedSource) Close() error {
	s.closeOnce.Do(func() { close(s.closed) })
	return nil
}

// configureDrops makes every delivered chunk time out waiting for the ack
// and then be dropped as oversize by a 1-byte buffer; the capture-all
// filter used by the tests is allowed in the manifest.
func (h *harness) configureDrops() {
	h.ag.d.Cfg.AckTimeoutMS = 1
	h.ag.d.Cfg.BufferBytes = 1
	h.ag.d.Allow.AllowUnfilteredCapture = true
}

// TestDroppedChunksSurfacedInCompletedDetail: a mission that hit the size cap
// after dropping chunks ends completed with the base token FIRST plus
// "; dropped: N chunks" in both the terminal status and mission_complete.
func TestDroppedChunksSurfacedInCompletedDetail(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0")
	h.configureDrops()
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))
	t0 := h.currentTime()
	h.ag.d.Open = func(name string, _ capture.OpenOptions) (PacketSource, error) {
		return newScriptedSource(name, t0, 5), nil
	}

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0"}
		p.Filter = protocol.Filter{CaptureAll: true}
		p.ChunkSeconds = 1
	})
	// 5 packets produce 4 rotated chunks; the 5th is flushed by the
	// chunker Close on cancel. Wait until all 5 packets were read (4
	// chunks delivered and dropped) before cancelling.
	waitFor(t, 5*time.Second, "five packets ingested", func() bool {
		return h.audit.count("chunk_drop") >= 4
	})

	ms := h.ag.missions[testMissionID]
	ms.cancel("size_cap")
	waitMissionState(t, h, StateCompleted)
	complete := waitComplete(t, fb)
	if complete.State != string(StateCompleted) {
		t.Fatalf("mission_complete state = %q, want completed", complete.State)
	}
	if complete.ChunksDropped < 4 {
		t.Fatalf("chunks_dropped = %d, want at least 4", complete.ChunksDropped)
	}
	// The chunker Close flush on cancel races the cancelled context, so the
	// final partial chunk may or may not add one more drop; the note must
	// report the exact closing chunks_dropped counter either way.
	want := fmt.Sprintf("size_cap; dropped: %d chunks", complete.ChunksDropped)
	if complete.Detail != want {
		t.Fatalf("mission_complete detail = %q, want %q", complete.Detail, want)
	}

	var found bool
	for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionStatus] {
		var st protocol.MissionStatus
		if err := json.Unmarshal(raw, &st); err != nil {
			t.Fatalf("mission_status is not valid JSON: %v", err)
		}
		if st.State != string(StateCompleted) {
			continue
		}
		found = true
		if st.Detail != want {
			t.Fatalf("terminal status detail = %q, want %q", st.Detail, want)
		}
	}
	if !found {
		t.Fatal("missing terminal mission_status frame")
	}
}

// TestNoDropsKeepsPlainDetail: a mission that dropped nothing keeps the
// historical detail token with no drop note.
func TestNoDropsKeepsPlainDetail(t *testing.T) {
	h := newHarness(t)
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0"}
	})

	h.ag.stopMission(testMissionID)
	waitMissionState(t, h, StateStopped)
	complete := waitComplete(t, fb)
	if complete.Detail != "stopped" {
		t.Fatalf("mission_complete detail = %q, want plain stopped", complete.Detail)
	}
	if strings.Contains(complete.Detail, "dropped") {
		t.Fatalf("mission with no drops must carry no drop note: %q", complete.Detail)
	}
}

// TestDroppedChunksCombinedWithDegradedNote: drops and interface degradation
// append in the stable documented order — base; dropped; degraded.
func TestDroppedChunksCombinedWithDegradedNote(t *testing.T) {
	h := newHarness(t)
	h.allowInterfaces("eth0", "eth1")
	h.configureDrops()
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))
	t0 := h.currentTime()
	h.ag.d.Open = func(name string, _ capture.OpenOptions) (PacketSource, error) {
		if name == "eth0" {
			return nil, errors.New("no such device")
		}
		return newScriptedSource(name, t0, 3), nil
	}

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Interfaces = []string{"eth0", "eth1"}
		p.Filter = protocol.Filter{CaptureAll: true}
		p.ChunkSeconds = 1
	})
	// 3 packets produce 2 rotated chunks; the last is flushed by the
	// chunker Close on stop. Wait until the rotated chunks were dropped
	// before stopping (at least 2 drops, always plural).
	waitFor(t, 5*time.Second, "two chunks dropped", func() bool {
		return h.audit.count("chunk_drop") >= 2
	})

	h.ag.stopMission(testMissionID)
	waitMissionState(t, h, StateStopped)
	complete := waitComplete(t, fb)
	if complete.State != string(StateStopped) {
		t.Fatalf("mission_complete state = %q, want stopped", complete.State)
	}
	if complete.ChunksDropped < 2 {
		t.Fatalf("chunks_dropped = %d, want at least 2", complete.ChunksDropped)
	}
	want := fmt.Sprintf("stopped; dropped: %d chunks; degraded: eth0: no such device", complete.ChunksDropped)
	if complete.Detail != want {
		t.Fatalf("mission_complete detail = %q, want %q", complete.Detail, want)
	}
}

// TestDroppedNoteFormatting locks the exact dropped-note wording.
func TestDroppedNoteFormatting(t *testing.T) {
	for _, tc := range []struct {
		dropped uint64
		want    string
	}{
		{0, ""},
		{1, "dropped: 1 chunk"},
		{34, "dropped: 34 chunks"},
	} {
		ms := &Mission{chunksDropped: tc.dropped}
		if got := ms.droppedNote(); got != tc.want {
			t.Fatalf("chunksDropped=%d: droppedNote() = %q, want %q", tc.dropped, got, tc.want)
		}
	}
}
