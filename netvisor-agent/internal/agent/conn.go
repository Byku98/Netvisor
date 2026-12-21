package agent

import (
	"bufio"
	"context"
	"crypto/tls"
	"encoding/json"
	"net"
	"os"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
)

// handleConn runs one NV connection: hello, ping/pong, mission offers,
// stops and chunk acks.
//
// The connection does NOT own the keepalive watchdog: it only FEEDS it by
// refreshing the agent's last-seen timestamp on every received frame. The
// watchdog is mission-scoped (owned by the mission runner, decision #12),
// so a lost TCP connection cannot stop the watchdog and let captures run
// on — a dead connection simply stops refreshing, and the missions orphan
// ~15 s later. On attach, buffered chunks get a fresh delivery window.
func (a *Agent) handleConn(ctx context.Context, conn net.Conn) {
	defer conn.Close()
	tlsConn, ok := conn.(*tls.Conn)
	if !ok {
		a.d.Audit.Log("non_tls_connection", "", "agent listener must be TLS-wrapped")
		return
	}
	// Force the handshake so peer certificates are available now.
	if err := tlsConn.HandshakeContext(ctx); err != nil {
		a.d.Audit.Log("tls_handshake_failed", "", err.Error())
		return
	}
	state := tlsConn.ConnectionState()
	nvCN := ""
	if len(state.PeerCertificates) > 0 {
		nvCN = state.PeerCertificates[0].Subject.CommonName
	}

	enc := protocol.NewEncoder(conn)
	a.sink.attach(enc)
	defer a.sink.detach()
	a.onReconnect()

	// Hello: identity + version + capability sheet (decision #9).
	// hostname is the OS hostname for display (issue #39); an error
	// leaves it empty and the field is omitted (old NV compatibility).
	hostname, _ := os.Hostname()
	hello := protocol.Hello{
		Type:         "hello",
		Protocol:     protocol.ProtocolVersion,
		AgentID:      a.d.Identity,
		Version:      a.d.Version,
		Hostname:     hostname,
		Capabilities: a.d.Caps(),
	}
	if err := a.sink.sendJSON(protocol.FrameHello, hello); err != nil {
		a.d.Audit.Log("hello_failed", "", err.Error())
		return
	}

	a.mu.Lock()
	a.lastSeen = a.d.Now()
	a.mu.Unlock()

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

		case protocol.FrameMissionRelease:
			var m protocol.MissionRelease
			if err := json.Unmarshal(payload, &m); err != nil {
				a.sendError("bad_request", "mission_release: "+err.Error())
				return
			}
			a.releaseMission(m.MissionID)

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
