package buffer

import (
	"sync"
	"testing"
	"time"
)

type dropLog struct {
	mu      sync.Mutex
	entries []struct {
		seq    uint64
		reason string
	}
}

func (d *dropLog) onDrop(c Chunk, reason string) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.entries = append(d.entries, struct {
		seq    uint64
		reason string
	}{c.Seq, reason})
}

func (d *dropLog) count(reason string) int {
	d.mu.Lock()
	defer d.mu.Unlock()
	n := 0
	for _, e := range d.entries {
		if e.reason == reason {
			n++
		}
	}
	return n
}

func TestAckThenDelete(t *testing.T) {
	b := New(1<<20, 4, nil)
	now := time.Unix(1764670000, 0)
	b.Add(0, make([]byte, 100), now)
	b.Add(1, make([]byte, 50), now)
	if b.Len() != 2 || b.Bytes() != 150 {
		t.Fatalf("len=%d bytes=%d", b.Len(), b.Bytes())
	}
	ch, ok := b.Next()
	if !ok || ch.Seq != 0 {
		t.Fatalf("Next must yield oldest chunk, got %+v", ch)
	}
	if !b.Ack(0) {
		t.Fatal("ack of buffered chunk must succeed")
	}
	if b.Len() != 1 || b.Bytes() != 50 {
		t.Fatalf("ack must delete: len=%d bytes=%d", b.Len(), b.Bytes())
	}
	if b.Ack(0) {
		t.Fatal("duplicate ack must report false")
	}
}

func TestOverflowDropsOldestWithAudit(t *testing.T) {
	log := &dropLog{}
	b := New(1000, 4, log.onDrop)
	now := time.Unix(1764670000, 0)
	b.Add(0, make([]byte, 400), now)
	b.Add(1, make([]byte, 400), now)
	if b.Len() != 2 {
		t.Fatalf("pre-overflow len=%d", b.Len())
	}
	b.Add(2, make([]byte, 400), now) // forces overflow: drops chunk 0
	if b.Len() != 2 {
		t.Fatalf("post-overflow len=%d", b.Len())
	}
	if got := log.count("overflow"); got != 1 {
		t.Fatalf("overflow audit events = %d, want 1", got)
	}
	// The SURVIVORS are the newest chunks; the oldest was dropped.
	ch, _ := b.Next()
	if ch.Seq != 1 {
		t.Fatalf("oldest chunk must be dropped first, next=%d", ch.Seq)
	}
}

func TestOversizeChunkDroppedWithAudit(t *testing.T) {
	log := &dropLog{}
	b := New(1000, 4, log.onDrop)
	now := time.Unix(1764670000, 0)
	b.Add(9, make([]byte, 2000), now)
	if b.Len() != 0 {
		t.Fatal("oversize chunk must not be buffered")
	}
	if got := log.count("oversize"); got != 1 {
		t.Fatalf("oversize audit events = %d, want 1", got)
	}
}

func TestRetryThenPark(t *testing.T) {
	b := New(1<<20, 4, nil)
	now := time.Unix(1764670000, 0)
	b.Add(5, make([]byte, 10), now)

	for i := 1; i <= 3; i++ {
		if b.MarkFailed(5) {
			t.Fatalf("attempt %d must not park yet", i)
		}
	}
	if b.MarkFailed(5) != true {
		t.Fatal("attempt 4 must park the chunk")
	}
	if _, ok := b.Next(); ok {
		t.Fatal("parked chunk must not be offered for delivery")
	}
	if b.Len() != 1 {
		t.Fatal("parked chunk is retained, not deleted")
	}
	// Reconnect resets the attempt window.
	b.ResetAttempts()
	if ch, ok := b.Next(); !ok || ch.Seq != 5 {
		t.Fatal("reset must un-park the chunk")
	}
}

func TestNextFIFOOrder(t *testing.T) {
	b := New(1<<20, 4, nil)
	now := time.Unix(1764670000, 0)
	for i := 0; i < 3; i++ {
		b.Add(uint64(i), make([]byte, 10), now)
	}
	want := []uint64{0, 1, 2}
	for _, w := range want {
		ch, ok := b.Next()
		if !ok || ch.Seq != w {
			t.Fatalf("FIFO order broken: want %d got %+v", w, ch)
		}
		b.Ack(w)
	}
}

func TestDrainFiresAudit(t *testing.T) {
	log := &dropLog{}
	b := New(1<<20, 4, log.onDrop)
	now := time.Unix(1764670000, 0)
	b.Add(1, make([]byte, 10), now)
	b.Add(2, make([]byte, 10), now)
	chunks := b.Drain(now)
	if len(chunks) != 2 || b.Len() != 0 || b.Bytes() != 0 {
		t.Fatalf("drain must empty the buffer: %d chunks, len=%d", len(chunks), b.Len())
	}
	if got := log.count("orphan_expiry"); got != 2 {
		t.Fatalf("orphan_expiry audit events = %d, want 2", got)
	}
}
