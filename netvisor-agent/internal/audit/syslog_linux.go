//go:build linux

package audit

import (
	"io"
	"log/syslog"
)

// NewSyslogWriter opens the host syslog (journald picks it up). Used as a
// write-through sink next to the local append-only audit file.
func NewSyslogWriter(tag string) (io.Writer, error) {
	return syslog.New(syslog.LOG_INFO|syslog.LOG_DAEMON, tag)
}
