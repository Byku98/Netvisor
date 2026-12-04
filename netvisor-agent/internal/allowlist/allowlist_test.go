package allowlist

import (
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
)

func testManifest() *Manifest {
	return &Manifest{
		ApprovedPorts:      []int{443, 9090},
		ApprovedInterfaces: []string{"eth0", "ens3"},
	}
}

func TestLoadManifest(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "allowlist.json")
	raw := `{
		"approved_ports": [443, 9090],
		"approved_interfaces": ["eth0", "ens3"],
		"allow_unfiltered_capture": false
	}`
	if err := os.WriteFile(path, []byte(raw), 0o600); err != nil {
		t.Fatal(err)
	}
	m, err := LoadManifest(path)
	if err != nil {
		t.Fatalf("load: %v", err)
	}
	if !m.PortApproved(443) || m.PortApproved(22) || !m.InterfaceApproved("eth0") {
		t.Fatalf("manifest semantics broken: %+v", m)
	}
}

func TestLoadManifestRejectsBadData(t *testing.T) {
	dir := t.TempDir()
	cases := map[string]string{
		"bad json":      `{not json}`,
		"port range":    `{"approved_ports":[0]}`,
		"port range hi": `{"approved_ports":[70000]}`,
		"dup port":      `{"approved_ports":[443,443]}`,
		"dup iface":     `{"approved_interfaces":["eth0","eth0"]}`,
		"empty iface":   `{"approved_interfaces":[""]}`,
	}
	for name, raw := range cases {
		path := filepath.Join(dir, name+".json")
		if err := os.WriteFile(path, []byte(raw), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := LoadManifest(path); err == nil {
			t.Errorf("%s: expected error", name)
		}
	}
}

func TestCheckFilterAcceptsApproved(t *testing.T) {
	m := testManifest()
	if err := m.CheckFilter(protocol.Filter{Proto: "tcp", Ports: []int{443}}); err != nil {
		t.Fatalf("single approved port: %v", err)
	}
	if err := m.CheckFilter(protocol.Filter{Proto: "any", Ports: []int{443, 9090}, Hosts: []string{"10.0.0.5"}}); err != nil {
		t.Fatalf("approved ports + host: %v", err)
	}
}

func TestCheckFilterRefusesNonApprovedPort(t *testing.T) {
	m := testManifest()
	err := m.CheckFilter(protocol.Filter{Proto: "tcp", Ports: []int{22}})
	if err == nil || !errors.Is(err, ErrPortNotAllowed) {
		t.Fatalf("want ErrPortNotAllowed, got %v", err)
	}
	// One bad port among good ones still refuses.
	err = m.CheckFilter(protocol.Filter{Proto: "tcp", Ports: []int{443, 22, 9090}})
	if err == nil || !errors.Is(err, ErrPortNotAllowed) {
		t.Fatalf("mixed list must refuse: %v", err)
	}
}

func TestCheckFilterEdgeCases(t *testing.T) {
	m := testManifest()

	// Any-port filter (no ports at all).
	if err := m.CheckFilter(protocol.Filter{Proto: "any"}); !errors.Is(err, ErrAnyPort) {
		t.Fatalf("no-ports filter must be ErrAnyPort, got %v", err)
	}
	// Host-only filter is still any-port capture.
	if err := m.CheckFilter(protocol.Filter{Proto: "any", Hosts: []string{"10.0.0.5"}}); !errors.Is(err, ErrAnyPort) {
		t.Fatalf("host-only filter must be ErrAnyPort, got %v", err)
	}
	// capture_all without local permission.
	if err := m.CheckFilter(protocol.Filter{Proto: "any", CaptureAll: true}); !errors.Is(err, ErrUnfiltered) {
		t.Fatalf("capture_all must be ErrUnfiltered, got %v", err)
	}
	// Port out of range.
	if err := m.CheckFilter(protocol.Filter{Proto: "tcp", Ports: []int{0}}); err == nil {
		t.Fatal("port 0 must be rejected")
	}
	if err := m.CheckFilter(protocol.Filter{Proto: "tcp", Ports: []int{65536}}); err == nil {
		t.Fatal("port 65536 must be rejected")
	}
}

func TestCheckFilterCaptureAllAllowedWhenConfigured(t *testing.T) {
	m := testManifest()
	m.AllowUnfilteredCapture = true
	if err := m.CheckFilter(protocol.Filter{Proto: "any", CaptureAll: true}); err != nil {
		t.Fatalf("capture_all with explicit permission must pass: %v", err)
	}
}

func TestCheckInterfaces(t *testing.T) {
	m := testManifest()
	if err := m.CheckInterfaces([]string{"eth0"}); err != nil {
		t.Fatalf("approved interface: %v", err)
	}
	if err := m.CheckInterfaces([]string{"eth0", "ens3"}); err != nil {
		t.Fatalf("multiple approved: %v", err)
	}
	if err := m.CheckInterfaces([]string{"eth1"}); !errors.Is(err, ErrInterfaceNotAllowed) {
		t.Fatalf("non-approved interface must refuse, got %v", err)
	}
	if err := m.CheckInterfaces(nil); !errors.Is(err, ErrNoInterfaces) {
		t.Fatalf("no interfaces must refuse, got %v", err)
	}
	if err := m.CheckInterfaces([]string{"eth0", "wlan0"}); err == nil {
		t.Fatal("mixed list must refuse")
	}
}
