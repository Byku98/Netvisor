// Package allowlist enforces the agent-side port/interface allowlist
// (decision #13.5): the agent refuses any mission whose filter touches
// non-approved ports or interfaces. Refusal is always explicit (error back
// to NV + audit event) — never silent.
//
// The manifest is a small JSON file rendered by Ansible from the
// customer-approved port list (decision #3).
package allowlist

import (
	"encoding/json"
	"fmt"
	"os"
	"sort"
)

// Manifest is the deploy-time allowlist.
type Manifest struct {
	ApprovedPorts []int `json:"approved_ports"`
	// ApprovedInterfaces restricts which host interfaces may be captured;
	// an empty list means NO interface is approved.
	ApprovedInterfaces []string `json:"approved_interfaces"`
	// AllowUnfilteredCapture (default false) is the ONLY way a mission with
	// capture_all=true (empty filter) may run. Keep it false on any host
	// where the approved-port guarantee matters.
	AllowUnfilteredCapture bool `json:"allow_unfiltered_capture"`
}

// LoadManifest reads and validates the manifest file.
func LoadManifest(path string) (*Manifest, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read allowlist %s: %w", path, err)
	}
	var m Manifest
	if err := json.Unmarshal(raw, &m); err != nil {
		return nil, fmt.Errorf("parse allowlist %s: %w", path, err)
	}
	if err := m.Validate(); err != nil {
		return nil, fmt.Errorf("allowlist %s: %w", path, err)
	}
	return &m, nil
}

// Validate checks port ranges and sorts the lists for deterministic errors.
func (m *Manifest) Validate() error {
	seen := map[int]bool{}
	for _, p := range m.ApprovedPorts {
		if p < 1 || p > 65535 {
			return fmt.Errorf("approved port %d out of range", p)
		}
		if seen[p] {
			return fmt.Errorf("duplicate approved port %d", p)
		}
		seen[p] = true
	}
	sort.Ints(m.ApprovedPorts)
	iseen := map[string]bool{}
	for _, i := range m.ApprovedInterfaces {
		if i == "" {
			return fmt.Errorf("empty interface name in allowlist")
		}
		if iseen[i] {
			return fmt.Errorf("duplicate approved interface %q", i)
		}
		iseen[i] = true
	}
	sort.Strings(m.ApprovedInterfaces)
	return nil
}

// PortApproved reports whether p is on the approved list.
func (m *Manifest) PortApproved(p int) bool {
	for _, a := range m.ApprovedPorts {
		if a == p {
			return true
		}
	}
	return false
}

// InterfaceApproved reports whether name is on the approved list.
func (m *Manifest) InterfaceApproved(name string) bool {
	for _, a := range m.ApprovedInterfaces {
		if a == name {
			return true
		}
	}
	return false
}
