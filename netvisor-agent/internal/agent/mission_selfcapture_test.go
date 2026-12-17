package agent

// Self-capture exclusion tests (issue #78): the agent must never capture its
// own NetVisor transport. The exclusion itself lives in the capture package
// (issue #18: SelfPort, keyed on the agent's own TLS listen port); these
// tests pin the AGENT-layer wiring: filter composition carries the listen
// port for explicit filters and capture_all alike, the opener receives the
// exclusion-carrying BPF program, and an unknown listen port degrades to the
// pre-exclusion behavior without failing the mission.

import (
	"reflect"
	"sync"
	"testing"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/allowlist"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/capture"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
)

// openRecorder installs a capture opener that records the OpenOptions of
// every source it hands out (the BPF program attached at open time).
type openRecorder struct {
	mu   sync.Mutex
	opts []capture.OpenOptions
}

func (r *openRecorder) install(h *harness) {
	h.ag.d.Open = func(name string, opts capture.OpenOptions) (PacketSource, error) {
		r.mu.Lock()
		r.opts = append(r.opts, opts)
		r.mu.Unlock()
		src := newFakeSource(name)
		h.sourcesMu.Lock()
		h.sources = append(h.sources, src)
		h.sourcesMu.Unlock()
		return src, nil
	}
}

func (r *openRecorder) snapshot() []capture.OpenOptions {
	r.mu.Lock()
	defer r.mu.Unlock()
	return append([]capture.OpenOptions(nil), r.opts...)
}

// waitOpen waits for exactly n capture sources to be opened and returns
// their recorded OpenOptions.
func (r *openRecorder) waitOpen(t *testing.T, n int) []capture.OpenOptions {
	t.Helper()
	waitFor(t, 3*time.Second, "capture source open", func() bool {
		return len(r.snapshot()) == n
	})
	return r.snapshot()
}

// TestCaptureFilterFromCarriesListenPort pins the single conversion point:
// the agent's listen port rides into capture.Filter.SelfPort for every
// filter shape, never into protocol.Filter (the signed payload), and 0
// (unknown port) stays 0.
func TestCaptureFilterFromCarriesListenPort(t *testing.T) {
	explicit := captureFilterFrom(protocol.Filter{Proto: "tcp", Ports: []int{443}, Hosts: []string{"10.0.0.5"}}, 7600)
	wantExplicit := capture.Filter{Proto: "tcp", Ports: []int{443}, Hosts: []string{"10.0.0.5"}, SelfPort: 7600}
	if !reflect.DeepEqual(explicit, wantExplicit) {
		t.Fatalf("explicit filter composition = %+v, want %+v", explicit, wantExplicit)
	}
	all := captureFilterFrom(protocol.Filter{Proto: "any", CaptureAll: true}, 7600)
	wantAll := capture.Filter{Proto: "any", CaptureAll: true, SelfPort: 7600}
	if !reflect.DeepEqual(all, wantAll) {
		t.Fatalf("capture_all filter composition = %+v, want %+v", all, wantAll)
	}
	unknown := captureFilterFrom(protocol.Filter{Proto: "any", CaptureAll: true}, 0)
	if unknown.SelfPort != 0 {
		t.Fatalf("unknown listen port must leave SelfPort 0, got %d", unknown.SelfPort)
	}
}

// TestListenPortFromConfigFlowsIntoFilter: a non-default listen_addr port
// reaches the mission filter through the config seam (guards against
// hardcoding the 7600 default in the agent wiring).
func TestListenPortFromConfigFlowsIntoFilter(t *testing.T) {
	h := newHarness(t)
	h.ag.d.Cfg.ListenAddr = "0.0.0.0:9443"
	if got := h.ag.d.Cfg.ListenPort(); got != 9443 {
		t.Fatalf("ListenPort() = %d, want 9443", got)
	}
	ms := h.ag.newMission(protocol.Mission{Payload: h.missionPayload(nil)})
	if ms.filter.SelfPort != 9443 {
		t.Fatalf("mission filter SelfPort = %d, want 9443 from listen_addr", ms.filter.SelfPort)
	}
}

// TestUnfilteredMissionAttachesSelfCaptureExclusion: a capture_all mission
// still attaches a BPF program whose only job is the self-traffic exclusion
// (the kernel drops the agent's own chunk stream before it is captured), and
// the mission's composed filter carries the listen port.
func TestUnfilteredMissionAttachesSelfCaptureExclusion(t *testing.T) {
	h := newHarness(t)
	h.ag.d.Allow = &allowlist.Manifest{
		ApprovedPorts:          []int{443},
		ApprovedInterfaces:     []string{"eth0"},
		AllowUnfilteredCapture: true,
	}
	rec := &openRecorder{}
	rec.install(h)

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Filter = protocol.Filter{Proto: "any", CaptureAll: true}
	})
	opts := rec.waitOpen(t, 1)

	listenPort := h.ag.d.Cfg.ListenPort()
	if listenPort != 7600 {
		t.Fatalf("default config listen port = %d, want 7600", listenPort)
	}
	want, err := capture.Compile(capture.Filter{Proto: "any", CaptureAll: true, SelfPort: listenPort}, h.ag.d.Cfg.Snaplen)
	if err != nil {
		t.Fatalf("compile expected exclusion program: %v", err)
	}
	if len(want) <= 1 {
		t.Fatalf("capture_all with self-port must compile the exclusion program, got %d insns", len(want))
	}
	if !reflect.DeepEqual(opts[0].Filter, want) {
		t.Fatalf("capture_all open filter = %+v, want exclusion program %+v", opts[0].Filter, want)
	}
	plain, err := capture.Compile(capture.Filter{Proto: "any", CaptureAll: true}, h.ag.d.Cfg.Snaplen)
	if err != nil {
		t.Fatalf("compile plain capture_all: %v", err)
	}
	if reflect.DeepEqual(opts[0].Filter, plain) {
		t.Fatal("capture_all open filter must not be the pre-exclusion accept-all program")
	}
	ms := h.ag.missions[testMissionID]
	if ms == nil || ms.filter.SelfPort != listenPort || !ms.filter.CaptureAll {
		t.Fatalf("mission filter = %+v, want capture_all with SelfPort=%d", ms, listenPort)
	}

	h.ag.stopMission(testMissionID)
	waitMissionState(t, h, StateStopped)
}

// TestExplicitFilterMissionAttachesSelfCaptureExclusion: an explicit filter
// mission's attached BPF program is the filter program PLUS the exclusion
// legs (never the pre-exclusion program).
func TestExplicitFilterMissionAttachesSelfCaptureExclusion(t *testing.T) {
	h := newHarness(t)
	rec := &openRecorder{}
	rec.install(h)

	acceptAndRelease(t, h, nil) // default payload: tcp port 443
	opts := rec.waitOpen(t, 1)

	listenPort := h.ag.d.Cfg.ListenPort()
	want, err := capture.Compile(capture.Filter{Proto: "tcp", Ports: []int{443}, SelfPort: listenPort}, h.ag.d.Cfg.Snaplen)
	if err != nil {
		t.Fatalf("compile expected exclusion program: %v", err)
	}
	if !reflect.DeepEqual(opts[0].Filter, want) {
		t.Fatalf("explicit open filter = %+v, want %+v", opts[0].Filter, want)
	}
	without, err := capture.Compile(capture.Filter{Proto: "tcp", Ports: []int{443}}, h.ag.d.Cfg.Snaplen)
	if err != nil {
		t.Fatalf("compile plain explicit filter: %v", err)
	}
	if reflect.DeepEqual(opts[0].Filter, without) {
		t.Fatal("explicit open filter must include the self-exclusion legs")
	}
	ms := h.ag.missions[testMissionID]
	if ms == nil || ms.filter.SelfPort != listenPort {
		t.Fatalf("mission filter = %+v, want SelfPort=%d", ms, listenPort)
	}

	h.ag.stopMission(testMissionID)
	waitMissionState(t, h, StateStopped)
}

// TestMissionWithoutListenPortDegradesGracefully: when the agent cannot
// derive its listen port (unparsable listen_addr — which fails at listener
// startup in production) the exclusion is disabled instead of guessed:
// capture_all opens with no program (the pre-exclusion accept-all path),
// an explicit filter attaches the pre-exclusion program, and the mission
// still opens and runs.
func TestMissionWithoutListenPortDegradesGracefully(t *testing.T) {
	// capture_all: no filter program attached.
	h := newHarness(t)
	h.ag.d.Cfg.ListenAddr = "no-port-here"
	if p := h.ag.d.Cfg.ListenPort(); p != 0 {
		t.Fatalf("ListenPort(%q) = %d, want 0", h.ag.d.Cfg.ListenAddr, p)
	}
	h.ag.d.Allow = &allowlist.Manifest{
		ApprovedPorts:          []int{443},
		ApprovedInterfaces:     []string{"eth0"},
		AllowUnfilteredCapture: true,
	}
	rec := &openRecorder{}
	rec.install(h)

	acceptAndRelease(t, h, func(p *protocol.MissionPayload) {
		p.Filter = protocol.Filter{Proto: "any", CaptureAll: true}
	})
	opts := rec.waitOpen(t, 1)
	if opts[0].Filter != nil {
		t.Fatalf("capture_all without a known listen port must attach no program, got %+v", opts[0].Filter)
	}
	if ms := h.ag.missions[testMissionID]; ms == nil || ms.filter.SelfPort != 0 || !ms.filter.CaptureAll {
		t.Fatalf("mission filter = %+v, want capture_all with SelfPort=0", ms)
	}
	h.ag.stopMission(testMissionID)
	waitMissionState(t, h, StateStopped)

	// explicit filter: the pre-exclusion program is attached unchanged.
	h2 := newHarness(t)
	h2.ag.d.Cfg.ListenAddr = "no-port-here"
	rec2 := &openRecorder{}
	rec2.install(h2)

	acceptAndRelease(t, h2, nil)
	opts2 := rec2.waitOpen(t, 1)
	want, err := capture.Compile(capture.Filter{Proto: "tcp", Ports: []int{443}}, h2.ag.d.Cfg.Snaplen)
	if err != nil {
		t.Fatalf("compile plain explicit filter: %v", err)
	}
	if !reflect.DeepEqual(opts2[0].Filter, want) {
		t.Fatalf("explicit open filter without known listen port = %+v, want %+v", opts2[0].Filter, want)
	}
	if ms := h2.ag.missions[testMissionID]; ms == nil || ms.filter.SelfPort != 0 {
		t.Fatalf("mission filter = %+v, want SelfPort=0", ms)
	}
	h2.ag.stopMission(testMissionID)
	waitMissionState(t, h2, StateStopped)
}
