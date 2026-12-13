package capture

// bpf_exec_test.go: executes the COMPILED classic-BPF programs on synthetic
// frames with a tiny in-test interpreter, so the kernel's accept/reject
// decision is verified WITHOUT a Linux kernel. This exists because the
// builder once emitted BPF_JA with the skip distance in jt/jf (where the
// kernel ignores it) - every unit test on the instruction SEQUENCE passed
// while the real filter silently rejected everything. The interpreter
// implements exactly the classic-BPF semantics the Linux kernel applies to
// SO_ATTACH_FILTER programs.

import (
	"encoding/binary"
	"testing"
)

// execBPF runs a compiled classic-BPF program over one frame and returns
// the accept verdict (ret value != 0). Implements the kernel's semantics:
// LD/LDX absolute and indirect (X = 4*([k]&0xf) via LDX|B|MSH), ALU AND,
// JMP JA (skip in K), JEQ/JSET (jt/jf), RET (K = accept length or 0=drop).
// Out-of-bounds loads read 0 (kernel pads with zeros).
func execBPF(prog []Insn, frame []byte) bool {
	var a, x uint32
	for pc := 0; pc < len(prog); pc++ {
		in := prog[pc]
		class := in.Code & 0x07
		switch class {
		case bpfLd, bpfLdx: // 0x00 / 0x01
			mode := in.Code & 0xe0
			size := in.Code & 0x18
			switch {
			case mode == bpfAbs: // absolute: offset in K
				v := loadWord(frame, int(in.K), byte(size))
				if class == bpfLd {
					a = v
				} else {
					x = v
				}
			case mode == bpfInd: // indirect: offset in K, base X
				v := loadWord(frame, int(x)+int(in.K), byte(size))
				if class == bpfLd {
					a = v
				} else {
					x = v
				}
			case mode == bpfMsh: // X = 4*([k]&0xf)
				if int(in.K) < len(frame) {
					x = uint32(frame[in.K]&0x0f) * 4
				} else {
					x = 0
				}
			default:
				panic("execBPF: unsupported load mode")
			}
		case bpfAlu: // 0x04
			switch in.Code & 0xf0 {
			case bpfAnd:
				a &= in.K
			default:
				panic("execBPF: unsupported ALU op")
			}
		case bpfJmp: // 0x05
			op := in.Code & 0xf0
			switch op {
			case bpfJa:
				pc += int(in.K) // JA: skip distance in K
			case bpfJeq:
				if a == in.K {
					pc += int(in.Jt)
				} else {
					pc += int(in.Jf)
				}
			case bpfJset:
				if a&in.K != 0 {
					pc += int(in.Jt)
				} else {
					pc += int(in.Jf)
				}
			default:
				panic("execBPF: unsupported JMP op")
			}
		case bpfRet: // 0x06
			return in.K != 0
		default:
			panic("execBPF: unsupported class")
		}
	}
	panic("execBPF: program fell off the end without a RET")
}

func loadWord(frame []byte, off int, size byte) uint32 {
	switch size {
	case bpfW:
		if off+4 > len(frame) {
			return 0
		}
		return binary.BigEndian.Uint32(frame[off : off+4])
	case bpfH:
		if off+2 > len(frame) {
			return 0
		}
		return uint32(binary.BigEndian.Uint16(frame[off : off+2]))
	default: // bpfB
		if off+1 > len(frame) {
			return 0
		}
		return uint32(frame[off])
	}
}

// synFrame builds an Ethernet frame: optional VLAN-less IPv4/IPv6 with a
// TCP/UDP L4 carrying srcPort/dstPort.
func synFrame(v6 bool, l4Proto byte, srcPort, dstPort int) []byte {
	f := make([]byte, 14+40+20) // enough for either family
	f[12], f[13] = 0x86, 0xdd
	if !v6 {
		f[12], f[13] = 0x08, 0x00
	}
	if v6 {
		// Version nibble: a valid IPv6 header (the userspace matcher
		// checks it; the BPF leg does not).
		f[14] = 0x60
		f[14+6] = l4Proto
		f[54] = byte(srcPort >> 8)
		f[55] = byte(srcPort)
		f[56] = byte(dstPort >> 8)
		f[57] = byte(dstPort)
		return f[:14+40+20]
	}
	f[14] = 0x45 // IHL=5
	f[14+9] = l4Proto
	l4 := 14 + 20
	f[l4] = byte(srcPort >> 8)
	f[l4+1] = byte(srcPort)
	f[l4+2] = byte(dstPort >> 8)
	f[l4+3] = byte(dstPort)
	return f[:l4+4]
}

func TestBPFExecPortFilterMatchesRealFrames(t *testing.T) {
	filter := Filter{Proto: "any", Ports: []int{22}}
	prog, err := Compile(filter, 65535)
	if err != nil {
		t.Fatalf("compile: %v", err)
	}

	cases := []struct {
		name  string
		frame []byte
		want  bool
	}{
		{"ipv4 tcp dst 22 (ssh)", synFrame(false, 6, 53336, 22), true},
		{"ipv4 tcp src 22", synFrame(false, 6, 22, 53336), true},
		{"ipv4 udp dst 22", synFrame(false, 17, 40000, 22), true},
		{"ipv4 tcp dst 443", synFrame(false, 6, 53336, 443), false},
		{"ipv6 tcp dst 22", synFrame(true, 6, 53336, 22), true},
		{"ipv6 udp src 5353 (mdns)", synFrame(true, 17, 5353, 5353), false},
		{"arp frame (non-ip)", []byte{
			0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x00, 0x11, 0x22, 0x33, 0x44, 0x55,
			0x08, 0x06, 0x00, 0x01, 0x08, 0x00, 0x06, 0x04, 0x00, 0x01,
		}, false},
	}
	for _, tc := range cases {
		if got := execBPF(prog, tc.frame); got != tc.want {
			t.Errorf("%s: kernel-verdict mismatch: got accepted=%v want %v", tc.name, got, tc.want)
		}
	}
}

func TestBPFExecCaptureAllAcceptsEverything(t *testing.T) {
	prog, err := Compile(Filter{Proto: "any", CaptureAll: true}, 65535)
	if err != nil {
		t.Fatalf("compile: %v", err)
	}
	if !execBPF(prog, synFrame(false, 6, 53336, 22)) {
		t.Error("capture_all program rejected a frame")
	}
}

func TestBPFExecSelfExclusionCaptureAll(t *testing.T) {
	prog, err := Compile(Filter{Proto: "any", CaptureAll: true, SelfPort: 7600}, 65535)
	if err != nil {
		t.Fatalf("compile: %v", err)
	}
	cases := []struct {
		name  string
		frame []byte
		want  bool
	}{
		{"ipv4 tcp src 7600 (agent->NV chunk bulk)", synFrame(false, 6, 7600, 53336), false},
		{"ipv4 tcp dst 7600 (NV->agent)", synFrame(false, 6, 53336, 7600), false},
		{"ipv4 udp src 7600", synFrame(false, 17, 7600, 53336), false},
		{"ipv4 tcp unrelated ports", synFrame(false, 6, 53336, 22), true},
		{"ipv4 udp unrelated ports", synFrame(false, 17, 53336, 53), true},
		{"ipv6 tcp src 7600", synFrame(true, 6, 7600, 53336), false},
		{"ipv6 tcp dst 7600", synFrame(true, 6, 53336, 7600), false},
		{"ipv6 tcp unrelated", synFrame(true, 6, 53336, 22), true},
		{"arp frame (non-ip, capture_all keeps it)", []byte{
			0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x00, 0x11, 0x22, 0x33, 0x44, 0x55,
			0x08, 0x06, 0x00, 0x01, 0x08, 0x00, 0x06, 0x04, 0x00, 0x01,
		}, true},
	}
	for _, tc := range cases {
		if got := execBPF(prog, tc.frame); got != tc.want {
			t.Errorf("%s: kernel-verdict mismatch: got accepted=%v want %v", tc.name, got, tc.want)
		}
	}
}

func TestBPFExecSelfExclusionExplicitFilter(t *testing.T) {
	prog, err := Compile(Filter{Proto: "tcp", Ports: []int{443}, SelfPort: 7600}, 65535)
	if err != nil {
		t.Fatalf("compile: %v", err)
	}
	if !execBPF(prog, synFrame(false, 6, 53336, 443)) {
		t.Error("approved-port frame must still be accepted")
	}
	if execBPF(prog, synFrame(false, 6, 7600, 53336)) {
		t.Error("self-transport frame (src port == listen port) must be rejected " +
			"even though 7600 is not an approved port")
	}
	if execBPF(prog, synFrame(false, 6, 53336, 7600)) {
		t.Error("self-transport frame (dst port == listen port) must be rejected")
	}
	if execBPF(prog, synFrame(false, 6, 53336, 22)) {
		t.Error("non-approved port must still be rejected")
	}
}

// TestSelfExclusionBPFUserspaceParity pins the layer contract on the
// exclusion: for every tested frame the compiled kernel program and the
// userspace matcher must agree (the BPF is allowed to over-accept, never
// to under-accept — and for these tcp/udp frames it must be exact).
func TestSelfExclusionBPFUserspaceParity(t *testing.T) {
	filters := []Filter{
		{Proto: "any", CaptureAll: true, SelfPort: 7600},
		{Proto: "tcp", Ports: []int{443}, SelfPort: 7600},
		{Proto: "any", Ports: []int{22}, SelfPort: 7600},
	}
	frames := [][]byte{
		synFrame(false, 6, 7600, 53336),  // agent->NV
		synFrame(false, 6, 53336, 7600),  // NV->agent
		synFrame(false, 6, 53336, 443),   // approved port
		synFrame(false, 17, 7600, 53),    // udp self
		synFrame(false, 17, 53336, 22),   // udp approved
		synFrame(true, 6, 7600, 53336),   // ipv6 self
		synFrame(true, 6, 53336, 22),     // ipv6 unrelated
		synFrame(false, 6, 53336, 53337), // plain non-self
	}
	for _, f := range filters {
		prog, err := Compile(f, 65535)
		if err != nil {
			t.Fatalf("compile %+v: %v", f, err)
		}
		for i, frame := range frames {
			want := f.Matches(frame)
			if got := execBPF(prog, frame); got != want {
				t.Errorf("filter %+v frame %d: BPF=%v userspace=%v (must agree)", f, i, got, want)
			}
		}
	}
}

// TestCompileSelfExclusionShape asserts the emitted program shapes: the
// capture_all program changes ONLY when a self-port is configured, and the
// explicit filter's program grows by the exclusion for every shape.
func TestCompileSelfExclusionShape(t *testing.T) {
	// Without the self-port, capture_all stays the single accept-all ret.
	plain, err := Compile(Filter{CaptureAll: true}, 65535)
	if err != nil || len(plain) != 1 || plain[0].Code != opRetK {
		t.Fatalf("capture_all without exclusion must stay accept-all: %+v err=%v", plain, err)
	}
	// With the self-port it becomes the exclusion program.
	prog, err := Compile(Filter{CaptureAll: true, SelfPort: 7600}, 65535)
	if err != nil {
		t.Fatalf("compile: %v", err)
	}
	if len(prog) < 10 {
		t.Fatalf("capture_all + exclusion must be a real program, got %d insns", len(prog))
	}
	if prog[0].Code != opLdHAbs || prog[0].K != offEtherType {
		t.Fatalf("exclusion program must start with the ethertype load: %+v", prog[0])
	}
	if prog[len(prog)-2].Code != opRetK || prog[len(prog)-2].K == 0 {
		t.Fatalf("accept return missing: %+v", prog[len(prog)-2])
	}
	if prog[len(prog)-1].Code != opRetK || prog[len(prog)-1].K != 0 {
		t.Fatalf("reject return missing: %+v", prog[len(prog)-1])
	}
	// The explicit filter's program grows by the exclusion legs.
	with, err := Compile(Filter{Proto: "tcp", Ports: []int{443}, SelfPort: 7600}, 65535)
	if err != nil {
		t.Fatalf("compile: %v", err)
	}
	without, err := Compile(Filter{Proto: "tcp", Ports: []int{443}}, 65535)
	if err != nil {
		t.Fatalf("compile: %v", err)
	}
	if len(with) <= len(without) {
		t.Fatalf("exclusion must extend the explicit program: %d vs %d", len(with), len(without))
	}
	// Every filter shape must carry the exclusion when the port is set.
	shapes := []Filter{
		{Proto: "tcp", Ports: []int{443}, SelfPort: 7600},
		{Proto: "udp", Ports: []int{5353}, SelfPort: 7600},
		{Proto: "any", Ports: []int{443, 9090}, SelfPort: 7600},
		{Proto: "any", Hosts: []string{"10.0.0.5"}, SelfPort: 7600},
		{Proto: "tcp", Ports: []int{443}, Hosts: []string{"fd00::1"}, SelfPort: 7600},
		{Proto: "tcp", Ports: []int{443}, Hosts: []string{"10.0.0.5"}, SelfPort: 7600},
	}
	for i, f := range shapes {
		p, err := Compile(f, 65535)
		if err != nil {
			t.Fatalf("shape %d (%+v): %v", i, f, err)
		}
		if len(p) < 10 {
			t.Fatalf("shape %d: program suspiciously short (%d insns) - exclusion missing?", i, len(p))
		}
	}
}

func TestBPFExecHostAndPortConjunction(t *testing.T) {
	filter := Filter{
		Proto: "tcp",
		Ports: []int{443},
		Hosts: []string{"192.168.1.125"},
	}
	prog, err := Compile(filter, 65535)
	if err != nil {
		t.Fatalf("compile: %v", err)
	}
	for i, in := range prog {
		t.Logf("%02d: %04x jt=%d jf=%d k=%08x", i, in.Code, in.Jt, in.Jf, in.K)
	}
	// Frame to 192.168.1.125:443 must pass; same port to another host must not.
	frameHit := synFrame(false, 6, 53336, 443)
	copy(frameHit[14+16:14+20], []byte{192, 168, 1, 125})
	if !execBPF(prog, frameHit) {
		t.Error("host+port conjunction rejected a matching frame")
	}
	frameMiss := synFrame(false, 6, 53336, 443)
	copy(frameMiss[14+16:14+20], []byte{10, 0, 0, 1})
	if execBPF(prog, frameMiss) {
		t.Error("host+port conjunction accepted a non-matching host")
	}
}
