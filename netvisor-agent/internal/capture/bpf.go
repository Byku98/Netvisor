package capture

// bpf.go: classic-BPF compiler for structured filters.
//
// Pure, cross-platform code (unit-tested on Windows). The emitted program
// ACCEPTS frames that POSSIBLY match the filter — a conservative
// over-approximation of the userspace matcher: it may pass packets the
// matcher then drops, but it never drops a packet the matcher would
// accept — with one documented exception: malformed IP frames (bad
// version nibble, IHL < 5) can be REJECTED by the exclusion program under
// capture_all where the userspace matcher would have accepted them
// (harmless garbage; same class as libpcap's own generated code).
// Attaching is an optimization; correctness comes from Matches().
//
// Self-traffic exclusion (issue #18): when the filter carries SelfPort
// (the agent's own TLS listen port), the emitted program ALSO rejects
// TCP/UDP segments addressed to or from that port — for EVERY filter
// shape, including capture_all. The agent's own transport (the mTLS
// connection to NetVisor, including the gzip chunk bulk flowing agent->NV)
// must be dropped in the kernel, before it can ever be captured: an
// unfiltered capture on the interface carrying that stream otherwise eats
// its own traffic and builds a capture-volume feedback loop.
//
// IPv6 note: the program assumes no extension headers (next header ==
// tcp/udp read at the fixed offset), matching the userspace matcher's
// documented limitation.

import (
	"errors"
	"fmt"
	"net/netip"
)

// ErrNoBPFAttach marks a degraded (userspace-only) filter attach. Defined
// cross-platform so the mission runner can degrade gracefully on Linux and
// compile elsewhere.
var ErrNoBPFAttach = errors.New("BPF attach failed, userspace filtering only")

// ErrReadTimeout signals a read-timeout tick (SO_RCVTIMEO) — not a failure:
// the mission reader loop checks its context and retries. Defined here
// (cross-platform) because the mission runner on any platform must be able
// to recognize it.
var ErrReadTimeout = errors.New("read timeout (SO_RCVTIMEO tick)")

// Insn is one classic BPF instruction (field-compatible with Linux
// syscall.BpfInstruction; declared here so this file compiles everywhere).
type Insn struct {
	Code uint16
	Jt   uint8
	Jf   uint8
	K    uint32
}

// Classic BPF opcode building blocks (BSD BPF encoding, as libpcap emits).
const (
	bpfLd  = 0x00
	bpfLdx = 0x01
	bpfAlu = 0x04
	bpfJmp = 0x05
	bpfRet = 0x06

	bpfW   = 0x00
	bpfH   = 0x08
	bpfB   = 0x10
	bpfAbs = 0x20
	bpfInd = 0x40
	bpfMsh = 0xa0

	bpfJa   = 0x00
	bpfJeq  = 0x10
	bpfJset = 0x40

	bpfK   = 0x00
	bpfAnd = 0x50
)

const (
	opLdWAbs = bpfLd | bpfW | bpfAbs  // 0x20 ld [k]
	opLdHAbs = bpfLd | bpfH | bpfAbs  // 0x28 ldh [k]
	opLdBAbs = bpfLd | bpfB | bpfAbs  // 0x30 ldb [k]
	opLdWInd = bpfLd | bpfW | bpfInd  // 0x40 ld [x+k]
	opAndK   = bpfAlu | bpfAnd | bpfK // 0x54 A &= k
	opJa     = bpfJmp | bpfJa         // 0x05 ja jt
	opJeq    = bpfJmp | bpfJeq        // 0x15 jeq jt, jf
	opJset   = bpfJmp | bpfJset       // 0x35 jset jt, jf
	opLdxMsh = bpfLdx | bpfB | bpfMsh // 0xb1 X = 4*([k]&0xf)
	opRetK   = bpfRet | bpfK          // 0x06 ret k
)

// Frame-relative offsets (AF_PACKET delivers full Ethernet frames).
const (
	offEtherType = 12
	etIPv4       = 0x0800
	etIPv6       = 0x86dd
	offV4Proto   = 14 + 9
	offV4Frag    = 14 + 6
	offV4Src     = 14 + 12
	offV4Dst     = 14 + 16
	offV6Proto   = 14 + 6
	offV6Src     = 14 + 8
	offV6Dst     = 14 + 24
	offV6L4      = 14 + 40
)

// builder assembles instructions with symbolic jump labels, then resolves
// them into relative offsets (classic BPF jump range is 0..255).
type builder struct {
	insns     []Insn
	targets   map[int]int
	fixups    []fixup
	nextLabel int
}

type fixup struct {
	insn  int
	which byte // 0 = Jt, 1 = Jf, 2 = K (BPF_JA skip distance)
	label int
}

func newBuilder() *builder { return &builder{targets: map[int]int{}} }

// label allocates a fresh symbolic label id.
func (b *builder) label() int {
	b.nextLabel++
	return b.nextLabel
}

// mark binds a label to the index of the NEXT instruction to be emitted.
func (b *builder) mark(l int) {
	if _, dup := b.targets[l]; dup {
		panic("bpf: label marked twice")
	}
	b.targets[l] = len(b.insns)
}

func (b *builder) emit(code uint16, k uint32) {
	b.insns = append(b.insns, Insn{Code: code, K: k})
}

// emitJump emits a conditional jump whose jt/jf target label ids.
func (b *builder) emitJump(code uint16, k uint32, jt, jf int) {
	b.insns = append(b.insns, Insn{Code: code, K: k})
	b.fixups = append(b.fixups,
		fixup{len(b.insns) - 1, 0, jt},
		fixup{len(b.insns) - 1, 1, jf})
}

// jeqCont: jeq k -> hit, else continue with the next emitted instruction.
func (b *builder) jeqCont(k uint32, hit int) {
	cont := b.label()
	b.emitJump(opJeq, k, hit, cont)
	b.mark(cont)
}

// jeqRej: jeq k -> reject, else continue with the next emitted instruction
// (the exclusion-side mirror of jeqCont).
func (b *builder) jeqRej(k uint32, reject int) {
	cont := b.label()
	b.emitJump(opJeq, k, reject, cont)
	b.mark(cont)
}

// jsetRej: if (A & k) != 0 -> reject, else continue.
func (b *builder) jsetRej(k uint32, reject int) {
	cont := b.label()
	b.emitJump(opJset, k, reject, cont)
	b.mark(cont)
}

// ja emits an unconditional jump. CLASSIC BPF GOTCHA: BPF_JA carries the
// skip distance in **K** — jt/jf are reserved for conditional jumps and the
// kernel ignores them for JA (a JA with the offset in jt/jf becomes a
// jump-by-0 fall-through, silently inverting the filter's accept/reject
// paths; found live on the minipc deployment).
func (b *builder) ja(target int) {
	b.insns = append(b.insns, Insn{Code: opJa})
	b.fixups = append(b.fixups, fixup{len(b.insns) - 1, 2, target})
}

// checkProto: load the IP protocol byte at off; mismatch -> reject.
func (b *builder) checkProto(off int, protoNum byte, reject int) {
	cont := b.label()
	b.emit(opLdBAbs, uint32(off))
	b.emitJump(opJeq, uint32(protoNum), cont, reject)
	b.mark(cont)
}

// checkPortsV4: port checks for IPv4 (X = IHL handles variable header len).
func (b *builder) checkPortsV4(f Filter, reject int) {
	done := b.label()
	// Skip non-first fragments (no ports present).
	b.emit(opLdHAbs, offV4Frag)
	b.jsetRej(0x1fff, reject)
	// X = IHL in bytes.
	b.emit(opLdxMsh, 14)
	// Source port: A = L4 word & 0xffff0000.
	b.emit(opLdWInd, 14)
	b.emit(opAndK, 0xffff0000)
	for _, p := range f.Ports {
		b.jeqCont(uint32(p)<<16, done)
	}
	// Destination port: A = L4 word & 0xffff.
	b.emit(opLdWInd, 14)
	b.emit(opAndK, 0xffff)
	for _, p := range f.Ports {
		b.jeqCont(uint32(p), done)
	}
	b.ja(reject)
	b.mark(done)
}

// checkPortsV6: port checks for IPv6 (fixed header offset 54).
func (b *builder) checkPortsV6(f Filter, reject int) {
	done := b.label()
	b.emit(opLdWAbs, offV6L4)
	b.emit(opAndK, 0xffff0000)
	for _, p := range f.Ports {
		b.jeqCont(uint32(p)<<16, done)
	}
	b.emit(opLdWAbs, offV6L4)
	b.emit(opAndK, 0xffff)
	for _, p := range f.Ports {
		b.jeqCont(uint32(p), done)
	}
	b.ja(reject)
	b.mark(done)
}

// checkHostsV4: src or dst equals any listed IPv4 address.
func (b *builder) checkHostsV4(addrs []netip.Addr, reject int) {
	done := b.label()
	for _, a := range addrs {
		w := v4Word(a.As4())
		b.emit(opLdWAbs, offV4Src)
		b.jeqCont(w, done)
		b.emit(opLdWAbs, offV4Dst)
		b.jeqCont(w, done)
	}
	b.ja(reject)
	b.mark(done)
}

// checkHostsV6: src or dst equals any listed IPv6 address.
func (b *builder) checkHostsV6(addrs []netip.Addr, reject int) {
	done := b.label()
	for _, a := range addrs {
		words := v6Words(a.As16())
		dstStart := b.label()
		// Source address: all 4 words must match -> done; miss -> dst chain.
		for i, w := range words {
			b.emit(opLdWAbs, uint32(offV6Src+4*i))
			if i == len(words)-1 {
				b.emitJump(opJeq, w, done, dstStart)
			} else {
				b.jeqMid(w, dstStart)
			}
		}
		b.mark(dstStart)
		after := b.label()
		// Destination address: all 4 words must match -> done; miss -> next.
		for i, w := range words {
			b.emit(opLdWAbs, uint32(offV6Dst+4*i))
			if i == len(words)-1 {
				b.emitJump(opJeq, w, done, after)
			} else {
				b.jeqMid(w, after)
			}
		}
		b.mark(after)
	}
	b.ja(reject)
	b.mark(done)
}

// jeqMid: jeq w -> continue (next word of the same address), miss -> onFail.
func (b *builder) jeqMid(w uint32, onFail int) {
	cont := b.label()
	b.emitJump(opJeq, w, cont, onFail)
	b.mark(cont)
}

// selfCheckV4: the IPv4 leg of the self-traffic exclusion (issue #18) —
// reject when the packet's src or dst port equals the agent's own listen
// port, accept otherwise. Semantics chosen to match libpcap's
// `not (src port P or dst port P)` (== `not port P`) AND the userspace
// matcher:
//   - protocol-gated to tcp/udp: other IP protocols carry no ports and are
//     not the agent's transport -> accept (the gate is emitted even when
//     the outer filter already pinned the protocol — a few redundant
//     instructions buy one uniform, independently verifiable code path);
//   - non-first fragments have no port fields -> accept (ambiguous, same
//     rule the userspace matcher applies);
//   - X = IHL indirection handles variable IPv4 header lengths.
func (b *builder) selfCheckV4(port int, accept, reject int) {
	ports := b.label()
	afterTCP := b.label()
	b.emit(opLdBAbs, offV4Proto)
	b.emitJump(opJeq, 6, ports, afterTCP)
	b.mark(afterTCP)
	b.emitJump(opJeq, 17, ports, accept)
	b.mark(ports)
	fragDone := b.label()
	b.emit(opLdHAbs, offV4Frag)
	b.emitJump(opJset, 0x1fff, accept, fragDone)
	b.mark(fragDone)
	b.emit(opLdxMsh, 14)
	b.emit(opLdWInd, 14)
	b.emit(opAndK, 0xffff0000)
	b.jeqRej(uint32(port)<<16, reject)
	b.emit(opLdWInd, 14)
	b.emit(opAndK, 0xffff)
	b.jeqRej(uint32(port), reject)
	b.ja(accept)
}

// selfCheckV6: the IPv6 leg of the self-traffic exclusion (issue #18) —
// same rule as selfCheckV4 with the fixed IPv6 header offsets. Next header
// is read at the FIXED offset: packets with extension headers cannot be
// port-matched and are accepted (documented limitation, shared with the
// userspace matcher).
func (b *builder) selfCheckV6(port int, accept, reject int) {
	ports := b.label()
	afterTCP := b.label()
	b.emit(opLdBAbs, offV6Proto)
	b.emitJump(opJeq, 6, ports, afterTCP)
	b.mark(afterTCP)
	b.emitJump(opJeq, 17, ports, accept)
	b.mark(ports)
	b.emit(opLdWAbs, offV6L4)
	b.emit(opAndK, 0xffff0000)
	b.jeqRej(uint32(port)<<16, reject)
	b.emit(opLdWAbs, offV6L4)
	b.emit(opAndK, 0xffff)
	b.jeqRej(uint32(port), reject)
	b.ja(accept)
}

// compileSelfExclusion emits the capture_all program WITH the self-traffic
// exclusion (issue #18): accept everything EXCEPT TCP/UDP segments to or
// from the agent's own listen port — the kernel-filter equivalent of the
// libpcap text `not (src port P or dst port P)`. Non-IP frames (ARP, ...)
// are accepted: capture_all still captures them; the exclusion targets the
// agent's own transport only.
func compileSelfExclusion(port int, snaplen int) ([]Insn, error) {
	b := newBuilder()
	accept := b.label()
	reject := b.label()
	v4 := b.label()
	v6 := b.label()
	afterV4 := b.label()

	b.emit(opLdHAbs, offEtherType)
	b.emitJump(opJeq, etIPv4, v4, afterV4)
	b.mark(afterV4)
	b.emitJump(opJeq, etIPv6, v6, accept)
	b.mark(v4)
	b.selfCheckV4(port, accept, reject)
	b.mark(v6)
	b.selfCheckV6(port, accept, reject)
	b.mark(accept)
	b.emit(opRetK, uint32(maxInt(snaplen, 1)))
	b.mark(reject)
	b.emit(opRetK, 0)
	return b.resolve()
}

// Compile emits a classic BPF program over-approximating the filter.
// Returns nil for a filter that matches nothing (no attach needed).
func Compile(f Filter, snaplen int) ([]Insn, error) {
	addrs, err := f.hostAddrs()
	if err != nil {
		return nil, err
	}
	if f.CaptureAll {
		if f.SelfPort <= 0 {
			return []Insn{{Code: opRetK, K: uint32(maxInt(snaplen, 1))}}, nil
		}
		// capture_all WITH the self-traffic exclusion (issue #18): the
		// program is the exclusion itself — the kernel must drop the
		// agent's own transport before it can ever be captured.
		return compileSelfExclusion(f.SelfPort, snaplen)
	}
	if len(f.Ports) == 0 && len(f.Hosts) == 0 {
		return nil, nil
	}

	protoNum, haveProto := byte(0), false
	switch f.Proto {
	case "tcp":
		protoNum, haveProto = 6, true
	case "udp":
		protoNum, haveProto = 17, true
	}

	emitV4 := len(addrs) == 0 || addrs[0].Is4()
	emitV6 := len(addrs) == 0 || !addrs[0].Is4()

	b := newBuilder()
	reject := b.label()
	accept := b.label()
	// Self-traffic exclusion (issue #18): when the agent's own listen port
	// is configured, both family bodies route through a port check BEFORE
	// the accept return — the exclusion is part of the kernel filter, not
	// an afterthought. Without a self-port both targets default to accept
	// (byte-identical program to the pre-#18 compiler).
	v4Self, v6Self := accept, accept
	if f.SelfPort > 0 {
		v4Self = b.label()
		v6Self = b.label()
	}

	b.emit(opLdHAbs, offEtherType)

	if emitV4 {
		v4body := b.label()
		next := b.label()
		b.emitJump(opJeq, etIPv4, v4body, next)
		b.mark(v4body)
		if haveProto {
			b.checkProto(offV4Proto, protoNum, reject)
		}
		if len(f.Ports) > 0 {
			b.checkPortsV4(f, reject)
		}
		if len(f.Hosts) > 0 {
			b.checkHostsV4(addrs, reject)
		}
		b.ja(v4Self)
		b.mark(next)
	} else {
		next := b.label()
		b.emitJump(opJeq, etIPv4, reject, next)
		b.mark(next)
	}

	if emitV6 {
		// The IPv4 check chain clobbers register A: reload the ethertype.
		b.emit(opLdHAbs, offEtherType)
		v6body := b.label()
		b.emitJump(opJeq, etIPv6, v6body, reject)
		b.mark(v6body)
		if haveProto {
			b.checkProto(offV6Proto, protoNum, reject)
		}
		if len(f.Ports) > 0 {
			b.checkPortsV6(f, reject)
		}
		if len(f.Hosts) > 0 && len(addrs) > 0 && !addrs[0].Is4() {
			b.checkHostsV6(addrs, reject)
		}
		b.ja(v6Self)
	} else {
		b.ja(reject)
	}

	if f.SelfPort > 0 {
		if emitV4 {
			b.mark(v4Self)
			b.selfCheckV4(f.SelfPort, accept, reject)
		}
		if emitV6 {
			b.mark(v6Self)
			b.selfCheckV6(f.SelfPort, accept, reject)
		}
	}

	b.mark(accept)
	b.emit(opRetK, uint32(maxInt(snaplen, 1)))
	b.mark(reject)
	b.emit(opRetK, 0)
	return b.resolve()
}

func (b *builder) resolve() ([]Insn, error) {
	for _, f := range b.fixups {
		target, ok := b.targets[f.label]
		if !ok {
			return nil, fmt.Errorf("bpf: unresolved label %d", f.label)
		}
		off := target - (f.insn + 1)
		if off < 0 || off > 255 {
			return nil, fmt.Errorf("bpf: jump offset %d out of range", off)
		}
		switch f.which {
		case 0:
			b.insns[f.insn].Jt = uint8(off)
		case 1:
			b.insns[f.insn].Jf = uint8(off)
		default:
			// BPF_JA encodes the skip distance in K (NOT in jt/jf — those
			// are reserved for conditional jumps and must stay 0).
			b.insns[f.insn].K = uint32(off)
		}
	}
	return b.insns, nil
}

func v4Word(a [4]byte) uint32 {
	return uint32(a[0])<<24 | uint32(a[1])<<16 | uint32(a[2])<<8 | uint32(a[3])
}

func v6Words(a [16]byte) [4]uint32 {
	var out [4]uint32
	for i := 0; i < 4; i++ {
		out[i] = uint32(a[4*i])<<24 | uint32(a[4*i+1])<<16 | uint32(a[4*i+2])<<8 | uint32(a[4*i+3])
	}
	return out
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}
