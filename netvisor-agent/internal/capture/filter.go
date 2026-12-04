// Package capture implements the packet capture path.
//
// filter.go / bpf.go are pure and cross-platform (unit-tested on Windows);
// packet_linux.go holds the Linux AF_PACKET socket and is behind a build
// tag. On Linux the structured filter is compiled to classic BPF and
// attached to the socket (SO_ATTACH_FILTER) to cut kernel->user copies;
// the userspace matcher in this file ALWAYS runs as a second layer, so a
// failed BPF attach degrades performance, never correctness.
//
// DESIGN INVARIANT: the capture is passive. The agent only READS packets;
// nothing in this package (or anywhere in the agent) sends packets other
// than the agent's own mTLS connection to NetVisor.
package capture

import (
	"fmt"
	"net/netip"
	"strings"
)

// Filter is the structured capture filter from the mission (semantically
// identical to protocol.Filter; a copy lives here so this package stays
// dependency-free — the agent wiring converts).
//
// Semantics: a packet matches iff
//   - its IP protocol is tcp/udp when Proto is constrained ("any" matches
//     both), AND
//   - its source or destination port is in Ports, when Ports is non-empty,
//     AND
//   - its source or destination IP is in Hosts, when Hosts is non-empty.
//
// An empty filter (no ports, no hosts, CaptureAll=false) matches NOTHING —
// a deliberate safe default: the agent never degrades into capture-all by
// accident; capture-all is an explicit, allowlist-gated choice.
type Filter struct {
	Proto      string
	Ports      []int
	Hosts      []string
	CaptureAll bool
}

// Validate normalizes and validates the filter.
func (f *Filter) Validate() error {
	f.Proto = strings.ToLower(strings.TrimSpace(f.Proto))
	switch f.Proto {
	case "tcp", "udp", "any":
	case "":
		f.Proto = "any"
	default:
		return fmt.Errorf("filter proto %q must be tcp, udp or any", f.Proto)
	}
	for _, p := range f.Ports {
		if p < 1 || p > 65535 {
			return fmt.Errorf("filter port %d out of range", p)
		}
	}
	for i, h := range f.Hosts {
		addr, err := netip.ParseAddr(strings.TrimSpace(h))
		if err != nil {
			return fmt.Errorf("filter host %q is not a bare IP: %w", h, err)
		}
		f.Hosts[i] = addr.String()
	}
	return nil
}

// hostAddrs returns the parsed host list; single address family enforced so
// the BPF compiler can emit one family's address checks.
func (f *Filter) hostAddrs() ([]netip.Addr, error) {
	var out []netip.Addr
	var v4, v6 bool
	for _, h := range f.Hosts {
		addr, err := netip.ParseAddr(h)
		if err != nil {
			return nil, err
		}
		if addr.Is4() {
			v4 = true
		} else {
			v6 = true
		}
		out = append(out, addr)
	}
	if v4 && v6 {
		return nil, fmt.Errorf("filter hosts must be a single address family")
	}
	return out, nil
}

// Matches applies the filter to one Ethernet frame. Best-effort IPv6: only
// packets without extension headers are matched (documented limitation,
// same on the BPF path).
func (f *Filter) Matches(frame []byte) bool {
	if f.CaptureAll {
		return true
	}
	if len(f.Ports) == 0 && len(f.Hosts) == 0 {
		return false // safe default, see type doc
	}
	if len(frame) < 14 {
		return false
	}
	ethertype := uint16(frame[12])<<8 | uint16(frame[13])
	switch ethertype {
	case 0x0800:
		return f.matchesIPv4(frame[14:])
	case 0x86dd:
		return f.matchesIPv6(frame[14:])
	default:
		return false
	}
}

func (f *Filter) protoOK(ipProto byte) bool {
	switch f.Proto {
	case "tcp":
		return ipProto == 6
	case "udp":
		return ipProto == 17
	default: // any
		return ipProto == 6 || ipProto == 17
	}
}

func portIn(list []int, port int) bool {
	for _, p := range list {
		if p == port {
			return true
		}
	}
	return false
}

func (f *Filter) hostOK(addrs []netip.Addr, ip netip.Addr) bool {
	if len(f.Hosts) == 0 {
		return true
	}
	for _, a := range addrs {
		if a == ip {
			return true
		}
	}
	return false
}

func (f *Filter) matchesIPv4(ip []byte) bool {
	if len(ip) < 20 || ip[0]>>4 != 4 {
		return false
	}
	ihl := int(ip[0]&0x0f) * 4
	if ihl < 20 || len(ip) < ihl {
		return false
	}
	if !f.protoOK(ip[9]) {
		return false
	}
	if len(f.Ports) > 0 {
		// Non-first fragments have no ports.
		frag := uint16(ip[6])<<8 | uint16(ip[7])
		if frag&0x1fff != 0 {
			return false
		}
		if len(ip) < ihl+4 {
			return false
		}
		sport := int(uint16(ip[ihl])<<8 | uint16(ip[ihl+1]))
		dport := int(uint16(ip[ihl+2])<<8 | uint16(ip[ihl+3]))
		if !portIn(f.Ports, sport) && !portIn(f.Ports, dport) {
			return false
		}
	}
	addrs, err := f.hostAddrs()
	if err != nil {
		return false
	}
	if len(f.Hosts) > 0 {
		src := netip.AddrFrom4([4]byte{ip[12], ip[13], ip[14], ip[15]})
		dst := netip.AddrFrom4([4]byte{ip[16], ip[17], ip[18], ip[19]})
		if !f.hostOK(addrs, src) && !f.hostOK(addrs, dst) {
			return false
		}
	}
	return true
}

func (f *Filter) matchesIPv6(ip []byte) bool {
	if len(ip) < 40 || ip[0]>>4 != 6 {
		return false
	}
	nh := ip[6]
	if nh != 6 && nh != 17 {
		return false // extension headers: not matched (documented)
	}
	if !f.protoOK(nh) {
		return false
	}
	addrs, err := f.hostAddrs()
	if err != nil {
		return false
	}
	if len(f.Ports) > 0 {
		l4 := ip[40:]
		if len(l4) < 4 {
			return false
		}
		sport := int(uint16(l4[0])<<8 | uint16(l4[1]))
		dport := int(uint16(l4[2])<<8 | uint16(l4[3]))
		if !portIn(f.Ports, sport) && !portIn(f.Ports, dport) {
			return false
		}
	}
	if len(f.Hosts) > 0 {
		// A v4 host list can never match a v6 packet.
		if len(addrs) > 0 && addrs[0].Is4() {
			return false
		}
		src := netip.AddrFrom16([16]byte(ip[8:24]))
		dst := netip.AddrFrom16([16]byte(ip[24:40]))
		if !f.hostOK(addrs, src) && !f.hostOK(addrs, dst) {
			return false
		}
	}
	return true
}
