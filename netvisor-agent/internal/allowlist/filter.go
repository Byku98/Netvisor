package allowlist

import (
	"errors"
	"fmt"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
)

// Refusal error codes returned to NV (mirrored in PROTOCOL.md).
var (
	ErrPortNotAllowed      = errors.New("filter touches non-approved port(s)")
	ErrInterfaceNotAllowed = errors.New("interface not approved")
	ErrAnyPort             = errors.New("filter has no port constraint (any-port capture)")
	ErrUnfiltered          = errors.New("capture_all not allowed by local policy")
	ErrNoInterfaces        = errors.New("mission specifies no interfaces")
)

// CheckFilter enforces the allowlist against the structured mission filter.
//
// Because v1 filters are structured objects (not BPF text), this check is
// SOUND by construction: there are no negations or nested boolean trees to
// mis-parse. A filter captures only approved ports unless capture_all is
// set, and capture_all is gated by the manifest.
func (m *Manifest) CheckFilter(f protocol.Filter) error {
	if f.CaptureAll {
		if !m.AllowUnfilteredCapture {
			return fmt.Errorf("%w (capture_all rejected by local manifest)", ErrUnfiltered)
		}
		return nil
	}
	if len(f.Ports) == 0 {
		// Any-port capture: with no ports and no capture_all the filter
		// would pass traffic on arbitrary ports. Even with host
		// constraints this violates the approved-port guarantee.
		return ErrAnyPort
	}
	var bad []int
	for _, p := range f.Ports {
		if p < 1 || p > 65535 {
			return fmt.Errorf("port %d out of range", p)
		}
		if !m.PortApproved(p) {
			bad = append(bad, p)
		}
	}
	if len(bad) > 0 {
		return fmt.Errorf("%w: %v not in approved list", ErrPortNotAllowed, bad)
	}
	return nil
}

// CheckInterfaces enforces that every requested capture interface is
// approved AND that the mission requests at least one.
func (m *Manifest) CheckInterfaces(ifaces []string) error {
	if len(ifaces) == 0 {
		return ErrNoInterfaces
	}
	var bad []string
	for _, i := range ifaces {
		if !m.InterfaceApproved(i) {
			bad = append(bad, i)
		}
	}
	if len(bad) > 0 {
		return fmt.Errorf("%w: %v not in approved list", ErrInterfaceNotAllowed, bad)
	}
	return nil
}
