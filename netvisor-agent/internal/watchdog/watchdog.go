// Package watchdog implements the keepalive watchdog (decision #12): during
// an active connection, NV must ping at least every heartbeat_interval; if
// missed_pings consecutive intervals pass without a ping (3 x 5 s = ~15 s by
// default), the agent STOPS capture itself, retains buffered chunks and
// marks the mission orphaned.
package watchdog

import (
	"time"
)

// Policy configures the watchdog.
type Policy struct {
	Interval time.Duration // expected ping cadence
	Missed   int           // consecutive intervals without a ping that trip it
}

// MissedCounts returns how many full intervals elapsed since lastSeen.
func (p Policy) MissedCounts(now, lastSeen time.Time) int {
	if p.Interval <= 0 {
		return 0
	}
	return int(now.Sub(lastSeen) / p.Interval)
}

// Tripped reports whether the watchdog must fire now.
func (p Policy) Tripped(now, lastSeen time.Time) bool {
	if p.Missed <= 0 {
		return false
	}
	return p.MissedCounts(now, lastSeen) >= p.Missed
}

// Loop runs the watchdog against a live lastSeen source.
type Loop struct {
	Policy   Policy
	Now      func() time.Time
	LastSeen func() time.Time
	OnTrip   func(missed int)
}

// Run blocks until ctx is done, calling OnTrip once when Tripped fires.
// It ticks at half the interval so the trip latency stays within one
// interval of the theoretical deadline.
func (l *Loop) Run(stop <-chan struct{}) {
	interval := l.Policy.Interval / 2
	if interval <= 0 {
		interval = time.Second
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-stop:
			return
		case <-ticker.C:
			if l.Policy.Tripped(l.Now(), l.LastSeen()) {
				if l.OnTrip != nil {
					l.OnTrip(l.Policy.MissedCounts(l.Now(), l.LastSeen()))
				}
				return
			}
		}
	}
}
