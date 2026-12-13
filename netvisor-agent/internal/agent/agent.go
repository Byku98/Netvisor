// Package agent wires everything together: the TLS listener NV dials
// (decision #11 — NV is the only initiator), the message loop, mission
// verification/execution and the keepalive watchdog (decision #12).
//
// The agent is a DUMB LISTENER: it never dials out, never self-starts, and
// generates no traffic beyond the capture itself and its own NV connection
// (design invariant).
package agent

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"net"
	"os"
	"sync"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/allowlist"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/audit"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/capability"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/config"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/signature"
)

// Deps are the wired collaborators (injectable for tests).
type Deps struct {
	Cfg      *config.Config
	Allow    *allowlist.Manifest
	Verif    *signature.Verifier
	Identity string // own cert CN = host identity
	Version  string // agent software version
	Audit    *audit.Logger
	Caps     func() capability.Sheet // passive capability collection
	Open     OpenFunc                // capture opener (Linux AF_PACKET)
	Now      func() time.Time
}

// frameSink multiplexes all mission writers onto the current NV connection.
type frameSink struct {
	mu    sync.Mutex
	enc   *protocol.Encoder
	alive bool
}

func (s *frameSink) attach(enc *protocol.Encoder) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.enc, s.alive = enc, true
}

func (s *frameSink) detach() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.alive = false
}

func (s *frameSink) send(t byte, payload []byte) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.alive {
		return fmt.Errorf("no NV connection")
	}
	return s.enc.WriteFrame(t, payload)
}

func (s *frameSink) sendJSON(t byte, v any) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.alive {
		return fmt.Errorf("no NV connection")
	}
	return s.enc.WriteJSON(t, v)
}

func (s *frameSink) isAlive() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.alive
}

// Agent is the running capture agent.
type Agent struct {
	d        Deps
	sink     frameSink
	mu       sync.Mutex
	missions map[string]*Mission
	active   int
	lastSeen time.Time // last frame from NV (watchdog input)
	acksMu   sync.Mutex
	acks     map[string]chan struct{}
	listener net.Listener
	closeOne sync.Once
}

// New builds an agent.
func New(d Deps) *Agent {
	if d.Now == nil {
		d.Now = time.Now
	}
	return &Agent{
		d:        d,
		missions: map[string]*Mission{},
		acks:     map[string]chan struct{}{},
	}
}

// Run serves until ctx is cancelled or the listener fails permanently.
func (a *Agent) Run(ctx context.Context, ln net.Listener) error {
	a.mu.Lock()
	a.listener = ln
	a.mu.Unlock()
	a.d.Audit.Log("agent_start", "", a.d.Identity)

	// Unblock Accept when ctx is cancelled.
	go func() {
		<-ctx.Done()
		_ = ln.Close()
	}()

	// Orphan-buffer janitor: expires undelivered chunks of dead missions.
	janitorStop := make(chan struct{})
	defer close(janitorStop)
	go a.janitorLoop(janitorStop)

	for {
		conn, err := ln.Accept()
		if err != nil {
			select {
			case <-ctx.Done():
				a.shutdown()
				return nil
			default:
			}
			a.shutdown()
			return fmt.Errorf("accept: %w", err)
		}
		select {
		case <-ctx.Done():
			conn.Close()
			a.shutdown()
			return nil
		default:
		}
		// One NV connection at a time (dumb listener): a second connection
		// is politely refused; the watchdog handles dead connections.
		if a.sink.isAlive() {
			a.d.Audit.Log("second_connection_refused", "", conn.RemoteAddr().String())
			writeErrorFrame(conn, "busy", "agent already has an NV connection")
			conn.Close()
			continue
		}
		go a.handleConn(ctx, conn)
	}
}

func writeErrorFrame(conn net.Conn, code, detail string) {
	_ = protocol.NewEncoder(conn).WriteJSON(protocol.FrameError,
		protocol.ErrorMessage{Type: "error", Code: code, Detail: detail})
}

// TLSServerConfig builds the TLS 1.3-only server configuration with
// mandatory, CA-verified client certs (mTLS both directions, decision #13.1).
func TLSServerConfig(cfg *config.Config) (*tls.Config, error) {
	cert, err := tls.LoadX509KeyPair(cfg.CertFile, cfg.KeyFile)
	if err != nil {
		return nil, fmt.Errorf("load agent cert/key: %w", err)
	}
	caPEM, err := os.ReadFile(cfg.CAFile)
	if err != nil {
		return nil, fmt.Errorf("read CA cert: %w", err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(caPEM) {
		return nil, fmt.Errorf("CA file %s contains no usable certificates", cfg.CAFile)
	}
	return &tls.Config{
		Certificates: []tls.Certificate{cert},
		ClientAuth:   tls.RequireAndVerifyClientCert,
		ClientCAs:    pool,
		MinVersion:   tls.VersionTLS13,
	}, nil
}

// IdentityFromCert derives the host identity (own cert CN).
func IdentityFromCert(cfg *config.Config) (string, error) {
	cert, err := tls.LoadX509KeyPair(cfg.CertFile, cfg.KeyFile)
	if err != nil {
		return "", err
	}
	leaf, err := x509.ParseCertificate(cert.Certificate[0])
	if err != nil {
		return "", err
	}
	return leaf.Subject.CommonName, nil
}

// shutdown cancels every mission.
func (a *Agent) shutdown() {
	a.closeOne.Do(func() {
		a.mu.Lock()
		missions := make([]*Mission, 0, len(a.missions))
		for _, m := range a.missions {
			missions = append(missions, m)
		}
		a.mu.Unlock()
		for _, m := range missions {
			m.cancel("agent_shutdown")
		}
		a.d.Audit.Log("agent_stop", "", a.d.Identity)
	})
}

// janitorLoop expires orphaned missions' buffers after orphan_buffer_seconds.
func (a *Agent) janitorLoop(stop <-chan struct{}) {
	ticker := time.NewTicker(30 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-stop:
			return
		case <-ticker.C:
			now := a.d.Now()
			a.mu.Lock()
			var expired []*Mission
			for _, m := range a.missions {
				if m.getState().Terminal() &&
					now.Sub(m.endedAt) > time.Duration(a.d.Cfg.OrphanBufferSeconds)*time.Second {
					expired = append(expired, m)
				}
			}
			for _, m := range expired {
				delete(a.missions, m.id)
			}
			a.mu.Unlock()
			for _, m := range expired {
				dropped := m.buf.Drain()
				a.d.Audit.Log("buffer_expired", m.id,
					fmt.Sprintf("dropped %d undelivered chunks", len(dropped)))
			}
		}
	}
}

// orphanAll is the watchdog trip action: stop all captures, retain buffers,
// mark missions orphaned (decision #12).
func (a *Agent) orphanAll(missed int) {
	a.d.Audit.Log("watchdog_tripped", "", fmt.Sprintf("%d missed pings", missed))
	a.mu.Lock()
	var running []*Mission
	for _, m := range a.missions {
		if s := m.getState(); s == StateRunning || s == StateStarting {
			running = append(running, m)
		}
	}
	a.mu.Unlock()
	for _, m := range running {
		m.cancel("orphaned")
	}
	a.sink.detach()
}

// onReconnect runs when a NEW NV connection attaches: parked chunks get a
// fresh delivery window (PROTOCOL.md §4 — ResetAttempts on reconnect).
func (a *Agent) onReconnect() {
	a.mu.Lock()
	missions := make([]*Mission, 0, len(a.missions))
	for _, m := range a.missions {
		missions = append(missions, m)
	}
	a.mu.Unlock()
	for _, m := range missions {
		if m.buf.Len() > 0 {
			m.buf.ResetAttempts()
			a.d.Audit.Log("buffer_reset", m.id,
				fmt.Sprintf("reconnect: %d buffered chunks un-parked", m.buf.Len()))
		}
	}
}

// stopMission handles the NV stop command (decision #12 killswitch).
func (a *Agent) stopMission(id string) {
	a.mu.Lock()
	m := a.missions[id]
	a.mu.Unlock()
	if m == nil {
		// Unknown mission: this agent restarted (or never had it). A bare
		// audit event would leave NV's task stuck in the slot-holding
		// "stopping" state forever, so ALSO report a terminal
		// mission_status(failed) — NV accepts a terminal status for a
		// stopping task (its downgrade guard) and frees the slot.
		// PROTOCOL.md §3: mission_status for an unknown mission.
		a.d.Audit.Log("mission_stop_unknown", id,
			"no such mission on this agent (restarted?)")
		_ = a.sink.sendJSON(protocol.FrameMissionStatus, protocol.MissionStatus{
			Type: "mission_status", MissionID: id, State: string(StateFailed),
			Detail: "mission unknown to this agent (agent restarted?)",
		})
		return
	}
	a.d.Audit.Log("mission_stop_requested", id, "")
	m.cancel("stopped")
}

// releaseMission handles the NV mission_release frame (two-phase start,
// issue #16): open the packet sources of the prepared mission now.
//
// A release for an unknown mission (the agent restarted since the offer,
// or the mission aborted already) keeps the audit event AND answers with
// a terminal mission_status(failed) — the same recovery as an unknown
// mission_stop (PROTOCOL.md §3), so NV's task slot frees instead of
// hanging in "starting" forever. A release for an already-released or
// terminal mission is an idempotent no-op (the release channel closes
// exactly once).
func (a *Agent) releaseMission(id string) {
	a.mu.Lock()
	m := a.missions[id]
	a.mu.Unlock()
	if m == nil {
		a.d.Audit.Log("mission_release_unknown", id,
			"no such mission on this agent (restarted?)")
		_ = a.sink.sendJSON(protocol.FrameMissionStatus, protocol.MissionStatus{
			Type: "mission_status", MissionID: id, State: string(StateFailed),
			Detail: "mission unknown to this agent (agent restarted?)",
		})
		return
	}
	a.d.Audit.Log("mission_release_requested", id, "")
	m.release()
}

// routeAck delivers a chunk ack to the waiting deliverer.
func (a *Agent) routeAck(missionID string, seq uint64) {
	key := ackKey(missionID, seq)
	a.acksMu.Lock()
	ch, ok := a.acks[key]
	if ok {
		delete(a.acks, key)
	}
	a.acksMu.Unlock()
	if ok {
		close(ch)
	}
}

// lastSeenTime returns the timestamp of the last frame received from NV
// (any frame on any connection refreshes it — the mission-scoped watchdog
// reads this).
func (a *Agent) lastSeenTime() time.Time {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.lastSeen
}

func ackKey(missionID string, seq uint64) string {
	return missionID + ":" + fmt.Sprint(seq)
}

// registerAck installs the ack waiter for mission/seq BEFORE the chunk
// frame goes on the wire; wait blocks until the ack, the timeout, or done.
func (a *Agent) registerAck(missionID string, seq uint64) (wait func(time.Duration) error, done func()) {
	key := ackKey(missionID, seq)
	ch := make(chan struct{})
	a.acksMu.Lock()
	a.acks[key] = ch
	a.acksMu.Unlock()
	wait = func(timeout time.Duration) error {
		select {
		case <-ch:
			return nil
		case <-time.After(timeout):
			return fmt.Errorf("ack timeout")
		}
	}
	done = func() {
		a.acksMu.Lock()
		delete(a.acks, key)
		a.acksMu.Unlock()
	}
	return wait, done
}
