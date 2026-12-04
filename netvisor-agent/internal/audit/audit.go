// Package audit implements the agent's append-only local audit log
// (decision #13.7): one JSON line per event, plus write-through to the
// host's syslog/journald on Linux.
package audit

import (
	"encoding/json"
	"io"
	"sync"
	"time"
)

// Event is one audit record. The JSON shape is stable; NV and host log
// pipelines may parse it.
type Event struct {
	TS        string `json:"ts"`         // RFC3339Nano, UTC
	Event     string `json:"event"`      // e.g. mission_accept, mission_refuse
	MissionID string `json:"mission_id"` // empty for agent-level events
	Detail    string `json:"detail"`
}

// Logger writes every event as a JSON line to the local append-only log and
// (optionally) to additional sinks such as syslog.
type Logger struct {
	mu    sync.Mutex
	out   io.Writer
	extra []io.Writer
	now   func() time.Time
}

// New builds a logger. out is the local audit file (opened append-only by
// the caller); extra sinks (syslog on Linux) receive the same line.
func New(out io.Writer, extra ...io.Writer) *Logger {
	return &Logger{out: out, extra: extra, now: time.Now}
}

// SetClock overrides the timestamp source (tests).
func (l *Logger) SetClock(now func() time.Time) { l.now = now }

// Log appends one event. It never panics and never blocks indefinitely: a
// failing audit sink is an integrity problem, so the error is returned to
// the caller (which decides whether it is fatal).
func (l *Logger) Log(event, missionID, detail string) error {
	ev := Event{
		TS:        l.now().UTC().Format(time.RFC3339Nano),
		Event:     event,
		MissionID: missionID,
		Detail:    detail,
	}
	line, err := json.Marshal(ev)
	if err != nil {
		return err
	}
	line = append(line, '\n')

	l.mu.Lock()
	defer l.mu.Unlock()
	if l.out != nil {
		if _, err := l.out.Write(line); err != nil {
			return err
		}
	}
	for _, w := range l.extra {
		// Syslog write-through is best-effort: a broken journald socket must
		// not stop the capture, the local append-only log remains the
		// record of truth.
		_, _ = w.Write(line)
	}
	return nil
}
