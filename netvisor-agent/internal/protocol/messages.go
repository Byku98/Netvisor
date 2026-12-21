package protocol

import (
	"encoding/binary"
	"encoding/json"
	"fmt"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/capability"
)

// Protocol version. The hello message carries it; a mismatch is fatal and
// reported via the error frame before close.
const ProtocolVersion = 1

// Frame types. Control messages are JSON; 0x20 (chunk) is a binary frame.
const (
	FrameHello           byte = 0x01
	FramePing            byte = 0x02
	FramePong            byte = 0x03
	FrameMission         byte = 0x10
	FrameMissionAccept   byte = 0x11
	FrameMissionRefuse   byte = 0x12
	FrameMissionStop     byte = 0x13
	FrameMissionStatus   byte = 0x14
	FrameMissionComplete byte = 0x15
	// FrameMissionRelease (two-phase synchronized start): NV -> agent
	// after the arm phase — the agent opens its packet sources on receipt.
	// mTLS-authenticated but NOT ed25519-signed: the signed offer already
	// authorized the mission's window/limits; the release only picks the
	// start moment and the connection's peer-CN check authenticates the
	// sender (PROTOCOL.md §3b).
	FrameMissionRelease byte = 0x16
	FrameChunk          byte = 0x20
	FrameChunkAck       byte = 0x21
	FrameError          byte = 0x30
)

// FrameName maps frame types to stable names (logs, tests, PROTOCOL.md).
func FrameName(t byte) string {
	switch t {
	case FrameHello:
		return "hello"
	case FramePing:
		return "ping"
	case FramePong:
		return "pong"
	case FrameMission:
		return "mission"
	case FrameMissionAccept:
		return "mission_accept"
	case FrameMissionRefuse:
		return "mission_refuse"
	case FrameMissionStop:
		return "mission_stop"
	case FrameMissionStatus:
		return "mission_status"
	case FrameMissionComplete:
		return "mission_complete"
	case FrameMissionRelease:
		return "mission_release"
	case FrameChunk:
		return "chunk"
	case FrameChunkAck:
		return "chunk_ack"
	case FrameError:
		return "error"
	default:
		return fmt.Sprintf("unknown(0x%02x)", t)
	}
}

// JSON message envelopes. Every JSON message has a "type" string equal to
// FrameName of its frame type, as a redundancy check for debugging.

// Hello is the first message the agent sends after the TLS handshake.
type Hello struct {
	Type         string           `json:"type"`
	Protocol     int              `json:"protocol"`
	AgentID      string           `json:"agent_id"`           // own cert CN = host identity
	Version      string           `json:"version"`            // agent software version
	Hostname     string           `json:"hostname,omitempty"` // OS hostname, display-only (issue #39); additive v1
	Capabilities capability.Sheet `json:"capabilities"`
}

// Ping is sent by NV; the agent answers with Pong carrying the same Seq.
type Ping struct {
	Type string `json:"type"`
	Seq  int64  `json:"seq"`
	TS   string `json:"ts"` // NV clock, informational
}

type Pong struct {
	Type string `json:"type"`
	Seq  int64  `json:"seq"`
	TS   string `json:"ts"` // agent clock, informational
}

// Filter is the STRUCTURED capture filter (see PROTOCOL.md for why v1 does
// not accept free-form BPF text). Semantics: a packet is captured iff
// (proto matches OR proto=="any") AND (dst or src port ∈ Ports, when
// Ports non-empty) AND (src or dst host ∈ Hosts, when Hosts non-empty).
// CaptureAll=true means "everything on this interface" and is separately
// gated by the allowlist and agent config.
type Filter struct {
	Proto      string   `json:"proto"`           // "tcp" | "udp" | "any"
	Ports      []int    `json:"ports,omitempty"` // 1..65535
	Hosts      []string `json:"hosts,omitempty"` // single-family IP list (v4 or v6)
	CaptureAll bool     `json:"capture_all,omitempty"`
}

// MissionPayload is the exact byte-range covered by the NV ed25519
// signature: the canonical JSON encoding of this struct (see
// internal/signature and PROTOCOL.md §signature).
type MissionPayload struct {
	MissionID    string   `json:"mission_id"`    // UUID chosen by NV
	Host         string   `json:"host"`          // target agent's cert CN
	Owner        string   `json:"owner"`         // NV user (from JWT)
	Reason       string   `json:"reason"`        // mandatory free text
	Interfaces   []string `json:"interfaces"`    // agent host interfaces to capture
	Filter       Filter   `json:"filter"`        // structured filter for THIS host
	WindowStart  string   `json:"window_start"`  // RFC3339 UTC, "" = now
	WindowEnd    string   `json:"window_end"`    // RFC3339 UTC, hard end
	MaxBytes     int64    `json:"max_bytes"`     // bundled pcap byte cap for this host
	ChunkSeconds int      `json:"chunk_seconds"` // cadence override (must be >=1, <= agent max)
	IssuedAt     string   `json:"issued_at"`     // RFC3339 UTC
}

// Mission is the signed offer (NV -> agent).
type Mission struct {
	Type    string         `json:"type"`
	Payload MissionPayload `json:"payload"`
	Sig     string         `json:"sig"`    // base64 ed25519 over canonical payload
	KeyID   string         `json:"key_id"` // informational; agent pins the key
}

// MissionAccept / MissionRefuse (agent -> NV). Refuse carries a stable code.
type MissionAccept struct {
	Type      string `json:"type"`
	MissionID string `json:"mission_id"`
}

// Refusal codes: bad_signature, bad_host, panic_file, window, limits,
// busy, unknown_interface, filter_not_allowed, unfiltered_capture,
// bad_request, internal.
type MissionRefuse struct {
	Type      string `json:"type"`
	MissionID string `json:"mission_id"`
	Code      string `json:"code"`
	Detail    string `json:"detail"`
}

// MissionStop (NV -> agent): graceful stop, flush + deliver what is buffered.
type MissionStop struct {
	Type      string `json:"type"`
	MissionID string `json:"mission_id"`
}

// MissionRelease (NV -> agent, two-phase start): open the packet sources
// of the prepared mission now. Answered only indirectly — the mission's
// first mission_status(running) frame is the confirmation. A release for
// an unknown mission keeps its audit event AND answers with a terminal
// mission_status(failed) (same recovery as mission_stop).
type MissionRelease struct {
	Type      string `json:"type"`
	MissionID string `json:"mission_id"`
}

// MissionStatus (agent -> NV), sent on every state transition.
// States: running, completed, stopped, orphaned, failed.
type MissionStatus struct {
	Type           string `json:"type"`
	MissionID      string `json:"mission_id"`
	State          string `json:"state"`
	Detail         string `json:"detail,omitempty"`
	Packets        uint64 `json:"packets"`
	Bytes          uint64 `json:"bytes"` // uncompressed captured bytes
	ChunksSent     uint64 `json:"chunks_sent"`
	ChunksAcked    uint64 `json:"chunks_acked"`
	ChunksBuffered int    `json:"chunks_buffered"`
	ChunksDropped  uint64 `json:"chunks_dropped"`
}

// MissionComplete is the FINAL message of a finished mission (Branch 2's
// finalization signal), carrying the closing stats.
type MissionComplete struct {
	Type          string `json:"type"`
	MissionID     string `json:"mission_id"`
	State         string `json:"state"`
	Detail        string `json:"detail,omitempty"`
	Packets       uint64 `json:"packets"`
	Bytes         uint64 `json:"bytes"` // uncompressed captured bytes
	ChunksSent    uint64 `json:"chunks_sent"`
	ChunksDropped uint64 `json:"chunks_dropped"`
}

// ChunkAck (NV -> agent): ack-then-delete — the agent frees the chunk only
// after this message (decision #16).
type ChunkAck struct {
	Type      string `json:"type"`
	MissionID string `json:"mission_id"`
	Seq       uint64 `json:"seq"`
}

// ErrorMessage (either direction) precedes a protocol-level close.
type ErrorMessage struct {
	Type   string `json:"type"`
	Code   string `json:"code"`
	Detail string `json:"detail"`
}

// Chunk payload (binary frame 0x20) layout:
//
//	+--------+--------------+----------+------------------+
//	| id len | mission id   | seq u32  | gzip pcap bytes  |
//	| u8     | id len bytes | big-end. | (rest of frame)  |
//	+--------+--------------+----------+------------------+
func EncodeChunkPayload(missionID string, seq uint64, data []byte) ([]byte, error) {
	if len(missionID) == 0 || len(missionID) > 255 {
		return nil, fmt.Errorf("mission id length %d out of range", len(missionID))
	}
	out := make([]byte, 0, 1+len(missionID)+4+len(data))
	out = append(out, byte(len(missionID)))
	out = append(out, missionID...)
	var seqBuf [4]byte
	binary.BigEndian.PutUint32(seqBuf[:], uint32(seq))
	out = append(out, seqBuf[:]...)
	out = append(out, data...)
	return out, nil
}

func DecodeChunkPayload(payload []byte) (missionID string, seq uint64, data []byte, err error) {
	if len(payload) < 5 {
		return "", 0, nil, fmt.Errorf("chunk payload too short: %d", len(payload))
	}
	idLen := int(payload[0])
	if 1+idLen+4 > len(payload) {
		return "", 0, nil, fmt.Errorf("chunk mission id overruns payload")
	}
	missionID = string(payload[1 : 1+idLen])
	seq = uint64(binary.BigEndian.Uint32(payload[1+idLen : 1+idLen+4]))
	data = payload[1+idLen+4:]
	return missionID, seq, data, nil
}

// JSON helpers over frames.

// WriteJSON marshals v and writes it as a frame of type t.
func (e *Encoder) WriteJSON(t byte, v any) error {
	raw, err := json.Marshal(v)
	if err != nil {
		return err
	}
	return e.WriteFrame(t, raw)
}
