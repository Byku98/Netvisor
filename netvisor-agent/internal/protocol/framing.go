// Package protocol defines the NetVisor agent wire protocol v1: uniform
// length-prefixed frames carrying either JSON control messages or binary
// chunk payloads. The exact contract lives in docs/PROTOCOL.md — this file
// is the executable version of that document; keep them in lockstep.
package protocol

import (
	"encoding/binary"
	"fmt"
	"io"
)

// MaxFrameSize bounds one frame (5 MiB max chunk + generous overhead).
// A frame exceeding it is a protocol violation: the connection is closed.
const MaxFrameSize = 8 << 20

// Encoder writes length-prefixed frames: uint32 big-endian length + payload.
type Encoder struct {
	w io.Writer
}

// NewEncoder wraps w.
func NewEncoder(w io.Writer) *Encoder { return &Encoder{w: w} }

// WriteFrame writes one frame.
func (e *Encoder) WriteFrame(t byte, payload []byte) error {
	if len(payload)+1 > MaxFrameSize {
		return fmt.Errorf("frame too large: %d > %d", len(payload)+1, MaxFrameSize)
	}
	hdr := make([]byte, 4, 4+len(payload))
	binary.BigEndian.PutUint32(hdr, uint32(1+len(payload)))
	hdr = append(hdr, t)
	if _, err := e.w.Write(hdr); err != nil {
		return err
	}
	if len(payload) > 0 {
		_, err := e.w.Write(payload)
		return err
	}
	return nil
}

// Decoder reads length-prefixed frames.
type Decoder struct {
	r io.Reader
}

// NewDecoder wraps r.
func NewDecoder(r io.Reader) *Decoder { return &Decoder{r: r} }

// ReadFrame returns the next frame type and payload.
func (d *Decoder) ReadFrame() (byte, []byte, error) {
	var hdr [4]byte
	if _, err := io.ReadFull(d.r, hdr[:]); err != nil {
		return 0, nil, err
	}
	n := binary.BigEndian.Uint32(hdr[:])
	if n < 1 || n > MaxFrameSize {
		return 0, nil, fmt.Errorf("invalid frame length %d", n)
	}
	// n counts the type byte plus the payload.
	buf := make([]byte, n)
	if _, err := io.ReadFull(d.r, buf); err != nil {
		return 0, nil, err
	}
	return buf[0], buf[1:], nil
}
