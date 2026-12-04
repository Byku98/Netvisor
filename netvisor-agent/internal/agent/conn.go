package agent

import (
	"bufio"
	"context"
	"crypto/tls"
	"encoding/json"
	"net"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/watchdog"
)

// handleConn runs one NV connection: hello, ping/pong, mission offers,
// stops and chunk acks. The keepalive watchdog (decision #12) runs against
// the time of the last received frame.
func (a *Agent) handleConn(ctx context.Context, conn net.Conn) {
	defer conn.Close()
	if tlsConn, ok := conn.(*tls.Conn); ok {
		// Force the handshake so peer certificates are available now.
		if err := tlsConn.HandshakeContext(ctx); err != nil {
			a.d.Audit.Log("tls_handshake_failed", "", err.Error())
			return
		}
	}
	state := conn.(*tls.Conn).ConnectionState()
	nvCN := ""
	if len(state.PeerCertificates) > 0 {
		nvCN = state.PeerCertificates[0].Subject.CommonName
	}

	enc := protocol.NewEncoder(conn)
	a.sink.attach(enc)
	defer a.sink.detach()

	// Hello: identity + version + capability sheet (decision #9).
	caps := a.d.Caps()
	hello := protocol.Hello{
		Type:         "hello",
		Protocol:     protocol.ProtocolVersion,
		AgentID:      a.d.Identity,
		Version:      a.d.Version,
		Capabilities: caps,
	}
	if err := a.sink.sendJSON(protocol.FrameHello, hello); err != nil {
		a.d.Audit.Log("hello_failed", "", err.Error())
		return
	}

	now := a.d.Now()
	a.mu.Lock()
	a.lastSeen = now
	a.mu.Unlock()

	// Keepalive watchdog: 3 missed ping intervals -> orphan everything.
	policy := watchdog.Policy{
		Interval: time.Duration(a.d.Cfg.HeartbeatIntervalSeconds) * time.Second,
		Missed:   a.d.Cfg.MissedPings,
	}
	loop := &watchdog.Loop{
		Policy: policy,
		Now:    a.d.Now,
		LastSeen: func() time.Time {
			a.mu.Lock()
			defer a.mu.Unlock()
			return a.lastSeen
		},
		OnTrip: func(missed int) { a.orphanAll(missed) },
	}
	wdStop := make(chan struct{})
	wdDone := make(chan struct{})
	go func() {
		defer close(wdDone)
		loop.Run(wdStop)
	}()
	// Deferral order matters (LIFO): 1) stop the watchdog (it exits
	// promptly), 2) wait for it, 3) detach the sink so a reconnecting NV
	// is not blocked by the dead connection, 4) close the socket.
	defer close(wdStop)
	defer func() { <-wdDone }()
	defer a.sink.detach()
	defer conn.Close()

	dec := protocol.NewDecoder(bufio.NewReader(conn))
	for {
		t, payload, err := dec.ReadFrame()
		if err != nil {
			a.d.Audit.Log("connection_closed", "", err.Error())
			return
		}
		a.mu.Lock()
		a.lastSeen = a.d.Now()
		a.mu.Unlock()

		switch t {
		case protocol.FramePing:
			var m protocol.Ping
			if err := json.Unmarshal(payload, &m); err != nil {
				a.sendError("bad_request", "ping: "+err.Error())
				return
			}
			if err := a.sink.sendJSON(protocol.FramePong, protocol.Pong{
				Type: "pong", Seq: m.Seq, TS: a.d.Now().UTC().Format(time.RFC3339),
			}); err != nil {
				return
			}

		case protocol.FrameMission:
			var m protocol.Mission
			if err := json.Unmarshal(payload, &m); err != nil {
				a.d.Audit.Log("mission_bad_frame", "", err.Error())
				a.sendError("bad_request", "mission: "+err.Error())
				return
			}
			a.offer(m, nvCN)

		case protocol.FrameMissionStop:
			var m protocol.MissionStop
			if err := json.Unmarshal(payload, &m); err != nil {
				a.sendError("bad_request", "mission_stop: "+err.Error())
				return
			}
			a.stopMission(m.MissionID)

		case protocol.FrameChunkAck:
			var m protocol.ChunkAck
			if err := json.Unmarshal(payload, &m); err != nil {
				a.sendError("bad_request", "chunk_ack: "+err.Error())
				return
			}
			a.routeAck(m.MissionID, m.Seq)

		case protocol.FrameError:
			var m protocol.ErrorMessage
			_ = json.Unmarshal(payload, &m)
			a.d.Audit.Log("nv_error", "", m.Code+": "+m.Detail)

		default:
			a.d.Audit.Log("unknown_frame", "", protocol.FrameName(t))
			a.sendError("bad_request", "unknown frame type "+protocol.FrameName(t))
			return
		}
	}
}

// sendError writes an error frame through the locked sink (never directly
// to the socket — concurrent mission writers share this connection).
func (a *Agent) sendError(code, detail string) {
	_ = a.sink.sendJSON(protocol.FrameError, protocol.ErrorMessage{
		Type: "error", Code: code, Detail: detail,
	})
}

// touch updates the keepalive timestamp (used by tests via loop.LastSeen).
func (a *Agent) touch() {
	a.mu.Lock()
	a.lastSeen = a.d.Now()
	a.mu.Unlock()
}
