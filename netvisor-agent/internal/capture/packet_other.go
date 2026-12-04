//go:build !linux

package capture

import (
	"errors"
	"time"
)

// OpenOptions mirrors the Linux-only structure for compilation elsewhere.
type OpenOptions struct {
	Snaplen    int
	Promisc    bool
	Filter     []Insn
	SnaplenCap int
}

// Source is the non-Linux placeholder.
type Source struct{}

// OpenInterface is only implemented on Linux (AF_PACKET). The Windows dev
// box compiles this stub so `go build ./...` and the pure-logic tests pass.
func OpenInterface(name string, opts OpenOptions) (*Source, error) {
	return nil, errors.New("capture requires linux (AF_PACKET)")
}

// Name is a stub.
func (s *Source) Name() string { return "" }

// ReadPacket is a stub.
func (s *Source) ReadPacket() ([]byte, time.Time, error) {
	return nil, time.Time{}, errors.New("capture requires linux")
}

// Close is a stub.
func (s *Source) Close() error { return nil }
