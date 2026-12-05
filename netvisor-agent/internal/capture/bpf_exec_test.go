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
