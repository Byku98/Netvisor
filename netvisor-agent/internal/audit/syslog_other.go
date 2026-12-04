//go:build !linux

package audit

import (
	"errors"
	"io"
)

// NewSyslogWriter is unavailable off Linux; the local audit file is the
// only sink there. (The production agent is Linux-only.)
func NewSyslogWriter(tag string) (io.Writer, error) {
	return nil, errors.New("syslog requires linux")
}
