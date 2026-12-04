package agent

import (
	"crypto/ed25519"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/allowlist"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/audit"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/capability"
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
// never reached here (refusal paths only), so this runs on Windows too.
type harness struct {
	ag     *Agent
	priv   ed25519.PrivateKey
	audit  *syncBuffer
	panics string // path of the panic file (empty = disabled)
	now    time.Time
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
		Open: nil, // refusal tests never open an interface
		Now:  func() time.Time { return h.now },
	})
	// Point the panic file at the harness path.
	ag.d.Cfg.PanicFile = h.panics
	h.ag = ag
	return h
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
		WindowStart:  h.now.UTC().Format(time.RFC3339),
		WindowEnd:    h.now.Add(5 * time.Minute).UTC().Format(time.RFC3339),
		MaxBytes:     1 << 20,
		ChunkSeconds: 5,
		IssuedAt:     h.now.UTC().Format(time.RFC3339),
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

func TestOfferRefusesExcessiveLimits(t *testing.T) {
	h := newHarness(t)
	m := h.signedMission(func(p *protocol.MissionPayload) {
		p.WindowEnd = h.now.Add(2 * time.Hour).UTC().Format(time.RFC3339)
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
		p.WindowEnd = h.now.Add(-time.Minute).UTC().Format(time.RFC3339)
	})
	h.ag.offer(m, "netvisor-mission-service")
	if !h.audit.contains("window") {
		t.Fatal("expired window must be refused")
	}
}
