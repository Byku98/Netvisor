package protocol

import (
	"bytes"
	"encoding/json"
	"testing"
)

func TestFrameRoundtripEveryType(t *testing.T) {
	var buf bytes.Buffer
	enc := NewEncoder(&buf)
	dec := NewDecoder(&buf)

	messages := []struct {
		t    byte
		json any
	}{
		{FrameHello, Hello{Type: "hello", Protocol: 1, AgentID: "host-a", Version: "1.0.0", Hostname: "host-a.lab"}},
		{FramePing, Ping{Type: "ping", Seq: 7, TS: "2026-12-02T10:00:00Z"}},
		{FramePong, Pong{Type: "pong", Seq: 7, TS: "2026-12-02T10:00:00Z"}},
		{FrameMission, Mission{Type: "mission", Sig: "AAA=", KeyID: "nv-1",
			Payload: MissionPayload{MissionID: "m1", Host: "host-a", Filter: Filter{Proto: "tcp", Ports: []int{443}}}}},
		{FrameMissionAccept, MissionAccept{Type: "mission_accept", MissionID: "m1"}},
		{FrameMissionRefuse, MissionRefuse{Type: "mission_refuse", MissionID: "m1", Code: "busy", Detail: "x"}},
		{FrameMissionStop, MissionStop{Type: "mission_stop", MissionID: "m1"}},
		{FrameMissionStatus, MissionStatus{Type: "mission_status", MissionID: "m1", State: "running", Packets: 9}},
		{FrameMissionComplete, MissionComplete{Type: "mission_complete", MissionID: "m1", State: "completed"}},
		{FrameChunkAck, ChunkAck{Type: "chunk_ack", MissionID: "m1", Seq: 3}},
		{FrameError, ErrorMessage{Type: "error", Code: "bad_request", Detail: "nope"}},
	}

	for _, m := range messages {
		if err := enc.WriteJSON(m.t, m.json); err != nil {
			t.Fatalf("write %s: %v", FrameName(m.t), err)
		}
		tt, payload, err := dec.ReadFrame()
		if err != nil {
			t.Fatalf("read %s: %v", FrameName(m.t), err)
		}
		if tt != m.t {
			t.Fatalf("type mismatch: got %s want %s", FrameName(tt), FrameName(m.t))
		}
		if !bytes.Contains(payload, []byte(`"type"`)) {
			t.Fatalf("%s payload missing type field", FrameName(m.t))
		}
	}
}

func TestHelloHostnameRoundtripAndOmitEmpty(t *testing.T) {
	raw, err := json.Marshal(Hello{Type: "hello", Protocol: 1, AgentID: "host-a",
		Version: "1.0.0", Hostname: "host-a.lab"})
	if err != nil {
		t.Fatal(err)
	}
	var decoded Hello
	if err := json.Unmarshal(raw, &decoded); err != nil {
		t.Fatal(err)
	}
	if decoded.Hostname != "host-a.lab" {
		t.Fatalf("hostname roundtrip mismatch: got %q", decoded.Hostname)
	}

	empty, err := json.Marshal(Hello{Type: "hello", Protocol: 1, AgentID: "host-a", Version: "1.0.0"})
	if err != nil {
		t.Fatal(err)
	}
	if bytes.Contains(empty, []byte(`"hostname"`)) {
		t.Fatalf("empty hostname must be omitted from hello JSON: %s", empty)
	}
}

func TestFrameSizeLimits(t *testing.T) {
	var buf bytes.Buffer
	enc := NewEncoder(&buf)
	if err := enc.WriteFrame(FrameChunk, make([]byte, MaxFrameSize)); err == nil {
		t.Fatal("oversized frame must be rejected by the encoder")
	}
}

func TestChunkPayloadRoundtrip(t *testing.T) {
	data := []byte{0xd4, 0xc3, 0xb2, 0xa1, 0x01, 0x02, 0x03}
	raw, err := EncodeChunkPayload("mission-42", 7, data)
	if err != nil {
		t.Fatal(err)
	}
	id, seq, got, err := DecodeChunkPayload(raw)
	if err != nil {
		t.Fatal(err)
	}
	if id != "mission-42" || seq != 7 || !bytes.Equal(got, data) {
		t.Fatalf("roundtrip mismatch: id=%q seq=%d data=%v", id, seq, got)
	}
}

func TestChunkPayloadErrors(t *testing.T) {
	if _, err := EncodeChunkPayload("", 1, nil); err == nil {
		t.Fatal("empty mission id must be rejected")
	}
	if _, _, _, err := DecodeChunkPayload([]byte{3, 'a'}); err == nil {
		t.Fatal("truncated payload must be rejected")
	}
	if _, _, _, err := DecodeChunkPayload([]byte{0}); err == nil {
		t.Fatal("too-short payload must be rejected")
	}
}

func TestFrameNameCoverage(t *testing.T) {
	for _, tt := range []byte{FrameHello, FramePing, FramePong, FrameMission,
		FrameMissionAccept, FrameMissionRefuse, FrameMissionStop, FrameMissionStatus,
		FrameMissionComplete, FrameChunk, FrameChunkAck, FrameError} {
		if FrameName(tt) == "" || bytes.Contains([]byte(FrameName(tt)), []byte("unknown")) {
			t.Errorf("frame 0x%02x unnamed", tt)
		}
	}
}
