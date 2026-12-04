package audit

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func TestAuditJSONLines(t *testing.T) {
	var buf bytes.Buffer
	l := New(&buf)
	l.SetClock(func() time.Time { return time.Date(2026, 12, 2, 10, 0, 0, 0, time.UTC) })

	if err := l.Log("mission_accept", "m-1", "ok"); err != nil {
		t.Fatalf("log: %v", err)
	}
	if err := l.Log("mission_refuse", "m-2", "filter_not_allowed"); err != nil {
		t.Fatalf("log: %v", err)
	}
	lines := strings.Split(strings.TrimSpace(buf.String()), "\n")
	if len(lines) != 2 {
		t.Fatalf("want 2 JSON lines, got %d", len(lines))
	}
	var ev Event
	if err := json.Unmarshal([]byte(lines[0]), &ev); err != nil {
		t.Fatalf("line 1 is not valid JSON: %v", err)
	}
	if ev.Event != "mission_accept" || ev.MissionID != "m-1" || ev.Detail != "ok" {
		t.Fatalf("event mismatch: %+v", ev)
	}
	if !strings.HasPrefix(ev.TS, "2026-12-02T10:00:00") {
		t.Fatalf("timestamp wrong: %s", ev.TS)
	}
}

func TestAuditFanout(t *testing.T) {
	var main, extra bytes.Buffer
	l := New(&main, &extra)
	_ = l.Log("mission_start", "m-1", "go")
	if !strings.Contains(main.String(), "mission_start") {
		t.Fatal("main sink missing event")
	}
	if !strings.Contains(extra.String(), "mission_start") {
		t.Fatal("extra sink (syslog) missing event")
	}
}

func TestAuditSurvivesBrokenExtraSink(t *testing.T) {
	var main bytes.Buffer
	l := New(&main, brokenWriter{})
	if err := l.Log("mission_stop", "m-1", "x"); err != nil {
		t.Fatalf("best-effort syslog failure must not fail the log: %v", err)
	}
	if !strings.Contains(main.String(), "mission_stop") {
		t.Fatal("main log must still receive the event")
	}
}

type brokenWriter struct{}

func (brokenWriter) Write([]byte) (int, error) { return 0, bytes.ErrTooLarge }
