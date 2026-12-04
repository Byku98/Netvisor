package agent

import (
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/capture"
)

// PacketSource abstracts one interface's packet stream (Linux AF_PACKET in
// production; fake sources in tests).
type PacketSource interface {
	Name() string
	ReadPacket() ([]byte, time.Time, error)
	Close() error
}

// OpenFunc opens a packet source on one interface. Signature mirrors
// capture.OpenInterface; the error may wrap capture.ErrNoBPFAttach to
// signal a degraded (userspace-only) filter attach.
type OpenFunc func(name string, opts capture.OpenOptions) (PacketSource, error)

// DefaultOpen adapts capture.OpenInterface to OpenFunc.
func DefaultOpen(name string, opts capture.OpenOptions) (PacketSource, error) {
	return capture.OpenInterface(name, opts)
}
