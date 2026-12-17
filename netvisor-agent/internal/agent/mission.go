package agent

import (
	"context"
	"errors"
	"fmt"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/buffer"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/capture"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/chunker"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/watchdog"
)

// MissionState is the pinned set of mission lifecycle states (reported to
// NV via mission_status / mission_complete).
type MissionState string

const (
	StateStarting  MissionState = "starting"
	StateRunning   MissionState = "running"
	StateCompleted MissionState = "completed"
	StateStopped   MissionState = "stopped"
	StateOrphaned  MissionState = "orphaned"
	StateFailed    MissionState = "failed"
)

// Interface-degradation recovery (issue #84): after a non-timeout read
// error on one capture interface the agent closes that source and tries
// to reopen the same interface up to readRecoveryAttempts times,
// readRecoveryBackoff apart. If every attempt fails the interface is
// marked dead and the mission keeps capturing on the remaining interfaces.
const (
	readRecoveryAttempts = 2
	readRecoveryBackoff  = time.Second
)

// Terminal reports whether the state ends the mission (and its watchdog).
func (s MissionState) Terminal() bool {
	switch s {
	case StateCompleted, StateStopped, StateOrphaned, StateFailed:
		return true
	}
	return false
}

// captureFilterFrom converts the protocol filter to the capture package's
// value type (single conversion point; used by offer validation and the
// mission runner). selfPort is the agent's own listen port for the
// self-traffic exclusion (issue #18) — an AGENT-LOCAL addition: the port
// rides this conversion, NOT protocol.Filter, so the signed mission
// payload is byte-for-byte unchanged.
func captureFilterFrom(f protocol.Filter, selfPort int) capture.Filter {
	return capture.Filter{
		Proto:      f.Proto,
		Ports:      f.Ports,
		Hosts:      f.Hosts,
		CaptureAll: f.CaptureAll,
		SelfPort:   selfPort,
	}
}

// Mission is one accepted capture task and its runtime state.
type Mission struct {
	id      string
	payload protocol.MissionPayload
	filter  capture.Filter
	agent   *Agent

	ctx     context.Context
	cancelF context.CancelFunc

	buf *buffer.Buffer

	// Two-phase synchronized start (issue #16): closed exactly once when
	// the mission_release frame arrives — the signal that opens the
	// packet sources. Until then the mission is PREPARED only.
	releaseCh   chan struct{}
	releaseOnce sync.Once

	mu            sync.Mutex
	state         MissionState
	endState      string // stop reason / terminal detail
	endedAt       time.Time
	chunksSent    uint64
	chunksAcked   uint64
	chunksDropped uint64
	packets       uint64
	bytes         int64

	// Interface degradation tracking (issue #84): dead capture interfaces
	// (open failures or read errors whose reopen attempts were exhausted)
	// recorded for the terminal detail, plus how many opened sources are
	// still live so the mission fails only when NONE remain.
	deadIfaces  map[string]string
	deadOrder   []string
	liveSources int
}

// release signals the prepared mission to open its capture (idempotent:
// a duplicate mission_release is a no-op).
func (ms *Mission) release() {
	ms.releaseOnce.Do(func() { close(ms.releaseCh) })
}

// cancel records the stop reason (first one wins) and cancels the context.
func (ms *Mission) cancel(reason string) {
	ms.mu.Lock()
	if ms.endState == "" {
		ms.endState = reason
	}
	ms.mu.Unlock()
	ms.cancelF()
}

// cancelReason reads the recorded stop reason.
func (ms *Mission) cancelReason() string {
	ms.mu.Lock()
	defer ms.mu.Unlock()
	return ms.endState
}

// markInterfaceDead records that one capture interface can no longer be
// read (issue #84) and returns how many live capture sources remain.
func (ms *Mission) markInterfaceDead(name, errText string) int {
	ms.mu.Lock()
	defer ms.mu.Unlock()
	if ms.deadIfaces == nil {
		ms.deadIfaces = map[string]string{}
	}
	if _, exists := ms.deadIfaces[name]; !exists {
		ms.deadIfaces[name] = errText
		ms.deadOrder = append(ms.deadOrder, name)
		if ms.liveSources > 0 {
			ms.liveSources--
		}
	}
	return ms.liveSources
}

// setLiveSources records how many opened capture sources start live.
func (ms *Mission) setLiveSources(n int) {
	ms.mu.Lock()
	ms.liveSources = n
	ms.mu.Unlock()
}

// deadSummary renders the dead interfaces for terminal details (e.g.
// "wlp1s0: network is down, eth0: no such device").
func (ms *Mission) deadSummary() string {
	ms.mu.Lock()
	defer ms.mu.Unlock()
	if len(ms.deadOrder) == 0 {
		return ""
	}
	parts := make([]string, 0, len(ms.deadOrder))
	for _, name := range ms.deadOrder {
		parts = append(parts, name+": "+ms.deadIfaces[name])
	}
	return strings.Join(parts, ", ")
}

// degradedNote returns the additive terminal-detail suffix for a mission
// that lost at least one capture interface ("degraded: <iface>: <err>,
// ..."), or "" when nothing degraded (issue #84).
func (ms *Mission) degradedNote() string {
	summary := ms.deadSummary()
	if summary == "" {
		return ""
	}
	return "degraded: " + summary
}

// droppedNote returns the additive terminal-detail suffix for a mission
// that dropped at least one chunk (buffer overflow or oversize):
// "dropped: N chunks" ("dropped: 1 chunk" when singular), or "" when no
// chunk was dropped (issue #77).
func (ms *Mission) droppedNote() string {
	ms.mu.Lock()
	dropped := ms.chunksDropped
	ms.mu.Unlock()
	if dropped == 0 {
		return ""
	}
	if dropped == 1 {
		return "dropped: 1 chunk"
	}
	return fmt.Sprintf("dropped: %d chunks", dropped)
}

// appendDetailNote appends an additive terminal-detail suffix, keeping the
// base token FIRST so existing base-token parsing stays intact.
func appendDetailNote(detail, note string) string {
	if note == "" {
		return detail
	}
	if detail == "" {
		return note
	}
	return detail + "; " + note
}

// offer validates and (if accepted) starts a mission. Refusals are always
// explicit: error frame back to NV + audit event (decision #13.5).
func (a *Agent) offer(m protocol.Mission, nvCN string) {
	// The offer frame itself proves NV was just alive: refresh the
	// mission watchdog's keepalive timestamp.
	a.mu.Lock()
	a.lastSeen = a.d.Now()
	a.mu.Unlock()

	p := m.Payload
	refuse := func(code, detail string) {
		a.d.Audit.Log("mission_refuse", p.MissionID, code+": "+detail)
		_ = a.sink.sendJSON(protocol.FrameMissionRefuse, protocol.MissionRefuse{
			Type: "mission_refuse", MissionID: p.MissionID, Code: code, Detail: detail,
		})
	}

	if nvCN != a.d.Cfg.NVClientCN {
		refuse("bad_request", fmt.Sprintf("NV client cert CN %q is not the configured %q", nvCN, a.d.Cfg.NVClientCN))
		return
	}
	// 1. Signature over the canonical payload, verified with the PINNED
	//    NV key (decision #13.2). The payload is re-serialized locally, so
	//    any tampering or re-encoding difference breaks verification.
	if err := a.d.Verif.Verify(p, m.Sig); err != nil {
		refuse("bad_signature", err.Error())
		return
	}
	// 2. Host identity must match this agent.
	if p.Host != a.d.Identity {
		refuse("bad_host", fmt.Sprintf("mission host %q != agent identity %q", p.Host, a.d.Identity))
		return
	}
	// 3. Local panic file = operator emergency brake (decision #13.6).
	if _, err := os.Stat(a.d.Cfg.PanicFile); err == nil {
		refuse("panic_file", "panic file exists: "+a.d.Cfg.PanicFile)
		return
	}
	now := a.d.Now()
	// 4. Time window + hard caps (decisions #13.4, #20, #22).
	end, err := time.Parse(time.RFC3339, p.WindowEnd)
	if err != nil {
		refuse("window", "window_end: "+err.Error())
		return
	}
	if now.After(end) {
		refuse("window", "window already ended")
		return
	}
	if p.WindowStart != "" {
		start, err := time.Parse(time.RFC3339, p.WindowStart)
		if err != nil {
			refuse("window", "window_start: "+err.Error())
			return
		}
		if start.Sub(now) > 2*time.Minute {
			refuse("window", "window starts too far in the future")
			return
		}
		if dur := end.Sub(start); dur > time.Duration(a.d.Cfg.MaxMissionSeconds)*time.Second {
			refuse("limits", fmt.Sprintf("mission duration %s exceeds cap %ds", dur, a.d.Cfg.MaxMissionSeconds))
			return
		}
	}
	if dur := end.Sub(now); dur > time.Duration(a.d.Cfg.MaxMissionSeconds)*time.Second {
		refuse("limits", fmt.Sprintf("remaining window %s exceeds cap %ds", dur, a.d.Cfg.MaxMissionSeconds))
		return
	}
	if p.MaxBytes > a.d.Cfg.MaxMissionBytes {
		refuse("limits", fmt.Sprintf("mission max_bytes %d exceeds agent cap %d", p.MaxBytes, a.d.Cfg.MaxMissionBytes))
		return
	}
	if p.ChunkSeconds != 0 && (p.ChunkSeconds < 1 || p.ChunkSeconds > 300) {
		refuse("limits", "chunk_seconds out of range")
		return
	}
	// 5. Concurrency cap (decision #20).
	a.mu.Lock()
	busy := a.active >= a.d.Cfg.MaxConcurrent
	a.mu.Unlock()
	if busy {
		refuse("busy", fmt.Sprintf("already running %d missions", a.d.Cfg.MaxConcurrent))
		return
	}
	// 6. Allowlist: interfaces AND filter (decision #13.5).
	//
	// v1.14.3 deviation (user decision 2026-12-07): an EMPTY interface
	// selection is NOT a refusal — it means ALL approved interfaces,
	// resolved from the allowlist manifest (they are pre-approved by
	// definition). NV omits the checkbox entirely, so interfaces=null is
	// the "capture on every approved interface" mission shape.
	if len(p.Interfaces) == 0 {
		if len(a.d.Allow.ApprovedInterfaces) == 0 {
			// Same refusal path as before the deviation: with no
			// approved interfaces there is nothing to capture.
			refuse("unknown_interface", "no approved interfaces in the allowlist manifest")
			return
		}
		p.Interfaces = append([]string(nil), a.d.Allow.ApprovedInterfaces...)
		// The resolved list becomes THE mission's interface list: the
		// signature was verified above over the original payload, and the
		// runner opens one source per entry below.
		m.Payload.Interfaces = p.Interfaces
	}
	// Duplicate interface names would create two capture slots with the
	// same name while dead-interface tracking keys by name (issue #84) —
	// refuse them explicitly so the live-source count cannot get stuck.
	seenInterfaces := make(map[string]bool, len(p.Interfaces))
	for _, name := range p.Interfaces {
		if seenInterfaces[name] {
			refuse("bad_request", fmt.Sprintf("duplicate interface %q in mission request", name))
			return
		}
		seenInterfaces[name] = true
	}
	if err := a.d.Allow.CheckInterfaces(p.Interfaces); err != nil {
		refuse("unknown_interface", err.Error())
		return
	}
	if err := a.d.Allow.CheckFilter(p.Filter); err != nil {
		refuse("filter_not_allowed", err.Error())
		return
	}
	known := map[string]bool{}
	for _, i := range a.d.Caps().Interfaces {
		known[i.Name] = true
	}
	for _, i := range p.Interfaces {
		if !known[i] {
			refuse("unknown_interface", "interface "+i+" does not exist on this host")
			return
		}
	}
	f := captureFilterFrom(p.Filter, a.d.Cfg.ListenPort())
	if err := f.Validate(); err != nil {
		refuse("filter_not_allowed", err.Error())
		return
	}

	a.d.Audit.Log("mission_accept", p.MissionID,
		fmt.Sprintf("owner=%q reason=%q interfaces=%v filter=%+v", p.Owner, p.Reason, p.Interfaces, p.Filter))
	_ = a.sink.sendJSON(protocol.FrameMissionAccept, protocol.MissionAccept{
		Type: "mission_accept", MissionID: p.MissionID,
	})
	ms := a.newMission(m)
	a.mu.Lock()
	a.missions[ms.id] = ms
	a.active++
	a.mu.Unlock()
	// Two-phase synchronized start (issue #16): the mission is PREPARED
	// here (filter + buffer built, nothing opened). The capture opens
	// only when NV's mission_release frame arrives — supervisePrepared
	// owns the wait, the release-timeout abort and the slot.
	go a.supervisePrepared(ms)
}

// newMission builds the mission runtime object. In the two-phase flow
// this IS the preparation step: filter + buffer exist, but NO packet
// source is opened until the release signal fires (issue #16).
func (a *Agent) newMission(m protocol.Mission) *Mission {
	p := m.Payload
	ctx, cancelF := context.WithCancel(context.Background())
	ms := &Mission{
		id:        p.MissionID,
		payload:   p,
		filter:    captureFilterFrom(p.Filter, a.d.Cfg.ListenPort()),
		agent:     a,
		ctx:       ctx,
		cancelF:   cancelF,
		state:     StateStarting,
		releaseCh: make(chan struct{}),
	}
	ms.buf = buffer.New(a.d.Cfg.BufferBytes, a.d.Cfg.MaxRetries, func(c buffer.Chunk, reason string) {
		a.d.Audit.Log("chunk_drop", p.MissionID,
			fmt.Sprintf("seq=%d reason=%s bytes=%d", c.Seq, reason, len(c.Data)))
		ms.mu.Lock()
		ms.chunksDropped++
		ms.mu.Unlock()
	})
	return ms
}

// statsAdd adjusts counters under the mission lock.
func (ms *Mission) statsAdd(packets int, bytes int64, sent, acked int) {
	ms.mu.Lock()
	ms.packets += uint64(packets)
	ms.bytes += bytes
	ms.chunksSent += uint64(sent)
	ms.chunksAcked += uint64(acked)
	ms.mu.Unlock()
}

func (ms *Mission) setState(state MissionState) {
	ms.mu.Lock()
	ms.state = state
	ms.mu.Unlock()
}

func (ms *Mission) getState() MissionState {
	ms.mu.Lock()
	defer ms.mu.Unlock()
	return ms.state
}

func (a *Agent) sendStatus(ms *Mission, detail string) {
	ms.mu.Lock()
	st := protocol.MissionStatus{
		Type: "mission_status", MissionID: ms.id, State: string(ms.state), Detail: detail,
		Packets:        ms.packets,
		Bytes:          uint64(ms.bytes),
		ChunksSent:     ms.chunksSent,
		ChunksAcked:    ms.chunksAcked,
		ChunksDropped:  ms.chunksDropped,
		ChunksBuffered: ms.buf.Len(),
	}
	ms.mu.Unlock()
	_ = a.sink.sendJSON(protocol.FrameMissionStatus, st)
}

// sendCompletion emits the mission_complete frame — the FINAL message of a
// finished mission and Branch 2's finalization signal (PROTOCOL.md §3).
func (a *Agent) sendCompletion(ms *Mission, detail string) {
	ms.mu.Lock()
	st := protocol.MissionComplete{
		Type: "mission_complete", MissionID: ms.id, State: string(ms.state), Detail: detail,
		Packets: ms.packets, Bytes: uint64(ms.bytes),
		ChunksSent: ms.chunksSent, ChunksDropped: ms.chunksDropped,
	}
	ms.mu.Unlock()
	_ = a.sink.sendJSON(protocol.FrameMissionComplete, st)
}

// chunkerOptions resolves the mission's chunking parameters.
func (a *Agent) chunkerOptions(p protocol.MissionPayload) chunker.Options {
	secs := a.d.Cfg.ChunkSeconds
	if p.ChunkSeconds > 0 {
		secs = p.ChunkSeconds
	}
	return chunker.Options{
		ChunkSeconds:  time.Duration(secs) * time.Second,
		MaxChunkBytes: a.d.Cfg.ChunkMaxBytes,
		SnapLen:       uint32(a.d.Cfg.Snaplen),
	}
}

// finalStateFor maps a mission's stop reason onto its terminal state
// (the shared mapping of runMission's supervisor and the armed-mission
// paths — one table so the two can never drift).
func finalStateFor(reason string) MissionState {
	switch reason {
	case "window_end", "size_cap", "agent_shutdown":
		return StateCompleted
	case "stopped":
		return StateStopped
	case "orphaned":
		return StateOrphaned
	}
	return StateFailed
}

// captureSlot owns the CURRENT packet source of one mission interface so
// its reader can swap it after a recoverable read error (issue #84) and
// mission teardown can always close the source that is actually live.
type captureSlot struct {
	mu     sync.Mutex
	name   string
	src    PacketSource
	closed bool
}

func (s *captureSlot) current() PacketSource {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.src
}

// detach removes and returns the current source (nil if already detached).
// The caller owns closing it.
func (s *captureSlot) detach() PacketSource {
	s.mu.Lock()
	defer s.mu.Unlock()
	old := s.src
	s.src = nil
	return old
}

// install stores newSrc as the current source; returns false when the slot
// was already closed by mission teardown (the caller must close newSrc).
func (s *captureSlot) install(newSrc PacketSource) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closed {
		return false
	}
	s.src = newSrc
	return true
}

// close closes the slot and its current source (idempotent).
func (s *captureSlot) close() {
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return
	}
	s.closed = true
	old := s.src
	s.src = nil
	s.mu.Unlock()
	if old != nil {
		_ = old.Close()
	}
}

// openCapture opens one capture interface through the agent's opener. A
// non-nil source with a non-nil error is a degraded open (BPF attach
// failed): audited, never fatal. The caller owns closing the source.
func (a *Agent) openCapture(ms *Mission, name string, prog []capture.Insn) (PacketSource, error) {
	src, err := a.d.Open(name, capture.OpenOptions{
		Snaplen: a.d.Cfg.Snaplen,
		Promisc: false, // v1: promiscuous stays opt-in for a later iteration
		Filter:  prog,
	})
	if src != nil && err != nil {
		a.d.Audit.Log("bpf_attach_degraded", ms.id, "iface="+name+": "+err.Error())
	}
	return src, err
}

// reopenWithRetry attempts to recover one capture interface after a
// non-timeout read error (issue #84): at most readRecoveryAttempts reopens,
// readRecoveryBackoff apart, interruptible by mission cancellation. Returns
// nil when every attempt failed or the mission is terminating.
func (a *Agent) reopenWithRetry(ms *Mission, name string, prog []capture.Insn) PacketSource {
	for attempt := 1; attempt <= readRecoveryAttempts; attempt++ {
		if attempt > 1 {
			timer := time.NewTimer(readRecoveryBackoff)
			select {
			case <-ms.ctx.Done():
				timer.Stop()
				return nil
			case <-timer.C:
			}
		}
		if ms.ctx.Err() != nil {
			return nil
		}
		src, _ := a.openCapture(ms, name, prog)
		if src != nil {
			return src
		}
	}
	return nil
}

// abortBeforeCapture converges an armed mission to its terminal path when
// its context is ALREADY cancelled at the moment the capture would open —
// the stop+release select race (issue #16 review): if mission_stop (or an
// agent shutdown / orphan) and mission_release are both select-ready,
// Go may pick the release branch, and opening packet sources under a
// cancelled context would let the capture "blink open" before converging
// to stopped. The same guard covers the source-opening loop itself (a
// stop landing mid-open closes what was opened). Reports the terminal
// state from the recorded cancel reason. Returns true when the mission
// was aborted here (the caller must NOT open the capture).
func (a *Agent) abortBeforeCapture(ms *Mission, opened []PacketSource) bool {
	if ms.ctx.Err() == nil {
		return false
	}
	for _, s := range opened {
		_ = s.Close()
	}
	reason := ms.cancelReason()
	a.d.Audit.Log("mission_aborted_before_capture", ms.id,
		fmt.Sprintf("mission already %q when the capture would open; sources stay closed", reason))
	a.finishMission(ms, finalStateFor(reason), reason)
	return true
}

// supervisePrepared owns an ACCEPTED-but-not-yet-released mission
// (two-phase synchronized start, issue #16): it holds the agent's
// concurrency slot, waits for NV's mission_release, and on release hands
// over to runMission (which opens the packet sources and streams). Three
// exits:
//
//   - release: the normal path — the capture opens; the effective window
//     starts at RELEASE (runMission computes end = min(release + cap,
//     window_end), so the arm delay shortens the capture but never
//     extends it past the signed window_end);
//   - release timeout (ArmTimeoutSeconds + ReleaseGraceSeconds after the
//     accept): NV's release never arrived (NV died/restarted, or the
//     mission failed its arm phase) — the agent aborts the prepared
//     mission itself: audit mission_release_timeout, the buffer is still
//     empty so nothing is lost, the slot is freed, and NV is told via the
//     terminal status/complete frames (its task slot frees even though
//     the mission never captured);
//   - mission context cancelled (mission_stop while armed, agent
//     shutdown, agent-level orphan): reported like any terminal mission.
//
// The keepalive watchdog does NOT run during the arm phase (it is owned
// by runMission); the release timeout is the arm-phase safety net.
func (a *Agent) supervisePrepared(ms *Mission) {
	defer func() {
		a.mu.Lock()
		if a.active > 0 {
			a.active--
		}
		a.mu.Unlock()
	}()
	timeout := time.Duration(a.d.Cfg.ArmTimeoutSeconds+a.d.Cfg.ReleaseGraceSeconds) * time.Second
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case <-ms.releaseCh:
		// The release won the select — but a stop/shutdown may have
		// cancelled the context in the same instant (both select cases
		// ready; Go picks randomly). Never open the capture under a
		// cancelled context (issue #16 review).
		if a.abortBeforeCapture(ms, nil) {
			return
		}
		a.d.Audit.Log("mission_released", ms.id, "release received; opening capture")
		a.runMission(ms)
	case <-timer.C:
		a.d.Audit.Log("mission_release_timeout", ms.id,
			fmt.Sprintf("no release within %s; aborting the prepared mission (buffer empty, nothing lost)", timeout))
		a.finishMission(ms, StateFailed, "mission_release_timeout")
	case <-ms.ctx.Done():
		reason := ms.cancelReason()
		a.finishMission(ms, finalStateFor(reason), reason)
	}
}

// runMission executes the capture: opens interfaces, feeds the chunker,
// delivers chunks (ack-then-delete, max_retries) and enforces hard caps.
//
// The keepalive watchdog (decision #12) is MISSION-SCOPED: it is owned and
// run by this function for the whole mission lifetime — across NV
// reconnects — and trips only when no frames arrive from NV for
// missed_pings heartbeat intervals. Connection handlers only FEED it (they
// refresh the agent's last-seen timestamp); they do not own it.
//
// runMission runs ONLY after the release (two-phase start, issue #16):
// supervisePrepared owns the concurrency slot for the whole mission
// lifetime (armed + capturing) and frees it when this returns.
func (a *Agent) runMission(ms *Mission) {
	p := ms.payload
	a.d.Audit.Log("mission_start", ms.id, fmt.Sprintf("interfaces=%v", p.Interfaces))

	// No capture backend (non-Linux build or test harness): fail cleanly
	// instead of dereferencing a nil opener.
	if a.d.Open == nil {
		a.finishMission(ms, StateFailed, "no capture backend available")
		return
	}

	// End time: min(window_end, start + max_mission_seconds).
	start := a.d.Now()
	end, err := time.Parse(time.RFC3339, p.WindowEnd)
	if err != nil {
		end = start.Add(time.Duration(a.d.Cfg.MaxMissionSeconds) * time.Second)
	}
	if cap := start.Add(time.Duration(a.d.Cfg.MaxMissionSeconds) * time.Second); end.After(cap) {
		end = cap
	}
	maxBytes := p.MaxBytes
	if maxBytes <= 0 || maxBytes > a.d.Cfg.MaxMissionBytes {
		maxBytes = a.d.Cfg.MaxMissionBytes
	}

	// Open packet sources (Linux AF_PACKET). Compiled cBPF is attached as
	// an optimization; the userspace matcher always runs too. A
	// capture_all mission without a self-port needs no program (plain
	// accept-all); WITH a self-port (issue #18) it attaches the exclusion
	// program so the kernel drops the agent's own transport before it can
	// ever be captured.
	sources := make([]PacketSource, 0, len(p.Interfaces))
	closeAll := func() {
		for _, s := range sources {
			_ = s.Close()
		}
	}
	var prog []capture.Insn
	type openFailure struct {
		name string
		err  string
	}
	var openFails []openFailure
	for _, name := range p.Interfaces {
		// Race guard (issue #16 review): a stop/shutdown that landed
		// between the release select and this open — or mid-open — must
		// not blink the capture open under a cancelled context. Close
		// whatever was opened and converge to the terminal path.
		if a.abortBeforeCapture(ms, sources) {
			return
		}
		if !ms.filter.CaptureAll || ms.filter.SelfPort > 0 {
			prog, err = capture.Compile(ms.filter, a.d.Cfg.Snaplen)
			if err != nil {
				closeAll()
				a.finishMission(ms, StateFailed, "bpf compile: "+err.Error())
				return
			}
		}
		src, openErr := a.openCapture(ms, name, prog)
		if src == nil {
			// Open failure (issue #84): keep trying the remaining
			// interfaces instead of killing the mission here. If at
			// least one interface opens, this one is marked dead after
			// the loop; only a mission with ZERO opened sources fails.
			errText := "open failed"
			if openErr != nil {
				errText = openErr.Error()
			}
			openFails = append(openFails, openFailure{name: name, err: errText})
			continue
		}
		sources = append(sources, src)
	}
	// Same guard after the LAST open: the context may have been cancelled
	// while the final source opened — never report running under a
	// cancelled context.
	if a.abortBeforeCapture(ms, sources) {
		return
	}
	if len(sources) == 0 {
		// ZERO interfaces opened: fail the mission as before (the
		// historical single-open detail, first failing interface).
		if len(openFails) == 0 {
			a.finishMission(ms, StateFailed, "open: no capture interfaces")
			return
		}
		first := openFails[0]
		a.finishMission(ms, StateFailed, "open "+first.name+": "+first.err)
		return
	}
	// At least one interface opened: any open failures degrade the
	// mission to the healthy interfaces (issue #84). Mark them before
	// recording the live source count so only read-time deaths decrement it.
	for _, f := range openFails {
		ms.markInterfaceDead(f.name, f.err)
		a.d.Audit.Log("capture_interface_dead", ms.id,
			fmt.Sprintf("iface=%s: %s", f.name, f.err))
	}
	ms.setLiveSources(len(sources))
	slots := make([]*captureSlot, 0, len(sources))
	for _, src := range sources {
		slots = append(slots, &captureSlot{name: src.Name(), src: src})
	}
	closeSlots := func() {
		for _, slot := range slots {
			slot.close()
		}
	}
	ms.setState(StateRunning)
	a.sendStatus(ms, "capture started")

	// Mission-scoped keepalive watchdog: trips when NV stops sending
	// frames (pings) for missed_pings intervals — even across reconnects —
	// and stops with the mission reaching a terminal state.
	policy := watchdog.Policy{
		Interval: time.Duration(a.d.Cfg.HeartbeatIntervalSeconds) * time.Second,
		Missed:   a.d.Cfg.MissedPings,
	}
	wd := &watchdog.Loop{
		Policy:   policy,
		Now:      a.d.Now,
		LastSeen: a.lastSeenTime,
		OnTrip: func(missed int) {
			a.d.Audit.Log("watchdog_tripped", ms.id, fmt.Sprintf("%d missed pings", missed))
			ms.cancel("orphaned")
		},
	}
	wdDone := make(chan struct{})
	go func() {
		defer close(wdDone)
		wd.Run(ms.ctx.Done())
	}()

	// Chunk pipeline: readers -> chunker -> out chan -> deliverer.
	out := make(chan chunker.Chunk, 8)
	ck := chunker.New(a.chunkerOptions(p), func(ch chunker.Chunk) {
		select {
		case out <- ch:
		case <-ms.ctx.Done():
		}
	})

	var readerWG sync.WaitGroup
	for _, slot := range slots {
		readerWG.Add(1)
		go func(slot *captureSlot) {
			defer readerWG.Done()
			cur := slot.current()
			for {
				pkt, ts, err := cur.ReadPacket()
				if err != nil {
					if errors.Is(err, capture.ErrReadTimeout) {
						// Read-tick (SO_RCVTIMEO): not a failure — check
						// the mission context and keep reading. This is
						// what makes STOP responsive on quiet interfaces.
						select {
						case <-ms.ctx.Done():
							return
						default:
							continue
						}
					}
					select {
					case <-ms.ctx.Done():
						return // expected during shutdown
					default:
					}
					// Non-timeout read error (issue #84): audit it, close
					// THIS source only, then try a bounded reopen before
					// marking the interface dead.
					a.d.Audit.Log("capture_read_error", ms.id,
						fmt.Sprintf("iface=%s: %v", slot.name, err))
					if old := slot.detach(); old != nil {
						_ = old.Close()
					}
					newSrc := a.reopenWithRetry(ms, slot.name, prog)
					if newSrc == nil {
						if ms.ctx.Err() != nil {
							return // mission terminating; not a degrade
						}
						deadText := err.Error()
						live := ms.markInterfaceDead(slot.name, deadText)
						a.d.Audit.Log("capture_interface_dead", ms.id,
							fmt.Sprintf("iface=%s: %s", slot.name, deadText))
						if live == 0 {
							// Every interface is dead: fail the mission
							// with the dead interfaces in the detail.
							ms.cancel("failed: " + ms.deadSummary())
						}
						return
					}
					if !slot.install(newSrc) {
						// Mission teardown raced the reopen.
						_ = newSrc.Close()
						return
					}
					a.d.Audit.Log("capture_read_recovered", ms.id, "iface="+slot.name)
					cur = newSrc
					continue
				}
				if !ms.filter.Matches(pkt) {
					continue
				}
				if err := ck.WritePacket(ts, pkt); err != nil {
					a.d.Audit.Log("chunker_error", ms.id, err.Error())
					return
				}
				ms.statsAdd(1, int64(len(pkt)), 0, 0)
			}
		}(slot)
	}

	// Deliverer: live chunks and buffered retries; ack-then-delete.
	deliverDone := make(chan struct{})
	go func() {
		defer close(deliverDone)
		a.deliverLoop(ms, out)
	}()

	// Supervisor: hard caps (duration / bytes) and window end.
	supervisorDone := make(chan struct{})
	go func() {
		defer close(supervisorDone)
		ticker := time.NewTicker(time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-ms.ctx.Done():
				return
			case <-ticker.C:
			}
			if !a.d.Now().Before(end) {
				ms.cancel("window_end")
				return
			}
			if ck.TotalBytes() >= maxBytes {
				ms.cancel("size_cap")
				return
			}
		}
	}()

	<-ms.ctx.Done()
	closeSlots()
	readerWG.Wait()
	_ = ck.Close() // flush a partial final chunk
	close(out)
	<-deliverDone
	<-supervisorDone
	<-wdDone // watchdog exits with the mission's terminal state

	reason := ms.cancelReason()
	a.finishMission(ms, finalStateFor(reason), reason)
}

// deliverLoop sends chunks and manages the retry buffer.
func (a *Agent) deliverLoop(ms *Mission, out <-chan chunker.Chunk) {
	// Buffered-chunk flusher: retries pending chunks while connected.
	flushStop := make(chan struct{})
	defer close(flushStop)
	go func() {
		ticker := time.NewTicker(2 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-flushStop:
				return
			case <-ms.ctx.Done():
				return
			case <-ticker.C:
				a.flushBufferOnce(ms)
			}
		}
	}()

	for {
		select {
		case ch, ok := <-out:
			if !ok {
				return
			}
			a.deliverChunk(ms, ch)
		case <-ms.ctx.Done():
			// Deliver what is already in flight in the channel, then stop.
			for {
				select {
				case ch, ok := <-out:
					if !ok {
						return
					}
					a.deliverChunk(ms, ch)
				default:
					return
				}
			}
		}
	}
}

// deliverChunk sends one chunk frame and waits for the ack; on failure the
// chunk goes to the rolling buffer (decision #16). The ack waiter is
// registered BEFORE the frame is sent so an immediate ack cannot be lost.
func (a *Agent) deliverChunk(ms *Mission, ch chunker.Chunk) {
	payload, err := protocol.EncodeChunkPayload(ms.id, ch.Seq, ch.Data)
	if err != nil {
		a.d.Audit.Log("chunk_encode_error", ms.id, err.Error())
		return
	}
	if a.sink.isAlive() {
		wait, done := a.registerAck(ms.id, ch.Seq)
		if err := a.sink.send(protocol.FrameChunk, payload); err == nil {
			ms.statsAdd(0, 0, 1, 0)
			if wait(time.Duration(a.d.Cfg.AckTimeoutMS)*time.Millisecond) == nil {
				ms.statsAdd(0, 0, 0, 1)
				done()
				return
			}
		}
		done()
	}
	// Live delivery failed -> buffer for retries.
	a.d.Audit.Log("chunk_buffered", ms.id, fmt.Sprintf("seq=%d bytes=%d", ch.Seq, len(ch.Data)))
	ms.buf.Add(ch.Seq, ch.Data, a.d.Now())
}

// flushBufferOnce attempts pending buffered chunks (oldest first) until
// one fails; parked chunks are skipped by buffer.Next. Ack waiter is
// registered before the send (see deliverChunk).
func (a *Agent) flushBufferOnce(ms *Mission) {
	for {
		ch, ok := ms.buf.Next()
		if !ok || !a.sink.isAlive() {
			return
		}
		payload, err := protocol.EncodeChunkPayload(ms.id, ch.Seq, ch.Data)
		if err != nil {
			_ = ms.buf.Ack(ch.Seq) // unencodable: never retryable
			a.d.Audit.Log("chunk_encode_error", ms.id, err.Error())
			continue
		}
		wait, done := a.registerAck(ms.id, ch.Seq)
		if err := a.sink.send(protocol.FrameChunk, payload); err != nil {
			done()
			return // connection gone; keep buffering
		}
		if wait(time.Duration(a.d.Cfg.AckTimeoutMS)*time.Millisecond) != nil {
			done()
			if ms.buf.MarkFailed(ch.Seq) {
				a.d.Audit.Log("chunk_parked", ms.id,
					fmt.Sprintf("seq=%d after %d attempts (reset on reconnect)", ch.Seq, a.d.Cfg.MaxRetries))
			}
			return
		}
		done()
		_ = ms.buf.Ack(ch.Seq)
		ms.statsAdd(0, 0, 1, 1)
	}
}

// finishMission records the terminal state, audits it and notifies NV
// (mission_status followed by the final mission_complete frame).
func (a *Agent) finishMission(ms *Mission, state MissionState, detail string) {
	// Additive terminal-detail notes (issues #77, #84): a mission that
	// dropped chunks and/or lost capture interfaces but still reached a
	// normal terminal state keeps the base detail token FIRST and appends
	// the notes in a stable order: "; dropped: N chunks" then
	// "; degraded: <iface>: <err>" — e.g.
	// "size_cap; dropped: 34 chunks; degraded: eth0: network is down".
	// Existing base-token parsing stays intact. A failed mission keeps its
	// failure detail (the all-dead path already puts the dead interfaces in
	// the failed:<reason> detail).
	if state != StateFailed {
		detail = appendDetailNote(detail, ms.droppedNote())
		detail = appendDetailNote(detail, ms.degradedNote())
	}
	ms.mu.Lock()
	changed := ms.state == StateRunning || ms.state == StateStarting
	if changed {
		ms.state = state
		ms.endedAt = a.d.Now()
		if ms.endState == "" {
			ms.endState = detail
		}
	}
	ms.mu.Unlock()
	if !changed && state != StateFailed {
		return // already terminal
	}
	a.d.Audit.Log("mission_"+string(state), ms.id, detail)
	a.sendStatus(ms, detail)
	a.sendCompletion(ms, detail)
}
