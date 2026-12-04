// Package buffer implements the per-mission rolling delivery buffer
// (decision #16): bounded in bytes, ack-then-delete, 4 retries per chunk,
// overflow drops the OLDEST buffered chunk and fires an audit event.
//
// Semantics (documented in PROTOCOL.md §8):
//   - Add inserts a chunk that failed live delivery; if the total size
//     would exceed the limit, the oldest buffered chunks are dropped
//     (audit event per drop) until it fits. A single chunk LARGER than the
//     whole buffer cannot be retained (audit "chunk_oversize_unbuffered");
//     production configs should set buffer_bytes >= chunk_max_bytes.
//   - Next yields the oldest non-parked chunk for delivery.
//   - MarkFailed counts a failed delivery attempt; at max_retries the
//     chunk is "parked" (kept, but not actively retried).
//   - ResetAttempts (called on NV reconnect) un-parks everything and
//     zeroes attempt counters — a fresh delivery window.
//   - Ack removes the chunk: ONLY an NV ack deletes data.
//   - Drain removes everything (orphan expiry), firing audit events.
package buffer

import (
	"sync"
	"time"
)

// Chunk is a buffered undelivered chunk.
type Chunk struct {
	Seq        uint64
	Data       []byte
	Attempts   int
	Parked     bool
	EnqueuedAt time.Time
}

// DropFunc receives every dropped chunk (reason: "overflow" or "oversize").
type DropFunc func(Chunk, string)

// Buffer is a FIFO of undelivered chunks with byte accounting.
type Buffer struct {
	maxBytes   int
	maxRetries int
	onDrop     DropFunc

	mu     sync.Mutex
	chunks []*Chunk
	bytes  int
}

// New builds a buffer. maxRetries is the number of failed delivery attempts
// before a chunk parks (4 per decision #16). onDrop may be nil.
func New(maxBytes, maxRetries int, onDrop DropFunc) *Buffer {
	return &Buffer{maxBytes: maxBytes, maxRetries: maxRetries, onDrop: onDrop}
}

// Add enqueues a chunk, dropping oldest entries on overflow.
func (b *Buffer) Add(seq uint64, data []byte, now time.Time) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if len(data) > b.maxBytes {
		// Cannot ever fit: drop immediately and say so.
		if b.onDrop != nil {
			b.onDrop(Chunk{Seq: seq, Data: data, EnqueuedAt: now}, "oversize")
		}
		return
	}
	for b.bytes+len(data) > b.maxBytes && len(b.chunks) > 0 {
		oldest := b.chunks[0]
		b.chunks = b.chunks[1:]
		b.bytes -= len(oldest.Data)
		if b.onDrop != nil {
			b.onDrop(*oldest, "overflow")
		}
	}
	b.chunks = append(b.chunks, &Chunk{Seq: seq, Data: data, EnqueuedAt: now})
	b.bytes += len(data)
}

// Next returns the oldest chunk that is not parked.
func (b *Buffer) Next() (Chunk, bool) {
	b.mu.Lock()
	defer b.mu.Unlock()
	for _, c := range b.chunks {
		if !c.Parked {
			return *c, true
		}
	}
	return Chunk{}, false
}

// MarkFailed records a failed attempt on seq; when attempts reach
// max_retries the chunk parks. Returns the parked state after counting.
func (b *Buffer) MarkFailed(seq uint64) bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	for _, c := range b.chunks {
		if c.Seq == seq {
			c.Attempts++
			if b.maxRetries > 0 && c.Attempts >= b.maxRetries {
				c.Parked = true
			}
			return c.Parked
		}
	}
	return false
}

// Ack deletes the chunk after NV confirmed receipt. Returns true if the
// chunk was present (duplicate acks are normal and harmless).
func (b *Buffer) Ack(seq uint64) bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	for i, c := range b.chunks {
		if c.Seq == seq {
			b.bytes -= len(c.Data)
			b.chunks = append(b.chunks[:i], b.chunks[i+1:]...)
			return true
		}
	}
	return false
}

// ResetAttempts un-parks every chunk and zeroes attempt counters; used when
// NV reconnects (a fresh delivery window).
func (b *Buffer) ResetAttempts() {
	b.mu.Lock()
	defer b.mu.Unlock()
	for _, c := range b.chunks {
		c.Attempts = 0
		c.Parked = false
	}
}

// Len returns the number of buffered chunks.
func (b *Buffer) Len() int {
	b.mu.Lock()
	defer b.mu.Unlock()
	return len(b.chunks)
}

// Bytes returns total buffered payload bytes.
func (b *Buffer) Bytes() int {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.bytes
}

// Drain removes and returns everything (orphan expiry / mission cleanup),
// firing onDrop for each with reason "orphan_expiry".
func (b *Buffer) Drain(now time.Time) []Chunk {
	b.mu.Lock()
	all := b.chunks
	b.chunks = nil
	b.bytes = 0
	b.mu.Unlock()
	out := make([]Chunk, 0, len(all))
	for _, c := range all {
		out = append(out, *c)
		if b.onDrop != nil {
			b.onDrop(*c, "orphan_expiry")
		}
	}
	return out
}
