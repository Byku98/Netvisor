package capture

import (
	"bytes"
	"encoding/binary"
	"net/netip"
	"testing"
)

// makeTCPPacket builds an Ethernet+IPv4 frame with the given L4 header
// fields; fragOffset (optional) encodes a non-first fragment.
func makeTCPPacket(srcIP, dstIP string, sport, dport int, proto byte, fragOffsets ...int) []byte {
	fragOffset := 0
	if len(fragOffsets) > 0 {
		fragOffset = fragOffsets[0]
	}
	frame := make([]byte, 14+20+4)
	copy(frame[0:6], []byte{0x00, 0x11, 0x22, 0x33, 0x44, 0x55}) // dst MAC
	copy(frame[6:12], []byte{0x66, 0x77, 0x88, 0x99, 0xaa, 0xbb})
	binary.BigEndian.PutUint16(frame[12:14], 0x0800)

	ip := frame[14:]
	src := netip.MustParseAddr(srcIP).As4()
	dst := netip.MustParseAddr(dstIP).As4()
	ip[0] = 0x45 // v4, ihl=5
	binary.BigEndian.PutUint16(ip[2:4], uint16(len(ip)))
	ip[6] = byte(fragOffset>>8) & 0x1f
	ip[7] = byte(fragOffset & 0xff)
	ip[8] = 64
	ip[9] = proto
	copy(ip[12:16], src[:])
	copy(ip[16:20], dst[:])
	l4 := ip[20:]
	binary.BigEndian.PutUint16(l4[0:2], uint16(sport))
	binary.BigEndian.PutUint16(l4[2:4], uint16(dport))
	return frame
}

func makeIPv6Packet(srcIP, dstIP string, sport, dport int, proto byte) []byte {
	frame := make([]byte, 14+40+4)
	binary.BigEndian.PutUint16(frame[12:14], 0x86dd)
	ip := frame[14:]
	ip[0] = 0x60
	binary.BigEndian.PutUint16(ip[4:6], uint16(len(ip)-40))
	ip[6] = proto
	s16 := netip.MustParseAddr(srcIP).As16()
	d16 := netip.MustParseAddr(dstIP).As16()
	copy(ip[8:24], s16[:])
	copy(ip[24:40], d16[:])
	l4 := ip[40:]
	binary.BigEndian.PutUint16(l4[0:2], uint16(sport))
	binary.BigEndian.PutUint16(l4[2:4], uint16(dport))
	return frame
}

func TestMatcherPortBothDirections(t *testing.T) {
	f := Filter{Proto: "tcp", Ports: []int{443}}
	if !f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 12345, 443, 6)) {
		t.Fatal("dst port 443 must match")
	}
	if !f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 443, 12345, 6)) {
		t.Fatal("src port 443 must match")
	}
	if f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 12345, 22, 6)) {
		t.Fatal("port 22 must not match")
	}
}

func TestMatcherHostAndPortConjunction(t *testing.T) {
	f := Filter{Proto: "tcp", Ports: []int{443}, Hosts: []string{"10.0.0.5"}}
	if !f.Matches(makeTCPPacket("10.0.0.5", "10.0.0.2", 1234, 443, 6)) {
		t.Fatal("approved host as src must match")
	}
	if !f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.5", 1234, 443, 6)) {
		t.Fatal("approved host as dst must match")
	}
	if f.Matches(makeTCPPacket("10.0.0.9", "10.0.0.2", 1234, 443, 6)) {
		t.Fatal("non-approved host must not match")
	}
}

func TestMatcherFragmentsAndProto(t *testing.T) {
	f := Filter{Proto: "tcp", Ports: []int{443}}
	if f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 12345, 443, 6, 8)) {
		t.Fatal("non-first fragment must not match a port filter")
	}
	if f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 12345, 443, 17)) {
		t.Fatal("udp packet must not match tcp filter")
	}
	any := Filter{Proto: "any", Ports: []int{443}}
	if !any.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 12345, 443, 17)) {
		t.Fatal("udp must match under proto=any")
	}
}

func TestMatcherEmptyFilterMatchesNothing(t *testing.T) {
	f := Filter{}
	if f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 12345, 443, 6)) {
		t.Fatal("empty filter must match NOTHING (safe default)")
	}
	if f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 12345, 443, 17)) {
		t.Fatal("empty filter must match NOTHING")
	}
}

func TestMatcherCaptureAll(t *testing.T) {
	f := Filter{CaptureAll: true}
	if !f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 1, 2, 6)) {
		t.Fatal("capture_all must match everything")
	}
}

func TestMatcherSelfExclusionCaptureAll(t *testing.T) {
	f := Filter{CaptureAll: true, SelfPort: 7600}
	if f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 7600, 53336, 6)) {
		t.Fatal("capture_all must EXCLUDE src port == listen port (agent->NV chunk bulk)")
	}
	if f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 53336, 7600, 6)) {
		t.Fatal("capture_all must EXCLUDE dst port == listen port (NV->agent offer/ping)")
	}
	if f.Matches(makeIPv6Packet("fd00::1", "fd00::2", 7600, 53336, 6)) {
		t.Fatal("ipv6 self traffic must be excluded too")
	}
	if f.Matches(makeIPv6Packet("fd00::1", "fd00::2", 53336, 7600, 17)) {
		t.Fatal("ipv6 udp self traffic must be excluded too")
	}
	if !f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 53336, 53337, 6)) {
		t.Fatal("capture_all must still match non-self traffic")
	}
	if !f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 12345, 443, 17)) {
		t.Fatal("non-self udp traffic must still match")
	}
	// Only TCP/UDP carry ports: an ICMP packet is never the agent's
	// transport, even when its first L4 bytes resemble the port.
	if !f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 7600, 53336, 1)) {
		t.Fatal("non-tcp/udp packets must never be self-excluded")
	}
}

func TestMatcherSelfExclusionExplicitFilter(t *testing.T) {
	// The exclusion wins even though 7600 is not an approved port.
	f := Filter{Proto: "tcp", Ports: []int{443}, SelfPort: 7600}
	if f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 7600, 53336, 6)) {
		t.Fatal("src port == listen port must be excluded from an explicit filter too")
	}
	if f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 53336, 7600, 6)) {
		t.Fatal("dst port == listen port must be excluded from an explicit filter too")
	}
	if !f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 12345, 443, 6)) {
		t.Fatal("approved-port traffic must still match")
	}
	if f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 12345, 22, 6)) {
		t.Fatal("non-approved port must still not match")
	}
}

func TestMatcherSelfExclusionAmbiguity(t *testing.T) {
	f := Filter{CaptureAll: true, SelfPort: 7600}
	// Non-first fragments have no port fields (the bytes at the L4 offset
	// are payload) — not identifiable as self; libpcap's `not port` keeps
	// them too. Same for truncated packets.
	if !f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 7600, 53336, 6, 8)) {
		t.Fatal("non-first fragment must not be self-excluded (no ports present)")
	}
}

func TestMatcherSelfExclusionDisabled(t *testing.T) {
	f := Filter{CaptureAll: true} // SelfPort == 0: pre-#18 behavior
	if !f.Matches(makeTCPPacket("10.0.0.1", "10.0.0.2", 7600, 53336, 6)) {
		t.Fatal("SelfPort 0 must keep the old capture-all behavior")
	}
}

func TestMatcherIPv6(t *testing.T) {
	f := Filter{Proto: "tcp", Ports: []int{443}}
	if !f.Matches(makeIPv6Packet("fd00::1", "fd00::2", 12345, 443, 6)) {
		t.Fatal("ipv6 port match must work (no ext headers)")
	}
	if f.Matches(makeIPv6Packet("fd00::1", "fd00::2", 12345, 22, 6)) {
		t.Fatal("ipv6 port 22 must not match")
	}
	fh := Filter{Proto: "tcp", Ports: []int{443}, Hosts: []string{"fd00::2"}}
	if !fh.Matches(makeIPv6Packet("fd00::1", "fd00::2", 12345, 443, 6)) {
		t.Fatal("ipv6 host match must work")
	}
	// v4 host list never matches v6 packets.
	f4 := Filter{Proto: "tcp", Ports: []int{443}, Hosts: []string{"10.0.0.5"}}
	if f4.Matches(makeIPv6Packet("fd00::1", "fd00::2", 12345, 443, 6)) {
		t.Fatal("v4 host list must not match v6 packets")
	}
}

func TestValidate(t *testing.T) {
	f := Filter{Proto: "", Ports: []int{443}, Hosts: []string{" 10.0.0.5 "}}
	if err := f.Validate(); err != nil {
		t.Fatalf("valid filter rejected: %v", err)
	}
	if f.Proto != "any" {
		t.Fatal("empty proto defaults to any")
	}
	if f.Hosts[0] != "10.0.0.5" {
		t.Fatal("hosts must be normalized")
	}
	badProto := Filter{Proto: "gremlin"}
	if err := badProto.Validate(); err == nil {
		t.Fatal("bad proto must be rejected")
	}
	badPort := Filter{Ports: []int{70000}}
	if err := badPort.Validate(); err == nil {
		t.Fatal("bad port must be rejected")
	}
	badHost := Filter{Hosts: []string{"not-an-ip"}}
	if err := badHost.Validate(); err == nil {
		t.Fatal("bad host must be rejected")
	}
}

func TestCompileSmoke(t *testing.T) {
	f := Filter{Proto: "tcp", Ports: []int{443}, Hosts: []string{"10.0.0.5"}}
	prog, err := Compile(f, 65535)
	if err != nil {
		t.Fatalf("compile: %v", err)
	}
	if len(prog) == 0 {
		t.Fatal("program must not be empty")
	}
	if len(prog) > 255 {
		t.Fatalf("program too long for attach: %d", len(prog))
	}
	// First instruction loads the ethertype halfword at offset 12.
	if prog[0].Code != opLdHAbs || prog[0].K != offEtherType {
		t.Fatalf("program must start with ldh [12]: %+v", prog[0])
	}
	// Last two are the accept/reject returns.
	if prog[len(prog)-2].Code != opRetK || prog[len(prog)-2].K == 0 {
		t.Fatalf("accept return missing: %+v", prog[len(prog)-2])
	}
	if prog[len(prog)-1].Code != opRetK || prog[len(prog)-1].K != 0 {
		t.Fatalf("reject return missing: %+v", prog[len(prog)-1])
	}
	again, err := Compile(f, 65535)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(insnBytes(prog), insnBytes(again)) {
		t.Fatal("compilation must be deterministic")
	}
}

func TestCompileTrivialCases(t *testing.T) {
	if prog, _ := Compile(Filter{}, 65535); prog != nil {
		t.Fatal("empty filter compiles to nil (no attach)")
	}
	prog, err := Compile(Filter{CaptureAll: true}, 65535)
	if err != nil || len(prog) != 1 || prog[0].Code != opRetK {
		t.Fatalf("capture_all compiles to accept-all: %+v err=%v", prog, err)
	}
	if _, err := Compile(Filter{Proto: "tcp", Ports: []int{443},
		Hosts: []string{"10.0.0.5", "fd00::1"}}, 65535); err == nil {
		t.Fatal("mixed-family host list must be rejected")
	}
}

func TestCompileAllFilterShapes(t *testing.T) {
	shapes := []Filter{
		{Proto: "tcp", Ports: []int{443}},
		{Proto: "udp", Ports: []int{5353}},
		{Proto: "any", Ports: []int{443, 9090}},
		{Proto: "any", Ports: []int{443}, Hosts: []string{"10.0.0.5"}},
		{Proto: "any", Hosts: []string{"10.0.0.5"}}, // host-only (ports refused upstream, but compiles)
		{Proto: "tcp", Ports: []int{443}, Hosts: []string{"fd00::1"}},
		{Proto: "any", Ports: []int{1, 2, 3, 4, 5, 6, 7, 8, 9, 10}}, // many ports: jump-range check
	}
	for i, f := range shapes {
		prog, err := Compile(f, 65535)
		if err != nil {
			t.Fatalf("shape %d (%+v): %v", i, f, err)
		}
		if len(prog) == 0 {
			t.Fatalf("shape %d: empty program", i)
		}
	}
}

func insnBytes(prog []Insn) []byte {
	var out []byte
	for _, in := range prog {
		var b [8]byte
		binary.LittleEndian.PutUint16(b[0:2], in.Code)
		b[2], b[3] = in.Jt, in.Jf
		binary.LittleEndian.PutUint32(b[4:8], in.K)
		out = append(out, b[:]...)
	}
	return out
}
