// Package capability builds the agent's capability sheet (decision #9):
// host interfaces and listening ports, collected PASSIVELY.
//
// Design invariant (stated loudly, per the spec): NO code path in the agent
// generates network traffic other than (a) the capture itself and (b) the
// agent's own mTLS connection to NetVisor. Capability collection only READS
// local state: /sys/class/net, /proc/net/{tcp,tcp6,udp,udp6} and the kernel
// interface table. It never sends packets, never scans, never probes.
//
// The parsers in this file are pure (io.Reader / io.fs based) so they are
// unit-tested on any OS, including the Windows dev box.
package capability

import (
	"bufio"
	"fmt"
	"io"
	"io/fs"
	"sort"
	"strconv"
	"strings"
)

// ProtocolVersion is the capability-sheet schema version reported in hello.
const ProtocolVersion = 1

// Interface describes one host network interface.
type Interface struct {
	Name      string   `json:"name"`
	Ifindex   int      `json:"ifindex"`
	MTU       int      `json:"mtu"`
	OperState string   `json:"oper_state"`
	IPs       []string `json:"ips,omitempty"`
}

// Listener is one locally listening port, parsed from /proc/net/*.
type Listener struct {
	Proto string `json:"proto"` // "tcp" or "udp" (v4+v6 merged)
	Port  int    `json:"port"`
}

// Sheet is the full capability sheet reported in the hello message.
type Sheet struct {
	Protocol    int         `json:"protocol"`
	AgentID     string      `json:"agent_id"`
	GeneratedAt string      `json:"generated_at"` // RFC3339 UTC
	Interfaces  []Interface `json:"interfaces"`
	Listeners   []Listener  `json:"listeners"`
}

// ParseProcNetListeners parses /proc/net/tcp, tcp6, udp or udp6 and returns
// the ports in LISTEN state (0A) for the given proto ("tcp" or "udp").
//
// Format (kernel): sl local_address rem_address st ...
// local_address is HEXIP:HEXPORT.
func ParseProcNetListeners(r io.Reader, proto string) ([]Listener, error) {
	if proto != "tcp" && proto != "udp" {
		return nil, fmt.Errorf("proto must be tcp or udp, got %q", proto)
	}
	seen := map[int]bool{}
	var out []Listener
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 0, 64*1024), 1024*1024)
	for sc.Scan() {
		fields := strings.Fields(sc.Text())
		if len(fields) < 4 {
			continue
		}
		// Skip the header line ("sl local_address rem_address st ..."):
		// data lines start with a numeric slot counter ("0:", "12:", ...).
		slot := strings.TrimSuffix(fields[0], ":")
		if _, err := strconv.Atoi(slot); err != nil {
			continue
		}
		if fields[3] != listenState(proto) {
			continue
		}
		local := fields[1]
		i := strings.LastIndex(local, ":")
		if i < 0 {
			continue
		}
		port, err := strconv.ParseUint(local[i+1:], 16, 16)
		if err != nil {
			return nil, fmt.Errorf("bad port in %q: %w", local, err)
		}
		if port == 0 {
			// Unbound / autobind-pending socket (common in /proc/net/udp):
			// reporting port 0 as a "listening port" would be capability
			// sheet noise — filter it (spec decision #9).
			continue
		}
		if !seen[int(port)] {
			seen[int(port)] = true
			out = append(out, Listener{Proto: proto, Port: int(port)})
		}
	}
	if err := sc.Err(); err != nil {
		return nil, err
	}
	sortListeners(out)
	return out, nil
}

// listenState returns the /proc/net state code meaning "listening":
// 0A (TCP_LISTEN) for tcp, 07 (TCP_CLOSE — the listening slot) for udp.
func listenState(proto string) string {
	if proto == "udp" {
		return "07"
	}
	return "0A"
}

// ParseSysfsInterfaces enumerates /sys/class/net (as an fs.FS so tests can
// inject fixtures): one directory per interface with ifindex, mtu, operstate.
func ParseSysfsInterfaces(fsys fs.FS) ([]Interface, error) {
	entries, err := fs.ReadDir(fsys, ".")
	if err != nil {
		return nil, fmt.Errorf("read /sys/class/net: %w", err)
	}
	var out []Interface
	for _, e := range entries {
		ifc := Interface{Name: e.Name(), OperState: "unknown"}
		if v, err := readSmallFile(fsys, e.Name()+"/ifindex"); err == nil {
			ifc.Ifindex, _ = strconv.Atoi(v)
		}
		if v, err := readSmallFile(fsys, e.Name()+"/mtu"); err == nil {
			ifc.MTU, _ = strconv.Atoi(v)
		}
		if v, err := readSmallFile(fsys, e.Name()+"/operstate"); err == nil {
			ifc.OperState = v
		}
		out = append(out, ifc)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out, nil
}

func readSmallFile(fsys fs.FS, name string) (string, error) {
	b, err := fs.ReadFile(fsys, name)
	if err != nil {
		return "", err
	}
	return strings.TrimSpace(string(b)), nil
}

func sortListeners(l []Listener) {
	sort.Slice(l, func(i, j int) bool {
		if l[i].Proto != l[j].Proto {
			return l[i].Proto < l[j].Proto
		}
		return l[i].Port < l[j].Port
	})
}
