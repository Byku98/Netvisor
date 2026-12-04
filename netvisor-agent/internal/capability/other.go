//go:build !linux

package capability

import "errors"

// Collect is Linux-only: the agent's capture and capability sheet are
// defined against /sys/class/net and /proc/net/*. The Windows dev box only
// compiles and unit-tests the pure parsers (see parse_test.go).
func Collect(agentID string) (Sheet, error) {
	return Sheet{}, errors.New("capability collection requires linux")
}
