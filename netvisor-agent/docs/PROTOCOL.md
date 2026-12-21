# NetVisor Agent Wire Protocol v1

**Status:** authoritative for protocol v1. Branch 2 (`feat/capture-mission-service`) implements
the NV side against this document. The executable reference is
`internal/protocol/` in this module — keep both in lockstep.

Design spec: `.opencode/memory/backend/plans/2026-12-02-live-capture-design.md`
(decisions #5, #9–#13, #15, #16, #20, #22 apply).

---

## 1. Transport and framing

- Transport: **TLS 1.3 only**, mTLS in both directions. The agent is the
  TLS **server**; NetVisor (NV) always dials the agent (decision #11).
  - Agent presents its host certificate (CN = host identity).
  - NV presents a client certificate issued by the same platform CA;
    the agent requires **and verifies** it (`RequireAndVerifyClientCert`)
    and additionally checks the peer CN equals its configured
    `nv_client_cn` (default `netvisor-mission-service`) before accepting
    missions.
- One TCP connection carries all missions and control traffic.
- Exactly **one active NV connection per agent**. A second concurrent
  connection receives an `error` frame (`code=busy`) and is closed.
- Framing (both directions):

```
+----------------+--------+----------------------+
| len: uint32 BE | type:1 | payload (len-1 bytes)|
+----------------+--------+----------------------+
```

  `len` counts the type byte plus the payload but NOT the 4 length bytes:
  `len = 1 + len(payload)`. The total bytes on the wire for one frame are
  `4 + len`. Maximum frame size: **8 MiB** (`8 << 20`). A frame that
  violates the length bounds is a protocol violation: the receiver sends
  `error` (when possible) and closes the connection.
- `chunk_max_bytes` sets the target size limit for a completed compressed
  chunk. A chunk containing one packet can exceed that target because
  the agent does not split a packet between chunks.
  The 8 MiB framing limit also counts the type byte and the chunk's
  metadata. Keep the chunk cap below the framing limit with room
  for that overhead. The default is 5 MiB. The sender rejects encoded
  frames above the framing limit before writing them. The rolling buffer
  checks compressed chunk size against `buffer_bytes` separately (see §4).

- `type` is one byte; JSON control messages and one binary frame type:

| Type  | Name               | Direction    | Payload   |
|-------|--------------------|--------------|-----------|
| 0x01  | `hello`            | agent → NV   | JSON      |
| 0x02  | `ping`             | NV → agent   | JSON      |
| 0x03  | `pong`             | agent → NV   | JSON      |
| 0x10  | `mission`          | NV → agent   | JSON (signed) |
| 0x11  | `mission_accept`   | agent → NV   | JSON      |
| 0x12  | `mission_refuse`   | agent → NV   | JSON      |
| 0x13  | `mission_stop`     | NV → agent   | JSON      |
| 0x14  | `mission_status`   | agent → NV   | JSON      |
| 0x15  | `mission_complete` | agent → NV   | JSON      |
| 0x16  | `mission_release`  | NV → agent   | JSON      |
| 0x20  | `chunk`            | agent → NV   | **binary**|
| 0x21  | `chunk_ack`        | NV → agent   | JSON      |
| 0x30  | `error`            | both         | JSON      |

Unknown frame types are fatal (`error` frame, close).

## 2. Connection lifecycle

1. TLS handshake (see above).
2. Agent → NV: `hello` (first frame, always).
3. NV MUST `ping` at least every `heartbeat_interval_seconds` (default 5 s).
   The agent answers each `ping` with a `pong` (same `seq`).
4. Mission traffic interleaves freely with ping/pong on the same connection.
5. Either side closes on protocol error after sending `error` when possible.

### Hello

```json
{
  "type": "hello",
  "protocol": 1,
  "agent_id": "worker-01",              // agent cert CN = host identity
  "version": "1.0.0",                    // agent software version
  "hostname": "worker-01.lab",           // optional: OS hostname for display (issue #39)
  "capabilities": {
    "protocol": 1,
    "agent_id": "worker-01",
    "generated_at": "2026-12-02T10:00:00Z",
    "interfaces": [
      {"name": "eth0", "ifindex": 2, "mtu": 1500, "oper_state": "up",
       "ips": ["10.0.0.5", "fd00::5"]}
    ],
    "listeners": [
      {"proto": "tcp", "port": 443},
      {"proto": "udp", "port": 53}
    ]
  }
}
```

If `protocol != 1`, NV sends `error` (`code=protocol_version`) and closes.

`hostname` is an ADDITIVE v1 field (`omitempty`, issue #39): the agent's
`os.Hostname()` for display only (NV stores it in `display_hostname`; the
cert CN stays the identity). It is omitted when unavailable, and an old
NV without the field simply ignores it. A missing/empty value never
clears a hostname NV already stored; a non-empty value on a later hello
updates it.

Capability collection is **passive**: interfaces from `/sys/class/net` +
`getifaddrs`, listening ports from `/proc/net/{tcp,tcp6,udp,udp6}`. The
agent sends no packets for any of this (design invariant).

### Ping / Pong

```json
{"type": "ping", "seq": 12, "ts": "2026-12-02T10:00:05Z"}
{"type": "pong", "seq": 12, "ts": "2026-12-02T10:00:05Z"}
```

`ts` is informational (sender's clock, RFC3339 UTC). Any received frame
refreshes the agent's keepalive timestamp; `ping` is the intended carrier.

## 3. Missions

### Mission offer (signed)

```json
{
  "type": "mission",
  "key_id": "nv-mission-2026-12",       // informational; agent pins the key
  "sig": "<base64 ed25519 signature>",
  "payload": { ... MissionPayload ... }
}
```

`MissionPayload`:

```json
{
  "mission_id": "11111111-2222-3333-4444-555555555555",
  "host": "worker-01",                   // must equal the agent's identity
  "owner": "alice",                      // NV user from JWT
  "reason": "investigate prometheus scrape path",
  "interfaces": ["eth0", "ens3"],        // capture targets on THIS host
  "filter": {
    "proto": "tcp",                      // "tcp" | "udp" | "any"
    "ports": [443, 9090],                // required unless capture_all
    "hosts": ["10.0.0.5"],               // optional, single address family
    "capture_all": false
  },
  "window_start": "2026-12-02T10:00:00Z",// "" or RFC3339 UTC
  "window_end": "2026-12-02T10:05:00Z",  // RFC3339 UTC, hard end
  "max_bytes": 104857600,
  "chunk_seconds": 5,                    // 0 = agent default
  "issued_at": "2026-12-02T09:59:00Z"
}
```

#### Signature coverage (§ canonical form — IMPLEMENT EXACTLY)

The signature is `ed25519.Sign(nv_priv, canonical_bytes)` where
`canonical_bytes` is the **deterministic JSON encoding of `MissionPayload`
only** (not the envelope, not `sig`/`key_id`):

1. Serialize with Go `encoding/json` semantics over the **fixed struct
   field order** above: `mission_id, host, owner, reason, interfaces,
   filter, window_start, window_end, max_bytes, chunk_seconds, issued_at`.
   Inside `filter`: `proto, ports, hosts, capture_all` (with `omitempty`
   on `ports`, `hosts`, `capture_all`).
2. HTML escaping **disabled** (`json.Encoder.SetEscapeHTML(false)`).
3. Compact (no whitespace), UTF-8, no trailing newline.
4. `ports` and `hosts` are JSON arrays of numbers/strings in the order NV
   specifies; NV SHOULD sort them ascending before signing for
   reproducibility, but the agent verifies whatever byte-for-byte
   canonical form results from the received values.
5. The verifier **re-serializes the decoded payload** (never trusts the
   offer's raw bytes) and verifies against its **pinned** NV public key
   (file `nv_signing_pubkey`, raw 32 bytes, base64 or hex).

Reference vectors: `internal/signature/signature_test.go` pins the exact
canonical string for a sample payload; Branch 2 must produce byte-identical
canonicalization.

### Accept / refuse

```json
{"type": "mission_accept", "mission_id": "..."}
```

```json
{"type": "mission_refuse", "mission_id": "...",
 "code": "filter_not_allowed", "detail": "ports [22] not in approved list"}
```

An accept is a PREPARATION, not a capture start (two-phase synchronized
start, issue #16): the agent validates the mission, builds its filter and
chunk buffer, and holds its concurrency slot — but opens NO packet source
until the `mission_release` frame arrives (§3b). The mission state
reported to NV is `starting` from the accept until the release opens the
capture (`running` on the first status frame afterwards).

Refusal codes (stable, exhaustive):

| Code                | Meaning |
|---------------------|---------|
| `bad_signature`     | ed25519 verification failed |
| `bad_host`          | `payload.host` != agent identity |
| `panic_file`        | local operator killswitch file exists |
| `window`            | window already ended / starts too far ahead / unparseable |
| `limits`            | duration or max_bytes exceed agent caps; bad chunk_seconds |
| `busy`              | concurrency cap reached |
| `unknown_interface` | interface missing on host or not allowlisted |
| `filter_not_allowed`| filter violates the allowlist (incl. any-port, capture_all) |
| `bad_request`       | malformed frame / wrong NV cert CN |
| `internal`          | unexpected agent-side failure |

Every accept AND refuse is written to the agent's audit log and host
syslog (decision #13.7).

### Mission release (two-phase synchronized start, issue #16)

```json
{"type": "mission_release", "mission_id": "..."}
```

NV sends `mission_release` (type `0x16`) to a host whose offer was
accepted, telling the agent to OPEN its prepared capture now. The frame
is **mTLS-authenticated but NOT ed25519-signed**: the signed offer
already authorized the mission's window and limits; the release only
picks the start moment, and the connection's peer-CN check
(`netvisor-mission-service`) authenticates the sender. The agent answers
nothing on the wire — its first `mission_status` frame (`running`) is
the confirmation that the capture opened.

Flow (the synchronized snapshot of a multi-host mission):

1. NV offers to every selected host (§3 mission offer).
2. Each agent accepts and PREPARES (§3 accept) — no packet source is
   opened, nothing is captured.
3. When every task has settled its arm phase — accepted, or refused
   (a refused host can never arm, so it settles the phase negatively
   instead of delaying the healthy hosts until the arm timeout) — NV
   sends `mission_release` to every accepted host's live connection.
4. Agents open their packet sources (in unspecified micro-order; the
   release-frame ordering gives same-second starts — best effort, no
   clock-sync guarantee) and stream as usual. The effective capture
   window starts at RELEASE: `end = min(release + max_mission_seconds,
   window_end)` — the arm delay shortens the capture, it never extends
   it past the signed `window_end`.

Arm phase and its failure modes:

- **Arm timeout** (NV-side, `capture_arm_timeout_sec`, default 60 s,
  timer anchored at mission creation): if not every host settled by
  then, NV releases the hosts that DID arm and marks the never-armed
  tasks `failed` with the task detail `did not arm within {N}s`. A host
  counts as armed only if its accept was processed AND its connection is
  live at the release moment. Zero armed hosts fail the whole mission.
- **Agent release-timeout safety net**: if no release arrives within
  `arm_timeout_seconds + release_grace_seconds` of the accept (agent
  config; defaults 60 s + 30 s — the agent's `arm_timeout_seconds`
  must be >= NV's `capture_arm_timeout_sec`, and operators who override
  NV's timeout must mirror it agent-side), the agent aborts the prepared
  mission itself: audit event `mission_release_timeout`, the buffer is
  still empty so nothing is lost, the concurrency slot is freed, and the
  agent reports the terminal `mission_status(failed)` +
  `mission_complete(failed)` so NV's task slot frees.
- **Release for an unknown mission** (the agent restarted since the
  offer, or the mission already aborted): keeps the audit event
  (`mission_release_unknown`) AND answers with a terminal
  `mission_status` (`state: "failed"`, detail "mission unknown to this
  agent (agent restarted?)") — the same recovery as an unknown
  `mission_stop` (§3). A duplicate release for an already-released or
  terminal mission is an idempotent no-op.
- **Stop while armed**: a `mission_stop` for a prepared (not yet
  released) mission aborts it cleanly and reports `stopped` — the
  capture never opened, the buffer stays empty.
- The keepalive watchdog (§5) does not run during the arm phase (it is
  owned by the capture runner); the release timeout above is the
  arm-phase safety net. A backend restart during the arm phase loses
  NV's in-memory arm bookkeeping — affected missions degrade to the
  orphan sweep plus the agent-side release timeout (both sides end
  cleanly, nothing is captured twice).


### Mission stop

```json
{"type": "mission_stop", "mission_id": "..."}
```

Graceful: the agent stops capturing, flushes the partial chunk, delivers
buffered chunks best-effort, then reports status `stopped`. Stopping an
unknown mission (agent restarted since the offer) keeps the audit event
AND answers with a terminal `mission_status` (`state: "failed"`, detail
"mission unknown to this agent (agent restarted?)") so NV can free the
task's slot.

### Mission status (agent → NV, on every state transition)

```json
{"type": "mission_status", "mission_id": "...", "state": "running",
 "detail": "capture started",
 "packets": 1203, "bytes": 98304,
 "chunks_sent": 3, "chunks_acked": 3,
 "chunks_buffered": 0, "chunks_dropped": 0}
```

States: `starting` → `running` → `completed` | `stopped` | `orphaned` | `failed`.
`starting` means accepted-and-prepared (two-phase start §3b: awaiting the
`mission_release`); `running` means the capture is open (the first status
frame after the release). `bytes` counts uncompressed pcap bytes captured
by the agent, INCLUDING bytes in chunks later dropped (`chunks_dropped` > 0
— see the capture byte-counter definitions in
`.opencode/knowledge/contract/api-contract.md`); it is the size-cap metric.

`mission_complete` is the FINAL message of a finished mission — Branch 2's
finalization signal. It is sent AFTER the terminal `mission_status` and
carries the closing stats:

```json
{"type": "mission_complete", "mission_id": "...", "state": "completed",
 "detail": "window_end",
 "packets": 1203, "bytes": 98304,
 "chunks_sent": 3, "chunks_dropped": 0}
```

Terminal states: `completed` | `stopped` | `orphaned` | `failed`.
Terminal details: `window_end`, `size_cap`, `stopped`, `orphaned`,
`failed:<reason>`, `agent_shutdown`.

**Interface degradation note (additive, protocol 1, issue #84):** a capture
interface that cannot be opened (while at least one other interface of the
mission opened) or that dies on a read error (after bounded reopen attempts)
is marked dead while the mission keeps capturing on the healthy interfaces.
When such a mission still ends in a normal terminal state (`completed`,
`stopped`, `orphaned`), the terminal `detail` keeps the base token FIRST and
appends `; degraded: <iface>: <err>` — multiple dead interfaces are separated
by `, ` — for example `window_end; degraded: wlp1s0: network is down`. When
EVERY interface of the mission is dead the mission still ends `failed` with
`failed:<dead interfaces>` (e.g. `failed: wlp1s0: network is down`) and no
extra state. This is an additive protocol 1 change: the base detail token
remains the first token and NV persists/serves `detail` as free text.

**Dropped-chunk note (additive, protocol 1, issue #77):** when the agent
dropped at least one chunk (`chunks_dropped` > 0 — buffer overflow or
oversize, §4) and the mission ends in a normal terminal state
(`completed`, `stopped`, `orphaned`), the terminal `detail` keeps the base
token FIRST and appends `; dropped: <N> chunks` (singular `1 chunk`) — for
example `size_cap; dropped: 34 chunks` — so a `completed` state never
silently hides data loss. When both notes apply the stable order is
`<base>; dropped: <N> chunks; degraded: <iface>: <err>`; a failed mission
keeps its failure detail. NV persists/serves `detail` as free text.

## 4. Chunks and acks

Chunk frame (type 0x20), binary payload:

```
+------------------+-------------------+-----------------+------------------+
| id_len: u8       | mission_id bytes  | seq: uint32 BE  | gzipped pcap     |
+------------------+-------------------+-----------------+------------------+
```

`seq` starts at 0 and increments per chunk **per mission**. The payload is
a complete, self-describing **classic pcap file, gzipped** (see §7).

Ack (type 0x21):

```json
{"type": "chunk_ack", "mission_id": "...", "seq": 3}
```

Delivery semantics (decision #16, **ack-then-delete**):

- The agent sends a chunk and waits up to `ack_timeout_ms` (default 3000)
  for the ack. On success the chunk is freed immediately.
- On failure (send error or ack timeout) the chunk enters the per-mission
  rolling buffer (default 5 MiB) and is retried every ~2 s while a
  connection is alive.
- **4 retries** (`max_retries`) per chunk: after the 4th failed attempt the
  chunk is *parked* — retained in the buffer but not actively retried.
  When a NEW NV connection attaches, the agent unparks everything with a
  fresh attempt window (`ResetAttempts`) — a reconnect always happens
  before a re-offer, and NV therefore MUST re-ack by `seq` after any
  reconnect; chunk payloads are identical bytes for a given
  `(mission_id, seq)`.
- Overflow: when the buffer limit would be exceeded, the agent drops the
  **oldest** buffered chunk and writes an audit event (`chunk_drop`,
  reason `overflow`); NV learns of it via the `chunks_dropped` counter.
- A single chunk larger than the whole buffer cannot be retained: it is
  dropped immediately (audit reason `oversize`). Agent startup validates
  `buffer_bytes >= chunk_max_bytes`.
- Ordering: buffered retries may deliver out of order; NV MUST order by
  `seq` per mission. Duplicate chunks are possible (ack lost after NV
  processed it); NV MUST treat re-acking as a no-op (idempotent).
- Chunk payloads of one mission are contiguous capture, but missions are
  independent streams; NV merges per mission.

## 5. Keepalive watchdog (decision #12)

- The watchdog is **mission-scoped**, owned by the mission runner — NOT by
  the connection. It runs for the whole mission lifetime, across NV
  reconnects, and stops when the mission reaches a terminal state.
- Every frame received from NV (any connection) refreshes the agent's
  last-seen timestamp; NV MUST send `ping` at least every
  `heartbeat_interval_seconds` (default 5 s) while missions are running.
- NetVisor keeps a frame read in progress across heartbeat ticks. A
  missed pong deadline can end the connection and discard that read.
- If `missed_pings` (default 3) consecutive intervals pass with no frames
  (~15 s) — including while the TCP connection is silently dead — the
  agent, PER MISSION:
  1. STOPS the capture itself,
  2. retains buffered chunks for `orphan_buffer_seconds` (default 300 s),
  3. marks the mission `orphaned` (status/complete frames fail silently if
     the connection is dead; the audit log records the trip),
  4. frees the buffer after the retention window (`buffer_expired`
     audit event per chunk).
- A reconnect that delivers frames (pings) KEEPS running missions alive —
  it also unparks their buffered chunks. A reconnecting NV that wants a
  mission to stop sends `mission_stop` or starts a NEW mission (new
  `mission_id`); orphaned missions are not resumable in v1.

## 6. Agent-side hard caps (decisions #13.4, #20, #22)

Enforced at offer time and during the run:

- duration: min(`window_end`, start + `max_mission_seconds` (default 900 s));
- size: `min(payload.max_bytes, agent max_mission_bytes)` uncompressed
  pcap bytes (default 100 MiB); on hit the mission completes (`size_cap`);
- concurrency: `max_concurrent_missions` per agent (default 2); offers
  beyond the cap are refused with `busy`;
- chunk cadence: `payload.chunk_seconds` overrides the agent default but
  is clamped to [1, 300] s.

## 7. Chunk format — classic pcap, gzipped (APPROVED DEVIATION)

The design spec says "pcapng.gz". This agent emits **classic pcap (.pcap.gz)**
instead, per the approved-deviation clause:

- The NV ingest engine (tshark/scapy) reads both formats natively, so the
  downstream pipeline is unaffected.
- A minimal pcapng writer (SHB + IDB + EPB + option records) is ~3x the
  code for zero consumer benefit in v1: all interfaces of a mission are
  merged into ONE capture stream, so pcapng's per-interface records (the
  main feature over classic pcap) would be unused.
- Classic pcap is universally readable by every operator tool, which fits
  the "auditable by conservative admins" posture.
- If per-interface attribution inside one chunk becomes a requirement,
  switch to pcapng in a later protocol version (hello `protocol: 2`).

Chunk file layout: standard little-endian pcap (`magic d4 c3 b2 a1`,
version 2.4, snaplen from config, LINKTYPE_ETHERNET=1), packets with
microsecond timestamps (software timestamps at reception).

## 8. Structured filter (APPROVED DEVIATION from "per-host BPF text")

The design spec composes per-host **BPF text**. v1 instead defines the
filter as the structured object in the mission payload. Rationale:

- **Sound allowlist enforcement**: parsing arbitrary BPF text to decide
  which ports it touches is error-prone (negations, `or` trees, vlans,
  primitives like `less`/`greater`). The allowlist must be SOUND — a
  structured object makes "which ports/interfaces does this touch"
  decidable by construction. (The original allowlist tests — "refuse
  any-port filters, refuse negations" — become vacuous-by-construction:
  negations cannot be expressed at all.)
- The agent compiles the structured filter to classic BPF itself (stdlib
  only, no libpcap) for socket-level pre-filtering, and ALWAYS runs a
  userspace matcher as the second layer. The attached program is a
  conservative over-approximation of the userspace matcher, so a failed
  `SO_ATTACH_FILTER` attach (rare; falls back to userspace-only) or the
  approximation costs performance, never correctness.

Filter semantics (exact):

```
match(packet) =
  (proto == "any" || packet.l4proto == proto)
  && (ports empty || sport in ports || dport in ports)
  && (hosts empty || src_ip in hosts || dst_ip in hosts)
```

- Empty filter (no ports, no hosts, no capture_all) matches NOTHING.
- `hosts` must be a single address family (all-IPv4 or all-IPv6); bare IPs
  only, no CIDR in v1.
- IPv6: only packets without extension headers are matched (best effort,
  documented).
- Non-first IPv4 fragments never match a port-constrained filter.
- `capture_all=true` matches everything and is gated by the allowlist
  manifest (`allow_unfiltered_capture`, default false).

**Self-traffic exclusion (agent-local, issue #18, issue #78):** the agent
NEVER captures its own transport. The NV↔agent mTLS connection — including
the gzip chunk bulk flowing agent→NV — runs over the agent's `listen_addr`
port (default `:7600`), so traffic in BOTH directions on that port is
excluded from every capture: under explicit filters and under `capture_all`
alike (the exclusion is evaluated before the capture-all short-circuit in
the userspace matcher and is part of the attached BPF program — for
`capture_all` the kernel program is exactly
`not (src port <listen_port> or dst port <listen_port>)`). In other words,
the EFFECTIVE capture predicate is always the mission's structured filter
AND the self-traffic exclusion above — the filter actually applied on the
packet socket is never textually identical to the filter the operator
typed, even though the mission payload is. The exclusion keys on the PORT,
not on NetVisor's IP: the agent's side of the connection is the stable
endpoint (NV's source address renumbers on k8s pod restarts). The listen
port comes from the agent's own config, never from the mission — the
signed payload (`Filter` in the offer) is unchanged, and the allowlist's
approved-port list does not need to contain the listen port for the
exclusion to apply. When the listen port cannot be derived from
`listen_addr`, the exclusion is disabled rather than guessed (such
addresses either fail config validation for port 0/empty/named ports or
fail at listener startup). Matching libpcap `port` semantics, non-first
IPv4 fragments (no port fields) and IPv6 packets with extension headers
cannot be port-matched and are therefore NOT excluded; the userspace
matcher applies the same rule, so both layers stay in agreement. Because the
exclusion always wins over the mission filter, an explicit mission that
selects the listen port itself (e.g. `ports: [7600]`) captures nothing from
that port — the offer is not refused and no audit warning is emitted.

NV composes filters from clicked interfaces + approved ports (+ optional
src/dst IP). Multiple approved ports can be expressed as `ports: [a, b]`
(the ports list is an OR across ports, ANDed with everything else); the
`ports`-list form replaces BPF `or`-disjunctions.

**APPROVED DEVIATION v1.14.3 (user decision 2026-12-07):** the
"capture everything" checkbox is removed from the UI — NV derives
`capture_all` from an EMPTY ports list. `ports: null` (or empty) = NO
port filter = all traffic, so NV always sends `capture_all: true` when
ports are empty and the manifest's `allow_unfiltered_capture` gates it
exactly like an explicit `capture_all=true` (refusal unchanged:
`filter_not_allowed`). Explicit selections still filter: ports set = port
constraint as before; ports empty (with or without hosts) = all traffic.

## 9. Allowlist manifest (agent-local, decision #13.5)

```json
{
  "approved_ports": [443, 9090],
  "approved_interfaces": ["eth0", "ens3"],
  "allow_unfiltered_capture": false
}
```

The agent refuses (explicit `mission_refuse` + audit) any mission whose
filter references non-approved ports, requests non-approved or
non-existent interfaces, contains no port constraint ("any-port"), or sets
`capture_all` while `allow_unfiltered_capture` is false.

**APPROVED DEVIATION v1.14.3 (user decision 2026-12-07):** `interfaces:
null` (empty selection — the key is always present, the Go struct has no
`omitempty`) is NOT a refusal: it means capture on ALL
`approved_interfaces`, which the agent resolves from its own manifest
(they are pre-approved by definition) and captures on each. The resolved
list becomes the mission's capture set. A manifest with NO approved
interfaces is still refused (`unknown_interface`) — there is nothing to
capture. Explicitly listed interfaces must each be approved and exist, as
before.

## 10. Versioning

- `protocol: 1` in `hello`. Minor additive changes (new refusal codes,
  new fields with `omitempty`) keep v1. Any breaking change bumps the
  protocol number; mismatched versions refuse with `error`
  (`code=protocol_version`) and close. Example: the optional
  `hello.hostname` field (issue #39) is additive — it stays v1.
- **The mission offer/release flow is version-coupled (issue #16):** NV
  and the agents ship TOGETHER. Since the two-phase start, an accepted
  mission captures only after `mission_release` (§3b) — an old agent
  that opens its capture directly on accept would start immediately and
  then treat the release frame as an unknown frame type (fatal per §1),
  and an old NV would never send a release a new agent is waiting for.
  There is no mixed-version fallback (the single-phase flow is retired):
  upgrade NV and the agents in the same maintenance window.

## 11. Timing constants (defaults, all config-overridable agent-side)

| Constant | Default | Meaning |
|----------|---------|---------|
| heartbeat_interval_seconds | 5 | NV ping cadence |
| missed_pings | 3 | watchdog trip threshold (~15 s) |
| chunk_seconds | 5 | chunk rotation (time) |
| chunk_max_bytes | 5 MiB | chunk rotation (compressed size) |
| buffer_bytes | 5 MiB | per-mission rolling buffer |
| max_retries | 4 | per-chunk delivery attempts |
| ack_timeout_ms | 3000 | chunk ack wait |
| orphan_buffer_seconds | 300 | retention of orphaned buffers |
| max_mission_seconds | 900 | duration cap |
| max_mission_bytes | 100 MiB | size cap |
| max_concurrent_missions | 2 | parallel missions |
| arm_timeout_seconds | 60 | release-timeout base (§3b; mirror NV's capture_arm_timeout_sec) |
| release_grace_seconds | 30 | added to the base: abort deadline after the accept (§3b) |
