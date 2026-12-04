package watchdog

import (
	"testing"
	"time"
)

func TestTripAfterThreeMissedPings(t *testing.T) {
	p := Policy{Interval: 5 * time.Second, Missed: 3}
	last := time.Unix(1764670000, 0)

	if p.Tripped(last.Add(4*time.Second), last) {
		t.Fatal("inside first interval must not trip")
	}
	if p.Tripped(last.Add(10*time.Second), last) {
		t.Fatal("2 missed intervals must not trip")
	}
	if !p.Tripped(last.Add(15*time.Second), last) {
		t.Fatal("3 missed intervals must trip (~15 s per decision #12)")
	}
	// The ~15s reconnect window: a ping at 14.9s still saves the mission.
	if p.Tripped(last.Add(14999*time.Millisecond), last) {
		t.Fatal("just under the third interval must not trip")
	}
}

func TestMissedCounts(t *testing.T) {
	p := Policy{Interval: 5 * time.Second, Missed: 3}
	last := time.Unix(1764670000, 0)
	if got := p.MissedCounts(last.Add(12*time.Second), last); got != 2 {
		t.Fatalf("MissedCounts(12s) = %d, want 2", got)
	}
	if got := p.MissedCounts(last.Add(1*time.Second), last); got != 0 {
		t.Fatalf("MissedCounts(1s) = %d, want 0", got)
	}
}

func TestZeroPolicyNeverTrips(t *testing.T) {
	p := Policy{}
	last := time.Unix(1764670000, 0)
	if p.Tripped(last.Add(time.Hour), last) {
		t.Fatal("zero policy must never trip")
	}
}
