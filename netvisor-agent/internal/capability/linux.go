//go:build linux

package capability

import (
	"fmt"
	"net"
	"os"
	"time"
)

// Collect builds the capability sheet from the live host: /sys/class/net for
// interfaces (names, ifindex, MTU, operstate), the kernel interface table
// (getifaddrs via stdlib net.Interfaces — read-only, no packets) for IP
// addresses, and /proc/net/{tcp,tcp6,udp,udp6} for listening ports.
//
// This function is PASSIVE. It never sends a packet (see package doc).
func Collect(agentID string) (Sheet, error) {
	sheet := Sheet{
		Protocol:    1,
		AgentID:     agentID,
		GeneratedAt: time.Now().UTC().Format(time.RFC3339),
	}

	ifs, err := ParseSysfsInterfaces(os.DirFS("/sys/class/net"))
	if err != nil {
		return sheet, err
	}

	// IP addresses: stdlib net.Interfaces uses getifaddrs/ioctl — pure
	// local reads, no traffic.
	kif, err := net.Interfaces()
	if err != nil {
		return sheet, fmt.Errorf("enumerate interfaces: %w", err)
	}
	ipsByName := map[string][]string{}
	for _, ki := range kif {
		addrs, err := ki.Addrs()
		if err != nil {
			continue
		}
		for _, a := range addrs {
			if ipnet, ok := a.(*net.IPNet); ok {
				ipsByName[ki.Name] = append(ipsByName[ki.Name], ipnet.IP.String())
			}
		}
	}
	for i := range ifs {
		ifs[i].IPs = ipsByName[ifs[i].Name]
	}
	sheet.Interfaces = ifs

	// Listening ports: v4 and v6 merged per protocol.
	for proto, paths := range map[string][]string{
		"tcp": {"/proc/net/tcp", "/proc/net/tcp6"},
		"udp": {"/proc/net/udp", "/proc/net/udp6"},
	} {
		var merged []Listener
		for _, p := range paths {
			f, err := os.Open(p)
			if err != nil {
				continue // e.g. udp6 disabled in kernel
			}
			ls, err := ParseProcNetListeners(f, proto)
			f.Close()
			if err != nil {
				return sheet, fmt.Errorf("parse %s: %w", p, err)
			}
			merged = append(merged, ls...)
		}
		sortListeners(merged)
		seen := map[int]bool{}
		for _, l := range merged {
			if !seen[l.Port] {
				seen[l.Port] = true
				sheet.Listeners = append(sheet.Listeners, l)
			}
		}
	}
	return sheet, nil
}
