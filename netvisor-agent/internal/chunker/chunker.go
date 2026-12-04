// Package chunker cuts the continuous packet stream into gzip-compressed
// classic-pcap chunks (decision #15): rotation by time (chunk_seconds,
// default 5 s) OR by size cap (5 MB), whichever comes first.
//
// FORMAT DEVIATION (approved): the design spec says "pcapng.gz"; this agent
// writes classic pcap (.pcap.gz) instead. Rationale documented in
// docs/PROTOCOL.md §7: a minimal correct pcapng writer (SHB+IDB+EPB with
// per-interface records) is ~3x the code for no consumer benefit — the NV
// ingest engine (tshark/scapy) reads both, and v1 capture merges all
// interfaces of a mission into one stream anyway, so the pcapng
// per-interface feature would be unused. Each chunk is a standalone,
// self-describing pcap file.
//
// Chunks exist ONLY in memory: the agent never writes pcap data to disk
// (design invariant — no pcaps stored on the hosts).
//
// Concurrency: a mission captures multiple interfaces, each with its own
// reader goroutine feeding ONE Chunker, so Chunker is safe for concurrent
// writers: all mutation points are behind mu. The sink is invoked while mu
// is held; it must not call back into the Chunker (the agent's sink only
// forwards the completed chunk to a channel).
package chunker

import (
	"bytes"
	"compress/gzip"
	"encoding/binary"
	"fmt"
	"sync"
	"time"
)

const (
	pcapMagicLE      = 0xa1b2c3d4 // written little-endian -> file starts d4 c3 b2 a1
	linktypeEthernet = 1
	// The size cap is enforced on UNCOMPRESSED input, checked every
	// sizeCheckBytes of newly written bytes (see maxBytesThreshold for the
	// exact bound and its headroom accounting).
	sizeCheckBytes = 8 * 1024
	// gzip worst-case expansion headroom: stored blocks add 5 bytes per
	// 64 KiB block, plus gzip/deflate framing.
	gzipOverheadPer64KiB = 5
	gzipFixedOverhead    = 64
)

// Options configure rotation.
type Options struct {
	ChunkSeconds  time.Duration // 0 disables time-based rotation
	MaxChunkBytes int           // size cap; 0 disables size cap
	SnapLen       uint32        // recorded in the pcap header; worst-case packet size
}

// Chunk is one completed, self-contained gzip-compressed pcap file.
type Chunk struct {
	Seq               uint64
	Data              []byte
	Packets           uint64
	FirstTS, LastTS   time.Time
	BytesUncompressed int64
}

// Chunker accumulates packets and emits completed chunks to sink.
// Safe for concurrent use by multiple writer goroutines.
type Chunker struct {
	opts Options
	sink func(Chunk)

	mu   sync.Mutex
	seq  uint64
	buf  bytes.Buffer
	cw   countingWriter
	gz   *gzip.Writer
	open bool

	firstTS, lastTS time.Time
	packets         uint64
	uncompressed    int
	total           int64
	lastCheckAt     int
	closed          bool
}

// New creates a chunker; sink is called synchronously with each completed
// chunk (while the chunker lock is held — it must not call back into the
// chunker).
func New(opts Options, sink func(Chunk)) *Chunker {
	return &Chunker{opts: opts, sink: sink}
}

// WritePacket appends one packet. ts is the capture timestamp.
func (c *Chunker) WritePacket(ts time.Time, data []byte) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return fmt.Errorf("chunker closed")
	}
	// Time-based rotation happens BEFORE the boundary packet is written:
	// a packet at/after the chunk boundary opens the NEXT chunk.
	if c.open && c.opts.ChunkSeconds > 0 && ts.Sub(c.firstTS) >= c.opts.ChunkSeconds {
		if err := c.rotate(); err != nil {
			return err
		}
	}
	if !c.open {
		c.startChunk(ts)
	}
	var hdr [16]byte
	binary.LittleEndian.PutUint32(hdr[0:4], uint32(ts.Unix()))
	binary.LittleEndian.PutUint32(hdr[4:8], uint32(ts.Nanosecond()/1000))
	binary.LittleEndian.PutUint32(hdr[8:12], uint32(len(data)))
	binary.LittleEndian.PutUint32(hdr[12:16], uint32(len(data)))
	if _, err := c.gz.Write(hdr[:]); err != nil {
		return err
	}
	if _, err := c.gz.Write(data); err != nil {
		return err
	}
	if c.packets == 0 {
		c.firstTS = ts
	}
	c.packets++
	c.lastTS = ts
	c.uncompressed += 16 + len(data)
	c.total += int64(16 + len(data))

	// Size-cap check. With a sane configuration (cap comfortably above
	// snaplen) this is amortized every sizeCheckBytes; with a cap too
	// tight to absorb the headroom (maxBytesThreshold <= 0) it degrades
	// to a per-packet check so the chunk stays as small as the cap allows.
	if c.opts.MaxChunkBytes > 0 {
		threshold := c.maxBytesThreshold()
		amortized := c.uncompressed-c.lastCheckAt >= sizeCheckBytes
		if threshold <= 0 || amortized {
			c.lastCheckAt = c.uncompressed
			if threshold <= 0 || c.uncompressed >= threshold {
				return c.rotate()
			}
		}
	}
	return nil
}

// Flush finalizes the current chunk if it holds packets.
func (c *Chunker) Flush() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed || !c.open {
		return nil
	}
	return c.rotate()
}

// Close flushes and marks the chunker done.
func (c *Chunker) Close() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return nil
	}
	var err error
	if c.open {
		err = c.rotate()
	}
	c.closed = true
	return err
}

// Packets returns the number of packets accepted so far.
func (c *Chunker) Packets() uint64 {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.packets
}

// TotalBytes returns total uncompressed pcap bytes emitted so far across
// all chunks (the mission size-cap metric).
func (c *Chunker) TotalBytes() int64 {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.total
}

// maxBytesThreshold is the uncompressed-rotation threshold. The real
// invariant it encodes:
//
// A completed chunk's compressed size stays <= MaxChunkBytes UNLESS a
// single packet's compressed size alone exceeds the cap (which is a
// configuration error: chunk_max_bytes must exceed snaplen; we refuse to
// silently drop packets, so such a chunk is emitted oversized).
//
// Headroom reserved below the cap, all in UNCOMPRESSED bytes:
//   - gzip worst-case expansion: ~5 B per 64 KiB stored block + framing;
//   - one additional worst-case (snaplen-sized) packet that may be written
//     after the last size check but before rotation is observed;
//   - the sizeCheckBytes interval slack between two checks.
//
// If the headroom does not fit under the cap, the threshold degenerates
// to 0 and WritePacket switches to per-packet rotation, bounding each
// chunk at one packet.
func (c *Chunker) maxBytesThreshold() int {
	max := c.opts.MaxChunkBytes
	if max <= 0 {
		return 0
	}
	reserve := (max/65536)*gzipOverheadPer64KiB + gzipFixedOverhead +
		sizeCheckBytes + int(c.opts.SnapLen)
	if reserve >= max {
		return 0 // degenerate: per-packet rotation
	}
	return max - reserve
}

func (c *Chunker) startChunk(first time.Time) {
	c.buf.Reset()
	c.cw = countingWriter{w: &c.buf}
	c.gz = gzip.NewWriter(&c.cw)
	c.firstTS = first
	c.lastTS = first
	c.packets = 0
	c.uncompressed = 0
	c.lastCheckAt = 0
	c.open = true

	// Classic pcap global header (little-endian).
	var gh [24]byte
	binary.LittleEndian.PutUint32(gh[0:4], pcapMagicLE)
	binary.LittleEndian.PutUint16(gh[4:6], 2) // major
	binary.LittleEndian.PutUint16(gh[6:8], 4) // minor
	binary.LittleEndian.PutUint32(gh[8:12], 0)
	binary.LittleEndian.PutUint32(gh[12:16], 0)
	snap := c.opts.SnapLen
	if snap == 0 {
		snap = 65535
	}
	binary.LittleEndian.PutUint32(gh[16:20], snap)
	binary.LittleEndian.PutUint32(gh[20:24], linktypeEthernet)
	_, _ = c.gz.Write(gh[:])
}

// rotate finalizes the current chunk and emits it. Callers hold c.mu.
func (c *Chunker) rotate() error {
	if !c.open {
		return nil
	}
	if err := c.gz.Close(); err != nil {
		c.open = false
		return err
	}
	data := make([]byte, c.buf.Len())
	copy(data, c.buf.Bytes())
	chunk := Chunk{
		Seq:               c.seq,
		Data:              data,
		Packets:           c.packets,
		FirstTS:           c.firstTS,
		LastTS:            c.lastTS,
		BytesUncompressed: int64(c.uncompressed),
	}
	c.seq++
	c.open = false
	c.sink(chunk)
	return nil
}

type countingWriter struct {
	w interface{ Write([]byte) (int, error) }
	n int
}

func (cw *countingWriter) Write(p []byte) (int, error) {
	n, err := cw.w.Write(p)
	cw.n += n
	return n, err
}
