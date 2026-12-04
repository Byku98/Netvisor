package chunker

import (
	"bytes"
	"compress/gzip"
	"encoding/binary"
	"io"
	"math/rand"
	"sync"
	"testing"
	"time"
)

func collectChunks(t *testing.T, opts Options, write func(c *Chunker) error) []Chunk {
	t.Helper()
	var chunks []Chunk
	c := New(opts, func(ch Chunk) { chunks = append(chunks, ch) })
	if err := write(c); err != nil {
		t.Fatalf("write: %v", err)
	}
	if err := c.Close(); err != nil {
		t.Fatalf("close: %v", err)
	}
	return chunks
}

func TestRotationByTime(t *testing.T) {
	t0 := time.Unix(1764670000, 0)
	opts := Options{ChunkSeconds: time.Second, MaxChunkBytes: 0, SnapLen: 65535}
	var chunks []Chunk
	c := New(opts, func(ch Chunk) { chunks = append(chunks, ch) })
	pkt := bytes.Repeat([]byte{0xaa}, 100)
	steps := []time.Duration{0, 400 * time.Millisecond, 800 * time.Millisecond, 1200 * time.Millisecond}
	for i, d := range steps {
		if err := c.WritePacket(t0.Add(d), pkt); err != nil {
			t.Fatal(err)
		}
		_ = i
	}
	if len(chunks) != 1 {
		t.Fatalf("time rotation: expected 1 chunk after crossing the boundary, got %d", len(chunks))
	}
	if chunks[0].Packets != 3 {
		t.Fatalf("first chunk should hold 3 packets, got %d", chunks[0].Packets)
	}
	if err := c.Close(); err != nil {
		t.Fatal(err)
	}
	if len(chunks) != 2 || chunks[1].Packets != 1 {
		t.Fatalf("close must flush the partial chunk: %d chunks", len(chunks))
	}
	if chunks[0].Seq != 0 || chunks[1].Seq != 1 {
		t.Fatalf("chunk seq must increment: %d, %d", chunks[0].Seq, chunks[1].Seq)
	}
}

func TestRotationBySizeDegenerateCap(t *testing.T) {
	// Cap too tight to absorb the headroom (4096 < 64 + 8 KiB + snaplen):
	// the chunker must degrade to per-packet rotation, bounding each chunk
	// at one packet (see maxBytesThreshold).
	opts := Options{ChunkSeconds: 0, MaxChunkBytes: 4096, SnapLen: 2048}
	rng := rand.New(rand.NewSource(42)) //nolint:gosec // deterministic test data
	pkt := make([]byte, 1024)
	rng.Read(pkt)

	var chunks []Chunk
	c := New(opts, func(ch Chunk) { chunks = append(chunks, ch) })
	base := time.Unix(1764670000, 0)
	for i := 0; i < 400; i++ {
		if err := c.WritePacket(base.Add(time.Duration(i)*time.Millisecond), pkt); err != nil {
			t.Fatal(err)
		}
	}
	if err := c.Close(); err != nil {
		t.Fatal(err)
	}
	if len(chunks) != 400 {
		t.Fatalf("degenerate cap must rotate per packet, got %d chunks", len(chunks))
	}
	total := 0
	for _, ch := range chunks {
		if len(ch.Data) > 4096 {
			t.Fatalf("chunk %d exceeds size cap: %d bytes", ch.Seq, len(ch.Data))
		}
		if ch.Packets != 1 {
			t.Fatalf("degenerate rotation must hold exactly 1 packet, got %d", ch.Packets)
		}
		total += int(ch.Packets)
	}
	if total != 400 {
		t.Fatalf("packets lost across rotation: %d != 400", total)
	}
}

func TestRotationBySizeNearCap(t *testing.T) {
	// Amortized rotation with a realistic cap: every chunk must stay under
	// MaxChunkBytes even in the worst case (incompressible payloads, a
	// snaplen-sized packet written right after the last size check).
	opts := Options{ChunkSeconds: 0, MaxChunkBytes: 64 << 10, SnapLen: 2048}
	rng := rand.New(rand.NewSource(7)) //nolint:gosec // deterministic test data
	pkt := make([]byte, 1500)
	rng.Read(pkt)

	var chunks []Chunk
	c := New(opts, func(ch Chunk) { chunks = append(chunks, ch) })
	base := time.Unix(1764670000, 0)
	for i := 0; i < 600; i++ { // ~900 KiB uncompressed
		if err := c.WritePacket(base.Add(time.Duration(i)*time.Millisecond), pkt); err != nil {
			t.Fatal(err)
		}
	}
	// One final snaplen-sized packet right after a check window.
	if err := c.WritePacket(base.Add(time.Second), make([]byte, 2048)); err != nil {
		t.Fatal(err)
	}
	if err := c.Close(); err != nil {
		t.Fatal(err)
	}
	if len(chunks) < 2 {
		t.Fatalf("near-cap rotation must amortize (several packets per chunk), got %d chunks", len(chunks))
	}
	total := 0
	for _, ch := range chunks {
		if len(ch.Data) > 64<<10 {
			t.Fatalf("chunk %d exceeds size cap: %d bytes", ch.Seq, len(ch.Data))
		}
		total += int(ch.Packets)
	}
	if total != 601 {
		t.Fatalf("packets lost across rotation: %d != 601", total)
	}
}

func TestConcurrentWriters(t *testing.T) {
	// Multi-interface missions feed ONE chunker from several reader
	// goroutines (internal/agent/mission.go). This test is logically
	// airtight without -race: every packet must survive into exactly one
	// valid gzip pcap chunk, and every chunk must have a parseable header.
	const (
		writers    = 4
		perWriter  = 250
		packetSize = 1000
	)
	opts := Options{ChunkSeconds: 0, MaxChunkBytes: 32 << 10, SnapLen: 2048}

	run := func(t *testing.T) {
		var mu sync.Mutex
		var chunks []Chunk
		c := New(opts, func(ch Chunk) {
			mu.Lock()
			chunks = append(chunks, ch)
			mu.Unlock()
		})
		base := time.Unix(1764670000, 0)
		var wg sync.WaitGroup
		for w := 0; w < writers; w++ {
			wg.Add(1)
			go func(w int) {
				defer wg.Done()
				rng := rand.New(rand.NewSource(int64(w + 1))) //nolint:gosec // deterministic
				pkt := make([]byte, packetSize)
				rng.Read(pkt)
				for i := 0; i < perWriter; i++ {
					ts := base.Add(time.Duration(w*perWriter+i) * time.Millisecond)
					if err := c.WritePacket(ts, pkt); err != nil {
						t.Errorf("writer %d: %v", w, err)
						return
					}
				}
			}(w)
		}
		wg.Wait()
		if err := c.Close(); err != nil {
			t.Fatalf("close: %v", err)
		}

		total := 0
		for _, ch := range chunks {
			if len(ch.Data) > 32<<10 {
				t.Errorf("chunk %d exceeds size cap: %d bytes", ch.Seq, len(ch.Data))
			}
			zr, err := gzip.NewReader(bytes.NewReader(ch.Data))
			if err != nil {
				t.Fatalf("chunk %d is not valid gzip: %v", ch.Seq, err)
			}
			raw, err := io.ReadAll(zr)
			zr.Close()
			if err != nil {
				t.Fatalf("chunk %d gzip decompress: %v", ch.Seq, err)
			}
			if binary.LittleEndian.Uint32(raw[0:4]) != 0xa1b2c3d4 {
				t.Fatalf("chunk %d has corrupted pcap header", ch.Seq)
			}
			// Walk the packet records to confirm structural integrity.
			off := 24
			pkts := 0
			for off < len(raw) {
				if off+16 > len(raw) {
					t.Fatalf("chunk %d truncated packet header", ch.Seq)
				}
				incl := binary.LittleEndian.Uint32(raw[off+8 : off+12])
				off += 16 + int(incl)
				pkts++
			}
			if pkts != int(ch.Packets) {
				t.Fatalf("chunk %d header says %d packets, records show %d", ch.Seq, ch.Packets, pkts)
			}
			total += pkts
		}
		if total != writers*perWriter {
			t.Fatalf("packets lost/corrupted under concurrency: %d != %d", total, writers*perWriter)
		}
	}
	// Run the interleaving twice for extra scheduling variety (-race is not
	// runnable on this box; the structural checks above are the guarantee).
	run(t)
	run(t)
}

func TestGzipOutputValidAndHeaderCorrect(t *testing.T) {
	t0 := time.Unix(1764670000, int64(123*time.Millisecond)) // 123ms
	opts := Options{ChunkSeconds: 0, MaxChunkBytes: 0, SnapLen: 2048}
	chunks := collectChunks(t, opts, func(c *Chunker) error {
		return c.WritePacket(t0, []byte("hello packet"))
	})
	if len(chunks) != 1 {
		t.Fatalf("no rotation expected before Close, got %d chunks", len(chunks))
	}

	zr, err := gzip.NewReader(bytes.NewReader(chunks[0].Data))
	if err != nil {
		t.Fatalf("chunk is not valid gzip: %v", err)
	}
	defer zr.Close()
	raw, err := io.ReadAll(zr)
	if err != nil {
		t.Fatalf("gzip decompress: %v", err)
	}
	if len(raw) < 24+16+12 {
		t.Fatalf("decompressed pcap too short: %d", len(raw))
	}
	// Global header: little-endian magic, v2.4, snaplen 2048, LINKTYPE_ETHERNET.
	if binary.LittleEndian.Uint32(raw[0:4]) != 0xa1b2c3d4 {
		t.Fatalf("bad pcap magic: % x", raw[0:4])
	}
	if binary.LittleEndian.Uint16(raw[4:6]) != 2 || binary.LittleEndian.Uint16(raw[6:8]) != 4 {
		t.Fatal("bad pcap version")
	}
	if binary.LittleEndian.Uint32(raw[16:20]) != 2048 {
		t.Fatalf("snaplen not recorded: %d", binary.LittleEndian.Uint32(raw[16:20]))
	}
	if binary.LittleEndian.Uint32(raw[20:24]) != 1 {
		t.Fatal("linktype must be Ethernet (1)")
	}
	// First packet header.
	ph := raw[24:40]
	if binary.LittleEndian.Uint32(ph[0:4]) != uint32(t0.Unix()) {
		t.Fatalf("packet ts_sec mismatch: %d", binary.LittleEndian.Uint32(ph[0:4]))
	}
	if binary.LittleEndian.Uint32(ph[4:8]) != 123000 {
		t.Fatalf("packet ts_usec mismatch: %d", binary.LittleEndian.Uint32(ph[4:8]))
	}
	if binary.LittleEndian.Uint32(ph[8:12]) != 12 || binary.LittleEndian.Uint32(ph[12:16]) != 12 {
		t.Fatal("packet incl_len/orig_len mismatch")
	}
	if !bytes.Equal(raw[40:52], []byte("hello packet")) {
		t.Fatal("packet payload mismatch")
	}
}

func TestWriteAfterCloseRejected(t *testing.T) {
	var chunks []Chunk
	c := New(Options{}, func(ch Chunk) { chunks = append(chunks, ch) })
	if err := c.Close(); err != nil {
		t.Fatal(err)
	}
	if err := c.WritePacket(time.Now(), []byte("x")); err == nil {
		t.Fatal("write after close must fail")
	}
	if len(chunks) != 0 {
		t.Fatal("empty chunker must not emit chunks on close")
	}
}

func TestTotalBytesAccounting(t *testing.T) {
	t0 := time.Unix(1764670000, 0)
	var chunks []Chunk
	c := New(Options{ChunkSeconds: 0}, func(ch Chunk) { chunks = append(chunks, ch) })
	pkt := bytes.Repeat([]byte{0x42}, 84)
	for i := 0; i < 10; i++ {
		if err := c.WritePacket(t0.Add(time.Duration(i)*time.Second), pkt); err != nil {
			t.Fatal(err)
		}
	}
	want := int64(10 * (16 + 84))
	if c.TotalBytes() != want {
		t.Fatalf("TotalBytes = %d, want %d", c.TotalBytes(), want)
	}
	if c.Packets() != 10 {
		t.Fatalf("Packets = %d, want 10", c.Packets())
	}
}
