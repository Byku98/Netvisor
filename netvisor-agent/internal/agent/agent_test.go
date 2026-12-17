package agent

import (
	"crypto/ed25519"
	"encoding/json"
	"errors"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/allowlist"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/audit"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/capability"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/capture"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/config"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/signature"
)

// syncBuffer is an in-memory audit sink.
type syncBuffer struct {
	mu  sync.Mutex
	buf []string
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.buf = append(b.buf, string(p))
	return len(p), nil
}

// count returns how many recorded audit lines contain substr (issue #84
// review note: tests need to wait for the SECOND capture_interface_dead).
func (b *syncBuffer) count(substr string) int {
	b.mu.Lock()
	defer b.mu.Unlock()
	n := 0
	for _, l := range b.buf {
		if strings.Contains(l, substr) {
			n++
		}
	}
	return n
}

func (b *syncBuffer) contains(substr string) bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	for _, l := range b.buf {
		if strings.Contains(l, substr) {
			return true
		}
	}
	return false
}

// harness wires an agent with fake collaborators. The capture opener is
// faked with a blocking PacketSource, so full mission runs (watchdog
// orphaning, clean stop, completion frames) are testable on Windows.
type harness struct {
	ag     *Agent
	priv   ed25519.PrivateKey
	audit  *syncBuffer
	panics string // path of the panic file (empty = disabled)

	nowMu sync.Mutex
	now   time.Time

	sourcesMu sync.Mutex
	sources   []*fakeSource
}

// currentTime is the injectable clock.
func (h *harness) currentTime() time.Time {
	h.nowMu.Lock()
	defer h.nowMu.Unlock()
	return h.now
}

// advance moves the fake clock forward.
func (h *harness) advance(d time.Duration) {
	h.nowMu.Lock()
	h.now = h.now.Add(d)
	h.nowMu.Unlock()
}

// fakeSource is a PacketSource that never delivers packets and records
// whether Close was called (the mission teardown signal).
type fakeSource struct {
	name      string
	closed    chan struct{}
	closeOnce sync.Once
	wasClosed atomic.Bool
	// readErr, when non-nil, makes ReadPacket fail immediately with this
	// error (issue #84 read-error tests); nil blocks until Close.
	readErr error
}

func newFakeSource(name string) *fakeSource {
	return &fakeSource{name: name, closed: make(chan struct{})}
}

// newFailingSource returns a fake source whose reads fail with err.
func newFailingSource(name string, err error) *fakeSource {
	return &fakeSource{name: name, closed: make(chan struct{}), readErr: err}
}

func (s *fakeSource) Name() string { return s.name }

func (s *fakeSource) ReadPacket() ([]byte, time.Time, error) {
	if s.readErr != nil {
		return nil, time.Time{}, s.readErr
	}
	<-s.closed
	return nil, time.Time{}, errors.New("source closed")
}

func (s *fakeSource) Close() error {
	s.closeOnce.Do(func() {
		s.wasClosed.Store(true)
		close(s.closed)
	})
	return nil
}

func newHarness(t *testing.T) *harness {
	t.Helper()
	pub, priv, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	cfg := config.Default()
	dir := t.TempDir()
	auditBuf := &syncBuffer{}
	h := &harness{
		priv:   priv,
		audit:  auditBuf,
		panics: filepath.Join(dir, "CAPTURE_DISABLED"),
		now:    time.Unix(1764670000, 0),
	}
	ag := New(Deps{
		Cfg:      &cfg,
		Allow:    &allowlist.Manifest{ApprovedPorts: []int{443}, ApprovedInterfaces: []string{"eth0"}},
		Verif:    signature.NewVerifier(pub),
		Identity: "host-a",
		Version:  "test",
		Audit:    audit.New(auditBuf),
		Caps: func() capability.Sheet {
			return capability.Sheet{
				Protocol: capability.ProtocolVersion, AgentID: "host-a",
				Interfaces: []capability.Interface{{Name: "eth0", MTU: 1500, OperState: "up"}},
			}
		},
		Open: func(name string, _ capture.OpenOptions) (PacketSource, error) {
			src := newFakeSource(name)
			h.sourcesMu.Lock()
			h.sources = append(h.sources, src)
			h.sourcesMu.Unlock()
			return src, nil
		},
		Now: h.currentTime,
	})
	// Point the panic file at the harness path.
	ag.d.Cfg.PanicFile = h.panics
	h.ag = ag
	return h
}

// fastWatchdog configures the agent's watchdog for tests: trips after 1 s
// without frames (1 interval, 1 missed ping).
func (h *harness) fastWatchdog() {
	h.ag.d.Cfg.HeartbeatIntervalSeconds = 1
	h.ag.d.Cfg.MissedPings = 1
}

// allowInterfaces configures the manifest and capability sheet for a
// multi-interface mission (issue #84 interface-degradation tests).
func (h *harness) allowInterfaces(names ...string) {
	h.ag.d.Allow = &allowlist.Manifest{
		ApprovedPorts:      []int{443},
		ApprovedInterfaces: append([]string(nil), names...),
	}
	ifaces := make([]capability.Interface, 0, len(names))
	for _, name := range names {
		ifaces = append(ifaces, capability.Interface{Name: name, MTU: 1500, OperState: "up"})
	}
	h.ag.d.Caps = func() capability.Sheet {
		return capability.Sheet{
			Protocol: capability.ProtocolVersion, AgentID: "host-a",
			Interfaces: ifaces,
		}
	}
}

func (h *harness) signedMission(mutate func(*protocol.MissionPayload)) protocol.Mission {
	p := h.missionPayload(mutate)
	sig, err := signature.Sign(h.priv, p)
	if err != nil {
		panic(err)
	}
	return protocol.Mission{Type: "mission", Payload: p, Sig: sig, KeyID: "test"}
}

// tamperedMission signs a valid payload and then mutates it, simulating a
// man-in-the-middle modification (signature no longer matches).
func (h *harness) tamperedMission(mutate func(*protocol.MissionPayload)) protocol.Mission {
	m := h.signedMission(nil)
	mutate(&m.Payload)
	return m
}

func (h *harness) missionPayload(mutate func(*protocol.MissionPayload)) protocol.MissionPayload {
	p := protocol.MissionPayload{
		MissionID:    "11111111-2222-3333-4444-555555555555",
		Host:         "host-a",
		Owner:        "alice",
		Reason:       "test reason",
		Interfaces:   []string{"eth0"},
		Filter:       protocol.Filter{Proto: "tcp", Ports: []int{443}},
		WindowStart:  h.currentTime().UTC().Format(time.RFC3339),
		WindowEnd:    h.currentTime().Add(5 * time.Minute).UTC().Format(time.RFC3339),
		MaxBytes:     1 << 20,
		ChunkSeconds: 5,
		IssuedAt:     h.currentTime().UTC().Format(time.RFC3339),
	}
	if mutate != nil {
		mutate(&p)
	}
	return p
}

func TestOfferRefusesBadSignature(t *testing.T) {
	h := newHarness(t)
	m := h.tamperedMission(func(p *protocol.MissionPayload) { p.Reason = "TAMPERED AFTER SIGNING" })
	h.ag.offer(m, "netvisor-mission-service")
	if !h.audit.contains("mission_refuse") || !h.audit.contains("bad_signature") {
		t.Fatal("tampered mission must be refused with audit trail")
	}
}

func TestOfferAcceptsValidMission(t *testing.T) {
	h := newHarness(t)
	m := h.signedMission(nil)
	h.ag.offer(m, "netvisor-mission-service")
	if !h.audit.contains("mission_accept") {
		t.Fatal("valid signed mission must be accepted")
	}
	if !h.audit.contains("mission_refuse") {
		return // acceptance path exercised; runner outcome depends on OS
	}
	t.Fatal("valid mission must not be refused")
}

func TestOfferRefusesWrongHost(t *testing.T) {
	h := newHarness(t)
	m := h.signedMission(func(p *protocol.MissionPayload) { p.Host = "host-b" })
	h.ag.offer(m, "netvisor-mission-service")
	if !h.audit.contains("bad_host") {
		t.Fatal("mission for another host must be refused")
	}
}

func TestOfferRefusesWrongNVCert(t *testing.T) {
	h := newHarness(t)
	m := h.signedMission(nil)
	h.ag.offer(m, "some-other-service")
	if !h.audit.contains("bad_request") {
		t.Fatal("wrong NV client CN must be refused")
	}
}

func TestOfferRefusesPanicFile(t *testing.T) {
	h := newHarness(t)
	if err := writeFile(h.panics, []byte("operator says no")); err != nil {
		t.Fatal(err)
	}
	m := h.signedMission(nil)
	h.ag.offer(m, "netvisor-mission-service")
	if !h.audit.contains("panic_file") {
		t.Fatal("existing panic file must refuse the mission")
	}
}

func TestOfferRefusesNonApprovedFilter(t *testing.T) {
	h := newHarness(t)
	// Non-approved port.
	m := h.signedMission(func(p *protocol.MissionPayload) { p.Filter.Ports = []int{22} })
	h.ag.offer(m, "netvisor-mission-service")
	if !h.audit.contains("filter_not_allowed") {
		t.Fatal("non-approved port must be refused")
	}

	// Any-port filter.
	h2 := newHarness(t)
	m2 := h2.signedMission(func(p *protocol.MissionPayload) { p.Filter.Ports = nil })
	h2.ag.offer(m2, "netvisor-mission-service")
	if !h2.audit.contains("filter_not_allowed") {
		t.Fatal("any-port filter must be refused")
	}
}

func TestOfferRefusesUnknownInterface(t *testing.T) {
	h := newHarness(t)
	m := h.signedMission(func(p *protocol.MissionPayload) { p.Interfaces = []string{"wlan0"} })
	h.ag.offer(m, "netvisor-mission-service")
	if !h.audit.contains("unknown_interface") {
		t.Fatal("non-approved interface must be refused")
	}
}

// TestOfferEmptyInterfacesResolveAllApproved verifies the v1.14.3
// deviation (user decision 2026-12-07): interfaces=null (empty
// selection) is NOT a refusal — the agent resolves the mission to ALL
// approved_interfaces from its allowlist manifest and captures on each.
func TestOfferEmptyInterfacesResolveAllApproved(t *testing.T) {
	h := newHarness(t)
	h.ag.d.Allow = &allowlist.Manifest{
		ApprovedPorts:      []int{443},
		ApprovedInterfaces: []string{"eth0", "eth1", "eth2"},
	}
	h.ag.d.Caps = func() capability.Sheet {
		return capability.Sheet{
			Protocol: capability.ProtocolVersion, AgentID: "host-a",
			Interfaces: []capability.Interface{
				{Name: "eth0", MTU: 1500, OperState: "up"},
				{Name: "eth1", MTU: 1500, OperState: "up"},
				{Name: "eth2", MTU: 1500, OperState: "up"},
			},
		}
	}
	m := h.signedMission(func(p *protocol.MissionPayload) { p.Interfaces = nil })
	h.ag.offer(m, "netvisor-mission-service")
	if h.audit.contains("mission_refuse") {
		t.Fatalf("empty selection must not be refused: %v", h.audit.buf)
	}
	if !h.audit.contains("mission_accept") {
		t.Fatal("empty selection must be accepted when the manifest approves interfaces")
	}
	// Two-phase start: the capture opens only on mission_release.
	h.ag.releaseMission("11111111-2222-3333-4444-555555555555")
	// The resolved list becomes the mission's capture set: one source per
	// approved interface must be opened.
	waitFor(t, 3*time.Second, "capture sources for all approved interfaces", func() bool {
		h.sourcesMu.Lock()
		defer h.sourcesMu.Unlock()
		return len(h.sources) == 3
	})
	h.sourcesMu.Lock()
	opened := map[string]bool{}
	for _, s := range h.sources {
		opened[s.name] = true
	}
	h.sourcesMu.Unlock()
	for _, name := range []string{"eth0", "eth1", "eth2"} {
		if !opened[name] {
			t.Fatalf("interface %s was not captured (opened: %v)", name, opened)
		}
	}
	h.ag.stopMission("11111111-2222-3333-4444-555555555555")
}

// TestOfferEmptyInterfacesCaptureEverything verifies the full
// empty-selection mission shape NV now sends (v1.14.3): interfaces=null
// AND ports empty with capture_all=true — accepted when the manifest
// allows unfiltered capture, resolved to all approved interfaces.
func TestOfferEmptyInterfacesCaptureEverything(t *testing.T) {
	h := newHarness(t)
	h.ag.d.Allow = &allowlist.Manifest{
		ApprovedPorts:          []int{443},
		ApprovedInterfaces:     []string{"eth0", "eth1"},
		AllowUnfilteredCapture: true,
	}
	h.ag.d.Caps = func() capability.Sheet {
		return capability.Sheet{
			Protocol: capability.ProtocolVersion, AgentID: "host-a",
			Interfaces: []capability.Interface{
				{Name: "eth0", MTU: 1500, OperState: "up"},
				{Name: "eth1", MTU: 1500, OperState: "up"},
			},
		}
	}
	m := h.signedMission(func(p *protocol.MissionPayload) {
		p.Interfaces = nil
		p.Filter = protocol.Filter{Proto: "any", CaptureAll: true}
	})
	h.ag.offer(m, "netvisor-mission-service")
	if h.audit.contains("mission_refuse") {
		t.Fatalf("empty selection + capture_all must be accepted: %v", h.audit.buf)
	}
	if !h.audit.contains("mission_accept") {
		t.Fatal("empty-selection capture-all mission must be accepted")
	}
	// Two-phase start: the capture opens only on mission_release.
	h.ag.releaseMission("11111111-2222-3333-4444-555555555555")
	waitFor(t, 3*time.Second, "capture sources for all approved interfaces", func() bool {
		h.sourcesMu.Lock()
		defer h.sourcesMu.Unlock()
		return len(h.sources) == 2
	})
	h.ag.stopMission("11111111-2222-3333-4444-555555555555")
}

// TestOfferEmptyInterfacesWithoutApprovedRefused: the deviation resolves
// the empty selection from the manifest — when the manifest approves NO
// interfaces there is nothing to capture and the mission is refused as
// before (unchanged refusal code).
func TestOfferEmptyInterfacesWithoutApprovedRefused(t *testing.T) {
	h := newHarness(t)
	h.ag.d.Allow = &allowlist.Manifest{ApprovedPorts: []int{443}}
	m := h.signedMission(func(p *protocol.MissionPayload) { p.Interfaces = nil })
	h.ag.offer(m, "netvisor-mission-service")
	if !h.audit.contains("mission_refuse") || !h.audit.contains("unknown_interface") {
		t.Fatal("empty selection with no approved interfaces must be refused")
	}
}

func TestOfferRefusesExcessiveLimits(t *testing.T) {
	h := newHarness(t)
	m := h.signedMission(func(p *protocol.MissionPayload) {
		p.WindowEnd = h.currentTime().Add(2 * time.Hour).UTC().Format(time.RFC3339)
	})
	h.ag.offer(m, "netvisor-mission-service")
	if !h.audit.contains("limits") {
		t.Fatal("mission exceeding the duration cap must be refused")
	}

	h2 := newHarness(t)
	m2 := h2.signedMission(func(p *protocol.MissionPayload) { p.MaxBytes = 1 << 40 })
	h2.ag.offer(m2, "netvisor-mission-service")
	if !h2.audit.contains("limits") {
		t.Fatal("mission exceeding the byte cap must be refused")
	}
}

func TestOfferRefusesExpiredWindow(t *testing.T) {
	h := newHarness(t)
	m := h.signedMission(func(p *protocol.MissionPayload) {
		p.WindowEnd = h.currentTime().Add(-time.Minute).UTC().Format(time.RFC3339)
	})
	h.ag.offer(m, "netvisor-mission-service")
	if !h.audit.contains("window") {
		t.Fatal("expired window must be refused")
	}
}

// TestStopUnknownMissionSendsFailedStatus verifies the restarted-agent
// recovery: a mission_stop for a mission the agent does not know keeps
// its audit event AND answers with a terminal mission_status(failed) on
// the wire, so NV's stopping task frees its concurrency slot instead of
// hanging forever (PROTOCOL.md §3 — mission_status for an unknown
// mission).
func TestStopUnknownMissionSendsFailedStatus(t *testing.T) {
	h := newHarness(t)
	fb := &frameBuffer{}
	h.ag.sink.attach(protocol.NewEncoder(fb))

	const missionID = "99999999-8888-7777-6666-555555555555"
	h.ag.stopMission(missionID)

	if !h.audit.contains("mission_stop_unknown") {
		t.Fatal("stopping an unknown mission must keep its audit event")
	}
	var status protocol.MissionStatus
	waitFor(t, 3*time.Second, "mission_status frame on the wire", func() bool {
		for _, raw := range parseFrames(t, fb.snapshot())[protocol.FrameMissionStatus] {
			status = protocol.MissionStatus{}
			if err := json.Unmarshal(raw, &status); err != nil {
				t.Fatalf("mission_status is not valid JSON: %v", err)
			}
			return status.MissionID == missionID
		}
		return false
	})
	if status.State != "failed" {
		t.Fatalf("mission_status state = %q, want failed", status.State)
	}
	if status.Detail == "" {
		t.Fatal("mission_status must carry a detail explaining the unknown mission")
	}
}
