//go:build linux

package capture

import (
	"encoding/binary"
	"fmt"
	"net"
	"runtime"
	"syscall"
	"time"
	"unsafe"
)

// ethPAll is Ethernet protocol "all frames" (syscall.ETH_P_ALL also works;
// spelled out to make the constant auditable).
const ethPAll = 0x0003

// Socket option constants not exported by every Go stdlib version of
// syscall; defined here (values from linux/if_packet.h) so this file does
// not depend on stdlib constant availability.
const (
	solPacket            = 263
	packetAddMembership  = 1
	packetDropMembership = 2
	packetMrPromisc      = 1

	// SOL_SOCKET / SO_RCVTIMEO for the capture read timeout (values from
	// linux/socket.h; not exported by every Go stdlib version).
	solSocket   = 1
	soRcvTimeo  = 20
	rcvTimeoutUsec = 500000 // 500 ms — the read-tick cadence
)

// Source reads packets from one interface via AF_PACKET.
type Source struct {
	name string
	fd   int
	buf  []byte
}

// htons converts to network byte order. (amd64/arm64 are little-endian;
// that covers the supported production targets.)
func htons(v uint16) uint16 {
	b := make([]byte, 2)
	binary.BigEndian.PutUint16(b, v)
	return binary.LittleEndian.Uint16(b)
}

// OpenOptions configure one AF_PACKET socket.
type OpenOptions struct {
	Snaplen    int
	Promisc    bool
	Filter     []Insn
	SnaplenCap int // upper bound for the BPF accept return value
}

// OpenInterface binds an AF_PACKET socket to the interface.
//
//   - snaplen bounds how many bytes of each frame we keep;
//   - promisc enables promiscuous mode for THIS socket only (per-mission);
//   - filter, when non-nil, is attached as a classic BPF program
//     (SO_ATTACH_FILTER). Attach failure does NOT fail the open: the
//     returned error wraps ErrNoBPFAttach and the caller degrades to
//     userspace-only filtering (never correctness loss) while keeping the
//     usable source.
func OpenInterface(name string, opts OpenOptions) (*Source, error) {
	ifi, err := net.InterfaceByName(name)
	if err != nil {
		return nil, fmt.Errorf("interface %s: %w", name, err)
	}
	fd, err := syscall.Socket(syscall.AF_PACKET, syscall.SOCK_RAW, int(htons(ethPAll)))
	if err != nil {
		return nil, fmt.Errorf("socket(AF_PACKET): %w (CAP_NET_RAW required)", err)
	}
	sa := &syscall.SockaddrLinklayer{
		Protocol: htons(ethPAll),
		Ifindex:  ifi.Index,
	}
	if err := syscall.Bind(fd, sa); err != nil {
		syscall.Close(fd)
		return nil, fmt.Errorf("bind %s: %w", name, err)
	}

	attachErr := error(nil)
	if len(opts.Filter) > 0 {
		if err := attachFilter(fd, opts.Filter); err != nil {
			// Degrade to userspace filtering; never lose correctness.
			attachErr = fmt.Errorf("%w: %v", ErrNoBPFAttach, err)
		}
	}

	if opts.Promisc {
		// struct packet_mreq { int mr_ifindex; unsigned short mr_type;
		//                       unsigned short mr_alen; u8 mr_address[8]; }
		mr := make([]byte, 16)
		binary.LittleEndian.PutUint32(mr[0:4], uint32(ifi.Index))
		binary.LittleEndian.PutUint16(mr[4:6], packetMrPromisc)
		if err := syscall.SetsockoptString(fd, solPacket, packetAddMembership, string(mr)); err != nil {
			syscall.Close(fd)
			return nil, fmt.Errorf("promisc %s: %w", name, err)
		}
	}

	// Read timeout (SO_RCVTIMEO, 500 ms): a blocking read would otherwise
	// wait for the NEXT packet before the mission loop can notice a stop
	// request - on a quiet filtered interface that meant STOP taking up to
	// a minute (live finding). The timeout tick surfaces as ErrReadTimeout.
	tv := &syscall.Timeval{Sec: 0, Usec: rcvTimeoutUsec}
	if err := syscall.SetsockoptTimeval(fd, solSocket, soRcvTimeo, tv); err != nil {
		syscall.Close(fd)
		return nil, fmt.Errorf("rcvtimeo %s: %w", name, err)
	}

	buf := make([]byte, opts.Snaplen+64)
	return &Source{name: name, fd: fd, buf: buf}, attachErr
}

// Name returns the interface this source reads from.
func (s *Source) Name() string { return s.name }

// ReadPacket blocks until one frame arrives. The returned slice is only
// valid until the next call. Timestamps are taken at reception (software
// timestamps; microsecond precision is fine for 5 s chunks).
func (s *Source) ReadPacket() ([]byte, time.Time, error) {
	n, err := syscall.Read(s.fd, s.buf)
	if err != nil {
		// SO_RCVTIMEO: a read timeout is NOT a failure — the caller's
		// loop checks its own context and retries (this is what makes
		// STOP responsive: without a timeout the blocking read would
		// wait for the NEXT packet before noticing a stop request,
		// which on a quiet filtered interface can take minutes).
		if err == syscall.EAGAIN || err == syscall.EWOULDBLOCK || err == syscall.EINTR {
			return nil, time.Time{}, ErrReadTimeout
		}
		return nil, time.Time{}, err
	}
	return s.buf[:n], time.Now(), nil
}

// Close releases the socket. A blocked ReadPacket returns after close.
func (s *Source) Close() error {
	if s.fd >= 0 {
		err := syscall.Close(s.fd)
		s.fd = -1
		return err
	}
	return nil
}

// attachFilter attaches a classic BPF program via SO_ATTACH_FILTER.
//
// The stdlib syscall package does not export SockFprog/BpfInstruction
// (they live in golang.org/x/sys/unix), and the agent is stdlib-only by
// explicit project decision — so the sock_fprog structure is serialized
// by hand and passed through raw setsockopt:
//
//	struct sock_fprog { unsigned short len; struct sock_filter *filter; }
//	struct sock_filter { u16 code; u8 jt; u8 jf; u32 k; }  // 8 bytes
func attachFilter(fd int, insns []Insn) error {
	const (
		solSocket      = 1  // SOL_SOCKET
		soAttachFilter = 26 // SO_ATTACH_FILTER (linux/filter.h)
	)
	filter := make([]byte, len(insns)*8)
	for i, in := range insns {
		binary.LittleEndian.PutUint16(filter[i*8:], in.Code)
		filter[i*8+2] = in.Jt
		filter[i*8+3] = in.Jf
		binary.LittleEndian.PutUint32(filter[i*8+4:], in.K)
	}
	prog := make([]byte, 16) // len (u16) + padding + pointer (8 bytes, LE)
	binary.LittleEndian.PutUint16(prog[0:2], uint16(len(insns)))
	binary.LittleEndian.PutUint64(prog[8:16], uint64(uintptr(unsafe.Pointer(&filter[0]))))

	_, _, errno := syscall.Syscall6(syscall.SYS_SETSOCKOPT,
		uintptr(fd), uintptr(solSocket), uintptr(soAttachFilter),
		uintptr(unsafe.Pointer(&prog[0])), uintptr(len(prog)), 0)
	runtime.KeepAlive(filter)
	runtime.KeepAlive(prog)
	if errno != 0 {
		return errno
	}
	return nil
}
