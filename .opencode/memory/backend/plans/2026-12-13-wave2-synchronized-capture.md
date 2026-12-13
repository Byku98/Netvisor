# Wave 2 — synchronized capture start, streaming finalize, self-traffic exclusion

Date: 2026-12-13. Status: FROZEN (user approved the orchestrator's recommendations
in the grilling round of 2026-12-13; implementation must not re-litigate).
Parent: GitHub #8 (multi-host reliability campaign). Children: #16 (+ #28 UI,
#29 caps), #17, #18. Research base: the 2026-12-13 design-groundwork report
(window mechanics, finalize memory path, filter build — facts verified against
main @ 0a92247).

## Settled decisions

1. **Arm/release mechanism = NEW PROTOCOL FRAME `mission_release`** (not a
   shared `window_start`). Flow: NV offers to all selected hosts (unchanged
   flow) → each agent, on accept, PREPARES but does NOT open packet sources
   (new agent behavior) → NV collects accepts; when every task has accepted
   (or the arm timeout fires, decision 2), NV sends `mission_release` →
   agents open capture. The release frame is mTLS-authenticated but NOT
   ed25519-signed: the signed offer already authorized the mission's
   window/limits; the release only chooses the start moment, and the
   connection's peer-CN check (`netvisor-mission-service`) authenticates the
   sender. Document in PROTOCOL.md.
2. **Task states unchanged.** `starting` = accepted, awaiting release (as
   today: accepted, not yet streaming). Release → agent opens sources →
   first status frame → `running`. No new task state; sweep/UI/state-machine
   surfaces stay as-is.
3. **Arm timeout = `capture_arm_timeout_sec`, default 60** (config, env
   `NETVISOR_CAPTURE_ARM_TIMEOUT_SEC`). Timer starts at mission creation.
4. **Partial-arm policy = RELEASE THE ARMED ONES.** At timeout: NV sends
   `mission_release` to every armed host and marks never-accepted tasks
   `failed` with detail `"did not arm within {N}s"` (a DISTINCT detail —
   supersedes the misleading agent-side "mission unknown to this agent" for
   the never-offered case; keep that agent string untouched). If NO host
   armed by timeout: fail the whole mission (all tasks `failed`, same
   detail) — nothing to release.
5. **Arm-phase bookkeeping**: release candidates are tracked in-memory on
   the dialer (per mission: accepted CN set + created-at); no DB schema
   change. The orphan sweep ignores the arm phase (60 s < 300 s orphan
   threshold; pending tasks are non-orphanable by design). A mission in the
   arm phase whose user stops it: stop flow proceeds as today (flip
   pending/starting → stopping; release frame NOT sent to hosts that never
   accepted).
6. **Pre-flight = HARD BLOCK.** Mission create validates, per task, in
   addition to today's checks: agent `status == "online"`, and the mission
   fits the caps (decision 7). 400 with a per-host reason list
   (`{agent_cn, reason}`) so the UI can show exactly which host is not
   ready and why. The FE already filters to online agents; the API-level
   check closes the bypass (issue #15's noted residual: an API mission to
   an offline/unknown agent).
7. **Caps (#29)**: new config `capture_max_hosts_per_mission` (default 10,
   env `NETVISOR_CAPTURE_MAX_HOSTS_PER_MISSION`) enforced at create (422/400
   per schema conventions). Per-mission byte budget surfaced in the offer:
   each task's `max_bytes` becomes `min(capture_max_mission_bytes,
   floor(capture_max_mission_bytes_total / host_count))` with NEW config
   `capture_max_mission_bytes_total` (default 300 MiB) — the per-agent cap
   remains the hard ceiling. FE: duration dropdown + caps read from
   `/api/config` (add `maxMissionDurationSec`, `maxHostsPerMission`,
   `maxMissionBytes` to the config endpoint) instead of hardcoded 900.
8. **Execution order: #17 → #18 → #16 (+ #28, #29 ride #16's branch or
   immediate follow-ups).** #17 removes the OOM root cause first so #16's
   arm-phase testing is safe; #18 is agent-only and small; #16 is the big
   one.
9. **Release gate**: v1.16.0 after all of Wave 2; same pipeline.

## #17 — streaming finalize (closes the OOM root cause)

Current path (validated): load all chunk rows → per-chunk decompress to
temp files → mergecap subprocess → `merged_bytes = out.read_bytes()` (full
merged pcapng in RAM) → `parse_pcap_bytes` builds a full `list[RawPacket]`
(each entry keeps full frame bytes) → `build_topology(packets)`. Peak RAM ≈
merged bytes + packet list (several×). Boot retry-finalize re-runs this at
boot+15 s for crash-leftover missions.

Required design:
- Stream: merge to a temp file (mergecap, as today), do NOT read it fully
  into RAM. Parse with a streaming reader (scapy `PcapReader`) accumulating
  directly into the topology/classifier aggregation — reuse the incremental
  primitives that already exist and are parity-guarded (`MissionGraphState`
  + `apply_packets` in mission_live.py; classifier `accumulate_packet` +
  `classify_behaviors`). The finalized session's packet table is served from
  the stored blob per query and does NOT need an in-memory packet list.
- Blob storage: hash and store the merged FILE by streaming (chunked sha256
  + chunked write) — no full read.
- Scapy fallback merge (no mergecap, shared hosting): also streamed —
  `PcapReader` per input in chronological merge order into the output
  writer; drop the sort-all-packets fallback (order by file sequence is the
  same guarantee the mergecap path gives; document the change).
- Zero-chunk and single-chunk paths keep their semantics.
- Tests: a large synthetic mission (hundreds of MB of chunks in CI-safe
  scaled-down terms) with memory assertion (e.g. tracemalloc peak < N×
  largest chunk, or RSS-based where available); parity tests
  (`test_matches_session_topology_engine`) must stay green; boot
  retry-finalize test.

## #18 — self-traffic exclusion (agent-side, Go)

- The NV↔agent mTLS connection (incl. the gzip chunk bulk, agent→NV) runs
  over the agent's `listen_port`; NV's source IP is NOT stable from the
  agent's perspective (k8s pod restarts), so exclude by PORT, not IP:
  both directions on the agent's `listen_port` are excluded from capture.
- Touch BOTH layers: `Filter.Matches` (authoritative userspace matcher —
  the exclusion must be evaluated BEFORE the `CaptureAll` short-circuit)
  and the BPF compiler output (append the exclusion term to the generated
  filter string; for `capture_all` the BPF becomes `not (src port X or dst
  port X)` instead of empty/accept-all).
- Agent-local behavior; no protocol/signature interaction (the signed
  payload is unchanged). Document in PROTOCOL.md §capture: the agent never
  captures its own transport.
- Tests (Go): filter unit tests for the exclusion with capture_all +
  explicit filters; BPF-compile output assertion where testable without
  root (compile-to-string path).
- Ship: agent version bump; agent binaries rebuilt for the pack (amd64).

## #16 — two-phase start (+ #28 UI, #29 caps backend)

- Backend: arm-phase tracking on the dialer (in-memory per mission:
  accepted CN set, created-at); release scheduling at all-armed or timeout
  (decision 2/3); pre-flight hard-block (decision 6); caps (decision 7).
  New frame type byte for `mission_release` (next free value per
  PROTOCOL.md framing table) + agent-side handling: on accept, prepare
  (open nothing), acknowledge; on `mission_release`, open sources and begin
  streaming. Agent must handle release-never-arrives (its own timeout:
  if no release within `arm_timeout + grace`, refuse-abort the prepared
  mission with audit `mission_release_timeout` and clean up — the buffer
  stays empty so nothing is lost).
- Stop during arm phase: no release to never-accepted hosts (decision 5).
- FE (#28): composer shows per-host armed state during start (poll the
  existing mission live view / tasks endpoint — no new endpoint unless
  free); pre-flight failure renders the per-host reason list from the 400
  body; caps from /api/config (decision 7).
- Tests: backend — all-armed release (deterministic ordering), partial-arm
  timeout releases armed + fails stragglers with the new detail, zero-armed
  timeout fails the mission, stop-during-arm, pre-flight 400 reasons,
  per-mission byte/host caps. Agent (Go) — prepare-without-open, release
  opens, release-timeout aborts, offer-refusal matrix unchanged. Update the
  pinned tests the research listed (canonical payload `window_start == ""`
  stays — window_start remains empty; tests pinning `window_end − issued_at
  == duration` stay).

## Out of scope for Wave 2 (explicitly)

- True sub-second simultaneity guarantees (clock sync/NTP assumptions) —
  release-frame ordering gives same-second starts; document as best-effort.
- Mission-wide live byte throttling during capture (accounting exists
  post-hoc; the cap is enforced at create).
- Manifest approval UI affordance (API-only; tracked separately).
