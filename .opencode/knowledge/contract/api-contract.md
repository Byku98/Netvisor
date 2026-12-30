# NetVisor — API Contract + Filter Semantics (ground truth)

REST API (all under the API base: `/api` local, `/backend/api` prod):

- `GET  /api/config` — public runtime config: googleClientId, maxUploadBytes,
  maxBundleBytes (multi-file upload bundle cap, NETVISOR_MAX_BUNDLE_BYTES,
  default 15 MB), searchFields (fields the free-text packet search matches:
  info, srcIp, dstIp, srcPort, dstPort, protocol, payloadText, hexBytes —
  FE renders the searchbar hint from it), ga4MeasurementId
  (NETVISOR_GA4_MEASUREMENT_ID; empty string when unset), and the
  live-capture mission caps maxMissionDurationSec
  (NETVISOR_CAPTURE_MAX_MISSION_DURATION_SEC, default 900),
  maxHostsPerMission (NETVISOR_CAPTURE_MAX_HOSTS_PER_MISSION, default 10)
  and maxMissionBytes — the PER-MISSION byte budget
  (NETVISOR_CAPTURE_MAX_MISSION_BYTES_TOTAL, default 300 MiB) that splits
  evenly across the mission's hosts (issue #16/#29). GA4 analytics is
  env-gated and DEMO-ONLY by policy — the Measurement ID is set only on the
  operator's public demo deployment; the repo contains no ID and
  compose/.env.example/README deliberately do not mention the variable
  (user decision 2026-11-27: self-hosted deployments must never track).
  FE loads gtag.js only when the value is non-empty. The demo deployment
  additionally serves a static `/ga4.json` (`{"ga4MeasurementId":"..."}`) at
  the web root — written by the FTP deploy job from the same CI secret — and
  the FE fetches it at boot independently of /config (in parallel; the first
  valid ID initializes gtag.js once), so analytics keeps reporting even while
  the shared-host backend rate-limits/hangs `/backend`. Self-hosted/Docker
  deployments never have that file; /config remains the fallback source.
- Startup config: the app auto-migrates its own DB at startup ('alembic
  upgrade head' via the Python API, both uvicorn and Passenger paths) —
  NETVISOR_AUTO_MIGRATE (default true) disables it; failure = loud log with
  the manual remediation, startup continues (never raises)
- `POST /api/pcap/upload` — multipart, 1..N files as repeated `files` parts
  (field name exactly `files`; FE sends one part per file) + optional
  `label` form field (logged-in users' session name; anonymous omit it —
  server auto-labels). Validation order: extensions (400 naming file) →
  per-file size vs maxUploadBytes (413 naming file) → bundle total vs
  maxBundleBytes (413) → batch-internal SHA256 duplicates (400 naming the
  duplicate) → deep parse per file, all-or-nothing (400 naming the failing
  file; nothing left on disk). N>=2 files are merged chronologically into
  ONE pcapng (mergecap, scapy PcapNgWriter fallback). Dedup by checksum:
  single file = plain SHA256 of the file; N files = ","-joined SORTED
  individual SHA256s (order-insensitive: A+B and B+A dedup to the same
  session; same checksum+owner returns the EXISTING session — cached
  topology JSON!). Session filename = `label` if provided, else auto-label
  (1 file: its own name; 2: "A + B"; >2: "A + B (+N more)" — basenames
  without extension). Anonymous retention 24h
  (NETVISOR_ANON_RETENTION_HOURS, default 24; the anonymous cookie's
  max-age is derived from the same value — no drift); logged-in sessions
  never expire.
- `POST /api/pcap/checksums` — JSON body `{checksums: ["<64 hex>", ...]}`
  (max 20 → 400 over; invalid format → 400). Owner-scoped (access_token
  user or netvisor_session cookie — same resolution as upload dedup).
  Response: array aligned with input order: `{owned: true, sessionId,
  filename}` or `{owned: false}`. NEVER reports other users' sessions —
  a checksum existing under another user is owned:false (transparency).
- `GET  /api/sessions` — owner-scoped (cookie_id or user_id)
- `GET  /api/sessions/{id}` — topology JSON (self-edges stripped at load)
- `PATCH /api/sessions/{id}` — rename the session's display filename; body
  `{"filename": "..."}`; owner-only (user_id match). Response 200 = updated
  SessionListItem ({id, filename, totalPackets, totalBytes, uniqueHosts,
  durationSec, createdAt}). Errors: 400 empty after strip / over 200 chars
  (limit named in the message); 401 not logged in; 403 the caller owns the
  session only via the anonymous netvisor_session cookie ("renaming requires
  a logged-in account"); 404 missing or another user's session (no existence
  leak); 422 invalid body shape (missing/non-string "filename" key — FastAPI
  request validation, before the handler; auth checks run first for valid
  bodies). Only the DB row's filename changes (file_checksum, source_files,
  paths, topology payload untouched); the cached topology JSON's filename
  field is patched too (best effort) and GET /sessions/{id} always overrides
  it from the DB row.
- `DELETE /api/sessions/{id}` — delete the session, its chats/messages,
  its PCAP file (blob GC: shared blob unlinked only on last reference;
  legacy per-session file always unlinked) and the topology JSON.
  Owner-scoped like GET /sessions: a logged-in user (user_id match) or
  the anonymous netvisor_session cookie holder of a cookie-owned
  session. Response 200 = `{detail: "Session deleted", sessionId}`.
  Errors: 401 unauthenticated and not the anonymous cookie owner
  (foreign/absent cookie answers 401 even for existing ids — no
  existence leak); 404 missing or another user's session (a logged-in
  caller never sees anonymous cookie-only sessions — owner-only 404,
  no existence leak).

Storage model (since v1.9.0, branch `feat/shared-pcap-store`): uploaded
captures live in a content-addressed blob store `data/pcapstore/{blobkey}{ext}`
where `blobkey = sha256(sessions.file_checksum)` (single file: the plain
SHA256 string; merged: the sorted comma-joined set string — one uniform
rule). Sessions reference the blob via `pcap_path`; two users uploading the
same combination share ONE blob but get independent sessions (own
filename/label/source_files) — sharing is TRANSPARENT, no response ever
reveals another user's file. Single-file blobs keep the ORIGINAL extension
and byte-identical content (never re-encoded); merged blobs are `.pcapng`.
GC is reference-release: session delete / anonymous expiry unlink the blob
only when zero live sessions still reference it. Legacy per-session paths
under `data/pcaps/` (pre-v1.9.0 rows) are never touched by blob GC — they
belong to their session alone. Topology JSON stays per-session
(`data/topology/{id}.json`).
- `GET  /api/sessions/{id}/packets?...` — filtered packets, paginated
- `GET  /api/sessions/{id}/packets/endpoints?...` — endpoint IPs for graph pruning
- `GET  /api/sessions/{id}/packets/{index}/payload` | `/detail`
- `GET  /api/sessions/{id}/tshark-status` — {available, mode: tshark|scapy}
- `GET  /api/sessions/{id}/export` — download the session's PCAP file;
  auth: cookie JWT, logged-in owner only. 404 unknown session, foreign
  session, or anonymous cookie-only session (no existence leak —
  decision #21); 404 PCAP file missing on disk. Response: pcap bytes
  with `Content-Type: application/vnd.tcpdump.pcap` and
  `Content-Disposition: attachment` named after the session filename
  (blob extension appended when the stored filename lacks one).
- `POST /api/auth/register|login|google|logout`, `GET /api/auth/me`
  — bcrypt 72-byte limit (issue #85): `register` passwords over 72 UTF-8
  bytes are rejected with 422 (never 500); an oversize password on `login`
  never authenticates → 401 `Invalid credentials` (no silent truncation).
  — Google login (issue #89): an ID token with no email claim (missing,
  empty, or blank) is rejected with 401 `Google account has no email` before
  any DB access — no email-less Google accounts are created.
- `GET  /api/users/me/sessions` — auth-required session list

## AI assistant — one-click analyze + explain (issue #45, #99)

Insight parsing (issue #100, shared by /ask + analyze): the reply's Insight
block is extracted leniently — fences with 3+ backticks (optional spaces
before the tag, any tag case, missing newline after the fence), trailing
commas, and bare/unfenced JSON (the LAST qualifying object wins) are
accepted. A malformed or truncated Insight block (e.g. max_tokens cut the
JSON) is STRIPPED from `answer_md` and yields `insights: null` (light
repair may salvage a valid truncated prefix) — raw Insight JSON never leaks
into the visible answer. Unrelated code fences/prose stay untouched. The
prompt caps highlight lists at ~10-15 of the most salient nodes/edges.

Four `POST` endpoints sharing the /ask AI stack (key resolution:
personal encrypted key, else enterprise key; AiUsage recording; the
fenced-JSON Insight machinery per ADR-0001). All are AUTHENTICATED
(401 anonymous — deliberate deviation from the unscoped packet-read
endpoints: enterprise-key spend cannot be metered without a user).
Session lookups are UNSCOPED exactly like the packet-read endpoints
(the strict no-existence-leak 404 is decision #21, rename/delete/export
only): unknown ids answer 404 identically to the packet reads; any
EXISTING session is readable — foreign sessions are NOT hidden.

Analyze endpoints are CHAT TURNS (issue #99 — same behavior as /ask):
- Optional JSON request body `{chat_id?: string | null}` (the body is
  optional; a body-less POST still works). Omitted/empty/blank
  `chat_id` starts a new chat. A supplied `chat_id` is validated with
  the /ask semantics before any LLM call: unknown id OR chat belonging
  to another session -> 404 "Chat not found"; chat owned by another
  user -> 403 "You do not have access to this chat".
- On LLM success the exchange is persisted into the chat (lazily
  created when no `chat_id` was given — a failed LLM call creates no
  chat and persists nothing): two `AiChatMessage` rows in order —
  `role="user"` with the deterministic action line, then
  `role="assistant"` with the cleaned answer markdown (fenced Insight
  block stripped). The new chat's title = the action line (capped at
  50 chars). The AiUsage row is tagged with the chat id.
- Deterministic user message wording (FE renders the same optimistic
  bubble; documented contract):
  - session analyze: `Analyze captured traffic`
  - stream analyze: `Analyze stream {n}` (n = tcp.stream index)
  - node analyze: `Analyze node {ip}`
- Response adds `chat_id` (the existing or newly created chat). The
  returned chat_id continues as a normal chat: the user keeps chatting
  via POST /sessions/{id}/ask with `chat_id`, and the exchange shows up
  in GET /api/ai/chats (message_count + tokens include it) and
  GET /api/ai/chats/{chat_id}/export.
- 200 `{answer_md, insights|null, usage: {prompt_tokens,
  completion_tokens}, rate_limit: {limit, remaining}|null, chat_id}` —
  `insights` is the existing Insight payload (Graph Highlight + Filter
  Intents); `rate_limit` is the post-call enterprise-window state, null
  in personal mode.

- `POST /api/sessions/{id}/analyze` — one-click AI briefing of the whole
  capture; user line `Analyze captured traffic`. 400 "No capture content
  for this session" when the PCAP is gone or the session has zero
  packets; 403 no key / AI disabled; 429 enterprise rate limit
  (+ Retry-After); provider errors surface mapped (e.g. 502).
- `POST /api/sessions/{id}/streams/{n}/analyze` — same shape + body;
  the prompt context carries a stream-scoped packet sample; user line
  `Analyze stream {n}`. 404 "Stream N not found in this capture" for
  unknown stream numbers; 504 tshark timeout; 500 tshark failure.
- `POST /api/sessions/{id}/nodes/{ip}/analyze` — same shape + body;
  `{ip}` = topology node id; the prompt context carries a node-scoped
  packet sample (node edges from the cached topology); user line
  `Analyze node {ip}`. 404 "Node X not found in this capture" for ids
  absent from the topology.
- `POST /api/sessions/{id}/packets/{index}/explain` — plain-English
  explanation of one packet built from its dissection (tshark -V raw
  text; scapy layer-tree serialization fallback — both engines, scapy
  must never 500). UNCHANGED by #99: no request body, STATELESS — no
  chat is created, nothing persisted beyond the AiUsage row. 200
  `{packet_index, source: "tshark"|"scapy", explanation_md, usage,
  rate_limit}`. Packet-engine semantics mirror
  GET /sessions/{id}/packets/{index}/detail: 410 PCAP gone, 404
  unknown packet, 504 tshark timeout, 500 tshark failure; key errors
  keep the /ask semantics (403/429, provider-mapped statuses).

## Live capture (Branch 2 mission service — wire protocol v1; ground truth: netvisor-agent/docs/PROTOCOL.md)

Machine-facing CSR (NOT user-JWT auth — protected by the static deploy
token `NETVISOR_CAPTURE_DEPLOY_TOKEN` via `Authorization: Bearer`;
endpoint disabled entirely, always 403, when the token is unset):
- `POST /api/agents/csr` — body `{csr_pem, listen_addr?, listen_port?}`.
  Issues the agent's host client certificate (CN = host identity) from the
  capture CA (external via NETVISOR_CAPTURE_CA_CERT/KEY, auto-generated
  self-signed CA under capture_ca_dir otherwise) and upserts the agent
  registry row. 200 `{cert_pem}`; 403 invalid/missing deploy token (the
  token is never logged); 400 unparseable/self-inconsistent CSR; 422 no
  commonName (or >255 chars). Audit row `agent_issued`.
- EXTERNAL-CA MODE (NETVISOR_CAPTURE_CA_MODE=external, issue #36) reroutes
  the CSR endpoint; the AUTO-CA default is byte-identical legacy behavior:
  - `POST /api/agents/csr` with a new/changed CSR → **202**
    `{"pending": true, "cn": ...}` — the CSR is stored in the PENDING
    queue (new `capture_csr_requests` table, one row per CN, public
    material only), audit `agent_csr_pending`, NO registry row yet.
  - `GET /api/capture/agents/pending-csrs[?status=pending|delivered]`
    (JWT cookie, same audience as the agents list) — the queue for the
    operator, pending-first then by CN: list of
    `{cn, csr_pem, listen_addr, listen_port, requested_at, status,
    cert_pem, delivered_at}` (`status` = "pending"|"delivered";
    `cert_pem` null until delivered). 401 without a valid JWT.
  - `PUT /api/capture/agents/{cn}/certificate` (JWT cookie) — body
    `{cert_pem}`: the operator-signed host certificate. Validates
    parseable PEM + subject CN == path CN + certificate public key ==
    the queued CSR's public key (chain NOT verified — the operator PKI
    owns issuance). 200 with the updated queue row (status="delivered");
    400 on validation failure; 404 unknown CN; 401 unauthenticated.
    Audit `agent_cert_delivered` (actor_user_id + detail.delivered_by).
    Re-delivery REPLACES the stored certificate (upsert like manifest).
  - The agent RETRIES the identical CSR (the Ansible play re-runs): when
    the queue row is delivered AND the presented CSR's public key
    matches the delivered certificate's, the endpoint answers
    `200 {cert_pem}` with the operator-signed certificate — registry row
    upserted + audit `agent_issued` (detail.mode="external"); when the
    presented public key DIFFERS while a certificate is delivered →
    **409** (operator re-delivers explicitly). Re-requesting while
    still PENDING replaces the request (same key = idempotent retry;
    different key = fresh re-enrollment).
  - INVARIANT: external mode never touches the CA private key —
    NETVISOR_CAPTURE_CA_KEY configured is a config error; NETVISOR_
    CAPTURE_CA_CERT (public) is the REQUIRED trust anchor; the
    auto-generated CA is never created/read; sign_csr refuses cert-only
    material (defense in depth).
  - DIALER CERT (both modes): NETVISOR_CAPTURE_DIALER_CERT +
    NETVISOR_CAPTURE_DIALER_KEY (matched file paths) are NV's provided
    outbound-mTLS client certificate — honored when set, REQUIRED in
    external mode (auto-issuance is impossible without the CA key).
    Unset in auto mode = legacy auto-issued pair under capture_ca_dir.

Browser-facing agent list (JWT cookie, same auth as the mission API;
consumed by the FE capture page):
- `GET /api/capture/agents` — every registered capture agent, sorted
  online first then by CN (stable). 200 list of CaptureAgentOut:
  `{cn, display_hostname, status, last_seen_at, listen_addr,
  listen_port, capabilities, approved_manifest}`. `display_hostname`
  comes from the agent hello's optional `hostname` field (OS hostname,
  issue #39; null until an agent reports one, never cleared by a
  missing/empty value on a later hello — the UI falls back to `cn` when
  null/blank). `status` is the
  registry's own connection state (`unknown` = cert issued but never
  connected; `online`/`offline` as marked by the dialer's connection
  handler — never recomputed by this endpoint). `capabilities` mirrors
  the last hello's capability sheet (`{protocol, agent_id, generated_at,
  interfaces: [{name, ifindex, mtu, oper_state, ips}], listeners:
  [{proto, port}]}`) or null for an agent that never connected;
  `approved_manifest` is the stored allowlist (`{approved_ports,
  approved_interfaces?, allow_unfiltered_capture}`) or null. 401
  without a valid JWT. No secrets are ever included.
- `PUT /api/capture/agents/{cn}/manifest` — approve (upsert) the agent's
  allowlist manifest; the ONLY write path for
  `CaptureAgent.approved_manifest` (issue #14: mission validation reads
  it, nothing wrote it — a fresh agent could only become capture-ready
  via a manual DB edit). Body `{approved_ports: [int],
  approved_interfaces: [str], notes?: str}` — the exact shape mission
  validation consumes (approved_ports MUST be ints: `_validate_filter`
  checks plain membership against the task filter's int ports).
  Validation mirrors the agent's own allowlist loader
  (netvisor-agent/internal/allowlist): ports 1-65535, no duplicates,
  non-empty unique interface names; both lists stored SORTED; sane caps
  (64 ports / 32 interfaces / 500-char notes); extra body keys are
  forbidden (a typo'd key fails loudly instead of approving an empty
  allowlist). `allow_unfiltered_capture` is NOT accepted — the endpoint
  always stores False (conservative default; unfiltered capture stays a
  deploy-time decision on the agent's own manifest file). The body
  REPLACES the whole stored manifest (full upsert, not a merge).
  Auth: JWT cookie, same audience as the agents list — ANY logged-in
  user may approve (deliberate PoC semantics: no admin role exists,
  single-operator deployment). 200 CaptureAgentOut (the updated agent,
  same shape as the list rows); 404 unknown CN; 401 unauthenticated;
  422 invalid body. Audit row `manifest_approved` (actor_user_id +
  detail.approved_by = approver's username, detail.approved_manifest =
  what was stored).

Owner-scoped mission API (JWT cookie; decision #21 strict per-user
ownership — foreign or missing ids answer 404, no existence leak):
- `POST /api/capture/missions` — body `{reason` (mandatory, whitespace
  stripped, non-empty), `duration_sec?` (<= capture_max_mission_duration_sec,
  default 900), `tasks: [{agent_cn, interfaces?, filter}]`}; filter =
  `{proto: tcp|udp|any, ports?: [int], hosts?: [ip], capture_all: bool}`
  (PROTOCOL.md §8 — an empty filter matches NOTHING, so missions must
  constrain ports or set capture_all; hosts = bare IPs, single address
  family; the agent always adds its agent-local self-traffic exclusion —
  TCP/UDP to or from its own listen port is never captured, under explicit
  filters and capture_all alike, so the effective packet filter is the
  mission filter AND that exclusion; the signed filter payload is unchanged,
  issues #18/#78). 201 MissionOut. 400 mission-level validation (empty reason,
  duration over capture_max_mission_duration_sec, duplicate agent CN,
  hosts cap capture_max_hosts_per_mission (default 10) exceeded) as a
  plain string detail; 400 with a PER-HOST REASON LIST
  `[{agent_cn, reason}]` (schemas.capture.PreFlightIssue) when any task
  fails the create-time pre-flight (issue #16, frozen decision #6 — the
  hard block that closes the offline-agent bypass, issue #15's residual):
  the registry-row checks (unknown agent, no listen endpoint, no approved
  manifest, port not in the agent's approved_ports, unfiltered capture
  not allowed, bad host/interface) PLUS the agent status must be
  "online"; 409 per-agent concurrency cap
  (capture_max_concurrent_per_agent, default 2 — "stopping" tasks still
  hold their slot until the agent confirms).
  The dialer dispatches signed offers fire-and-forget after commit, then
  runs the two-phase start: offers -> accepts (agents PREPARE, capture
  closed) -> mission_release to every armed host when all tasks settled
  (audit `mission_released`), or at capture_arm_timeout_sec
  (NETVISOR_CAPTURE_ARM_TIMEOUT_SEC, default 60, anchored at creation)
  the partial-arm policy (release the armed hosts; never-armed tasks fail
  with task detail "did not arm within {N}s" + audit `mission_arm_timeout`;
  zero armed hosts fail the whole mission).
- MissionOut shape (create/list/detail/stop): `{id, reason, state,
  created_at, started_at, ended_at, requested_duration_sec, bundled_bytes,
  session_id, session_filename, tasks: [{id, agent_cn, state, filter_json,
  interfaces, detail}]}`. `bundled_bytes` = UNCOMPRESSED pcap bytes (the protocol
  size-cap metric). `session_id` = id of the standard session the mission
  finalized into (null until then). `session_filename` = the finalized
  session's ACTUAL display filename (with the date-dedupe suffix), resolved
  from the session row whenever `session_id` is set (mission detail/list
  carry it when finalized — the UI shows the final name without an extra
  API call); null while unfinalized. task `detail` = the agent-reported
  per-host record the dialer persists: mission_complete closing counters
  (`packets, bytes, chunks_sent, chunks_acked, chunks_buffered,
  chunks_dropped, detail` — whichever the frame carried) and/or
  mission_refuse (`refuse_code, refuse_detail`), or the arm-phase
  failure (`detail: "did not arm within {N}s"`, issue #16); null until
  reported. The agent appends `; dropped: <N> chunks` to its terminal
  `detail` when chunks were dropped (PROTOCOL.md §3, issue #77) and NV
  keeps it verbatim in task `detail.detail` and the terminal
  `mission_status` / `mission_complete` audit row.
  Capture byte counters (issue #77 — four distinct quantities, never
  interchangeable): agent task-detail `bytes` = UNCOMPRESSED pcap bytes
  captured on the host, INCLUDING chunks the agent later dropped; mission
  / SSE `bundled_bytes` = UNCOMPRESSED pcap bytes of the chunks NV
  received and applied (applied chunks only); SSE `counters.chunk_bytes` =
  COMPRESSED gzip bytes of the stored chunk files on disk (all stored
  chunks, orphaned hosts included); the merged session = all stored chunks
  of the mission merged into one pcap(ng), so its size differs from the
  gzip chunk bytes and from `bundled_bytes` (container/merge formatting).
  Agent drops also produce an `agent_chunks_dropped` audit row on the
  mission_complete reconciliation path.
- `GET  /api/capture/missions` — the caller's own missions, newest first.
- `GET  /api/capture/missions/{id}` — detail, 404 own-only.
- `POST /api/capture/missions/{id}/stop` — records the stop REQUEST:
  every non-terminal task flips to the NV-internal `stopping` state (the
  stop survives reconnects — the dialer re-sends mission_stop), audit
  `mission_stop_requested`, dialer delivery. 409 when already terminal.
  The agent's mission_status frames drive the actual transition.
  Stranded-aggregate exception (#21): when the stored state is still
  active but EVERY task already reads terminal, the stop settles the
  aggregate instead (terminal state + ended_at), finalizes into the
  standard session, and publishes the terminal status — the response
  carries the settled state; a repeat stop meets the honest 409.
- `POST /api/capture/missions/{id}/stop/{agent_cn}` — per-host stop
  (#32): flips ONLY the targeted host's task to `stopping` (the
  whole-mission stop above is UNCHANGED — still flips every non-terminal
  task, STOP ALL semantics). Owner-scoped 404 like the other mission
  endpoints, 404 when the mission has no task for `agent_cn`, 409 when
  THAT task is already terminal (honest conflict — the stranded-aggregate
  force-settle stays whole-mission-only). Audit `mission_stop_requested`
  with `agent_cn` set (the whole-mission row carries no agent_cn);
  dialer delivery goes to that agent only and is re-sent on reconnect
  like any `stopping` task; the `stopping` task keeps holding its
  per-agent concurrency slot until the agent confirms terminal. No SSE
  event unless the AGGREGATE transitions (a per-task stop alone never
  terminalizes it — the FE refetches).
- `GET  /api/capture/missions/{id}/stream` — SSE live topology stream,
  owner-scoped like the other mission endpoints (cookie auth works with
  EventSource), media type text/event-stream. Events:
  - `snapshot` — the CURRENT full state, on connect and as the FINAL
    event before a clean close on a terminal state:
    `{mission: {id, state, started_at, ended_at, bundled_bytes,
    session_id}, topology: {sessionId, filename, elements: {nodes,
    edges}, stats}, counters: {chunks_stored, chunks_applied,
    chunk_bytes, bundled_bytes}}` — `topology` is byte-shape-compatible
    with GET /api/sessions/{id}/topology (Cytoscape nodes/edges/stats).
  - `delta` — as chunks are applied; carries ONLY the new/updated
    elements (the FE merges by element id): `{seq, agent_cn, elements:
    {nodes, edges}, stats, counters}`.
  - `status` — mission state changes: `{state, detail?}`.
  - `: keepalive` comment every NETVISOR_CAPTURE_SSE_KEEPALIVE_SEC
    (default 15) while idle; the stream CLOSES cleanly right after the
    final snapshot once the mission is terminal.

Mission state machine (PROTOCOL.md §3; the mission state AGGREGATES its
per-host tasks, never flipped directly):
- task states: `pending` -> `starting` -> `running` -> terminal
  `completed | stopped | orphaned | failed` (failed = agent refusal /
  no-show). NV-internal `stopping` = stop requested, agent not yet
  confirmed. Agent frames (mission_accept/refuse/status/complete) drive
  the transitions idempotently: terminal tasks accept nothing, a
  `stopping` task accepts only terminal confirmations, bogus downgrades
  are ignored. mission_complete is the FINAL frame (closing counters).
- mission aggregate: any active/stopping task -> `running` (only
  `pending` while nothing has left pending); all-terminal -> the WORST
  outcome wins: failed > orphaned > stopped > completed — EXCEPT a
  task whose terminal `stopped` confirmed a USER stop (it was in the
  NV-internal `stopping` state; audit detail notes
  `agent_status: "stopped", user_stop: true`): it aggregates as
  `completed`, so a user-stopped mission ends "completed" and
  "stopped" remains for abnormal ends only (agent SIGTERM/panic
  outside a user stop).
- Finalization: when EVERY task is terminal the mission finalizes —
  chunks assembled in strict seq order per agent, merged across agents
  with the same chronological multi-PCAP merge uploads use (mergecap,
  scapy fallback), then created through the STANDARD session pipeline:
  pcapstore blob + sessions row (same schema as any upload, never
  expires — logged-in owner) + topology JSON. `sessions.capture_meta`
  (JSON, populated ONLY on mission-finalized sessions) carries
  `{mission_id, reason, owner, state, agents, filters, counters,
  bundled_bytes, finalized_at}` — not part of any response schema yet
  (the FE branch decides what to surface). The mission row stores
  `session_id` + `finalized_at` — the idempotency anchor: a duplicate
  mission_complete, a sweep re-run or a finalize retry can never create
  a second session. Finalized session filename = `<reason>` (the
  operator's typed name — no mission tag; the tag was dropped 2026-12-07,
  historical `[mission <id8>]` rows still peel correctly in dedup); when
  the owner already has a session whose name matches the reason exactly
  or matches any peeled variant (historical mission tags and/or dedup
  date tags stripped — so a reason ending in a date-tag-like suffix still
  collides), the mission's start date is inserted —
  `<reason> (DD.MM.YYYY)`, or the full `DD.MM.YYYY HH:MM` timestamp when
  even that exact name exists; if the timestamped name collides too
  (same-reason missions within the same minute), the timestamped name is
  duplicated rather than looping (the dedup scope is the mission owner's
  sessions, uploads included).
  Partial data finalizes too (orphans/drops): fewer chunks than
  the agent reported sent still produces a session from what NV has, with
  the shortfall audited — never blocked. A mission with NO usable data
  finalizes WITHOUT a session (stamped + audited).
- Orphan handling (PROTOCOL.md §5, the agent will NOT resume): a task in
  `starting/running/stopping` whose agent connection is down (agent row
  missing/offline, or last_seen older than
  NETVISOR_CAPTURE_ORPHAN_THRESHOLD_SEC, default 300 — matched to the
  agent's orphan_buffer_seconds window so NV never finalizes while the
  agent might still re-deliver buffered chunks) is marked ORPHANED by the
  periodic sweep, audited (`mission_orphaned`), and its mission finalizes
  from the chunks already delivered.
- Retention: NETVISOR_CAPTURE_RETENTION_DAYS (0 = infinite). A startup
  sweep (alongside the expired-anonymous-session cleanup) removes
  finalized missions' raw .pcap.gz chunk files once their session exists
  in pcapstore; the persisted mission topology.json, the capture_chunks
  rows (provenance/UI counters) and the mission/audit rows are KEPT
  (missions/audit are never retention-deleted in v1; audit is
  append-only).
- Audit (append-only capture_audit): one row per transition —
  mission_created, mission_offered, mission_accepted, mission_refused,
  mission_status, mission_stop_requested, mission_complete,
  agent_chunks_dropped (when the agent reports chunks_dropped > 0),
  mission_orphaned, mission_finalized (with session_id),
  mission_finalize_failed (retryable failures),
  capture_artifacts_pruned (retention), manifest_approved (agent
  allowlist approval via PUT /api/capture/agents/{cn}/manifest),
  agent_csr_pending + agent_cert_delivered (external-CA queue flow,
  issue #36), plus chunk-level rows
  (chunk_duplicate, chunk_malformed, chunk_unknown_mission,
  chunk_apply_failed). Counter mismatches (agent chunks_sent vs chunks
  NV stored) log a warning and NEVER block finalization.
- Engine note: session/mission TOPOLOGY is always built by the scapy
  parse engine (services.parser -> services.topology); the tshark/scapy
  mode switch (NETVISOR_PACKET_SOURCE) governs the packet-TABLE filter
  endpoints only — topology shape is identical either way. Mission
  chunks are gzipped classic pcap (PROTOCOL.md §7, approved deviation
  from the design spec's pcapng).

Packet filter query params (BOTH /packets and /packets/endpoints):
- protocol, protocol_exclude (comma lists; OR within, AND across) — match
  the scapy parser's protocol LABEL (the table's protocol column), NOT
  tshark's wire dissection (issue #82). Port labels come from the shared
  port table (parser.TCP_PORT_LABELS / UDP_PORT_LABELS): https = every
  TCP frame on port 443 (SYN/ACK/ACK handshake frames included), http =
  TCP port 80/8080, ssh = TCP port 22, dns = UDP port 53; first match
  wins when a frame carries two table ports (http > https > ssh). tcp /
  udp cover their whole transport family (all TCP frames incl. the
  http/https/ssh labels, all UDP frames incl. dns); arp / icmp / other by
  layer presence (other = IP/IPv6 without TCP/UDP/ICMPv4, ICMPv6
  included). Both engines build from the same table, so protocol=... row
  sets are identical; the only valid labels are tcp/udp/arp/icmp/other/
  dns/https/http/ssh — any other label (e.g. tls, ftp, smtp, telnet, dhcp,
  quic) matches NOTHING, never a tshark filter error. Note the packet
  table's protocol column on a tshark deployment still shows wire
  dissection (TLS, DHCP, ...) — the protocol= filter is label-based, so
  filtering by a dissected column value returns nothing.
- port, src_port, dst_port (OR syntax: "443, 8443", "443||8443"; STRICT equality —
  443 never matches 8443; bogus input matches NOTHING, never "no filter")
- ip (either side), src_ip, dst_ip — octet-prefix semantics via parse_ip_filter():
  dotted input = CIDR prefix ("192." → 192.0.0.0/8, full IP = exact);
  bare number = ANY octet equals it ("117" matches x.x.x.117 AND 117.x.x.x).
  ip_direction (src|dst|any, default any) selects which side the generic `ip`
  filter matches; `any` matches either side (the sidebar node drill-down uses
  it so the list matches the node's bidirectional totalPackets)
- subnet + subnet_scope (local|external), stream, search, syn_only, rst_only
- flags (comma-separated TCP flag names: ack, psh, rst, fin, syn —
  case-insensitive, order-insensitive, deduplicated; AND semantics: a
  packet must have ALL requested flags set in its TCP layer; packets
  without a TCP layer are excluded; unknown name → 400 listing the
  valid values; empty/absent → no flag filtering)
- analysis (issue #43 slice A — computed TCP analysis frame-set filter;
  BOTH routes and BOTH engines): comma-separated analysis names,
  case-insensitive, order-insensitive, deduplicated, OR within (only
  `retransmissions` today; the list is extensible). Empty/absent → no
  analysis filtering; unknown name → 400 listing the valid values (same
  convention as `flags`). `retransmissions` matches TCP segments whose
  non-empty sequence range ([seq, seq + 1 for SYN + payload bytes + 1 for
  FIN), wrap-safe in 32-bit sequence space) overlaps a range already seen
  in the SAME stream direction (canonical endpoint pair + sender, IPv4 or
  IPv6, with or without a captured SYN): exact duplicate payloads,
  partial overlaps, SYN/SYN-ACK retransmissions and FIN retransmissions
  count; zero-length segments (pure/duplicate ACKs, RST) never count;
  out-of-order / gap-filling segments with unseen sequence space do not
  count; keep-alive probes (payload <= 1 byte at seq == highest seen end
  sequence - 1, no SYN/FIN) are excluded (Wireshark TCP Keep-Alive, not a
  retransmission). ANDs with every other filter type (different types
  AND; comma lists within one type OR). `/packets/endpoints` reflects the
  analysis-filtered frame set.
- new_hosts_window_s (issue #91 — computed new-hosts frame-set filter;
  BOTH routes and BOTH engines): a finite positive number of seconds
  (float). Absent/empty → no filtering; non-positive, non-numeric or
  non-finite (nan/inf) → 400 naming the constraint (same convention as
  `flags`/`analysis`). A host is any packet endpoint (IPv4/IPv6 address,
  ARP protocol address, broadcast/multicast address included) and is `new`
  for W seconds after its FIRST packet in the capture:
  `first_seen[host]` = minimum packet timestamp over every packet where the
  host appears as an endpoint, and a packet matches when AT LEAST ONE
  endpoint satisfies `packet.timestamp - first_seen[endpoint] <= W`
  (boundary inclusive). This catches late joiners anywhere in the capture,
  not only at the start; a capture that starts mid-conversation first-sees
  every host at its first captured packet (all hosts new at t0 — expected
  by this definition). Multiple packets from the same new host match while
  it stays inside the window; packets whose endpoints are both older than
  the window are excluded. ANDs with every other filter type; composes
  with `analysis=` as an intersection of computed frame sets.
  `/packets/endpoints` reflects the filtered frame set. No backend default
  (the FE quick filter passes 30s; param absent = off).
- page, page_size
- `search` semantics (BOTH engines, shared sanitizer in
  src/services/search_terms.py): one case-insensitive substring term,
  OR across info/srcIp/dstIp/srcPort/dstPort/protocol + payload text
  (case-insensitive ASCII inside the full frame bytes) + hex bytes
  (hex syntax = `0x` prefix or `:`/`-`/space separators with even-length
  pure-hex remainder; bare words are NOT hex; invalid hex → text
  fallback; hex matches the raw byte sequence, tshark: `frame contains
  de:ad:..`, verified on 4.4.5); term is stripped of `"` `\` `^` +
  outer whitespace (WSRE cannot express a literal caret — verified on
  tshark 4.4.5); whitespace/sanitized-empty term ⇒ no filter. tshark
  3.x degrades to Info-only search (never a 500; payload/hex are 4.x
  capabilities).

Engine parity rules (tshark vs scapy — MUST stay identical):
- packet_source.py dispatches; NETVISOR_PACKET_SOURCE env/settings overrides
- protocol filters are label-based on both engines (shared port table in
  parser.py, issue #82): tshark never filters protocol labels by wire
  dissection (protocol=https is TCP port 443 on both, handshake frames
  included); pinned by the #42 parity matrix (protocol_http/https/ssh)
- IP filters match ARP protocol addresses (arp.src/dst.proto_ipv4; scapy uses
  parser psrc/pdst); self-traffic (src==dst) never becomes an edge
- analysis= filters (issue #43) are COMPUTED frame-set filters: one shared
  Python detector (`src/services/tcp_analysis.py`) runs over the parsed
  packet list and both engines apply the exact same 1-based frame number
  set (tshark via an explicit `frame.number==...` clause ANDed with the
  other clauses — empty set → `frame.number==0`, matches nothing; scapy via
  the precomputed set). Parity therefore holds by construction; tshark's
  `tcp.analysis.*` fields are test-oracle only (no mirroring of ACK-timing
  heuristics). The parity fixture/oracle pins `retransmissions` against
  tshark's `tcp.analysis.retransmission` on a synthetic retransmission
  capture.
- new_hosts_window_s= filters (issue #91) are COMPUTED frame-set filters on
  the same machinery: one shared Python first-seen detector
  (`src/services/new_hosts.py`) runs over the parsed packet list and both
  engines apply the exact same 1-based frame number set (tshark via the
  same explicit `frame.number==...` clause, empty set → `frame.number==0`;
  scapy via the precomputed set), so parity holds by construction. The
  combined computed set is the INTERSECTION of every requested computed
  filter (`analysis=` and/or `new_hosts_window_s=`).
- IPv6 endpoints are read on both engines: the tshark row/endpoint field
  extraction falls back to `ipv6.src` / `ipv6.dst` when there is no IPv4
  layer (same pattern as the ARP protocol-address fallback).
- Parity regressions = the recurring bug class; test BOTH engines on the SAME pcap

Cytoscape-compatible topology response: {session_id, elements:{nodes,edges},
stats} — node: id/label/type/totalPackets/totalBytes/protocols; edge:
id/source/target/weight/protocols/totalBytes/totalPackets. Since issue
#49 (host classification M1/M2) each node ALSO carries vendor
(resolved manufacturer — scapy manuf DB first, DHCP option 60
vendor-class fallback, null when unknown), confidence (0.0-1.0 device-
type ladder confidence), hostname (best-evidence candidate name —
DHCP option 12 / mDNS A-AAAA-SRV-PTR / NBNS registrations / DNS
answers + PTR + qnames, ranked by confidence), hostnameConfidence and
hostnameEvidence (ranked {name, source, confidence} trail, capped at
10; all three null when no hostname was claimed). The fields are
optional in the schema — pre-#49 cached topology JSONs keep loading.
The node TYPE/confidence ladder is UNCHANGED by hostname evidence (the
behavioral-model rewrite is issue #49 L, deferred). Topology is built
by the scapy parse engine only (see Engine note above). Frontend mirror:
netvisor-frontend/src/types/network.types.ts — KEEP IN SYNC with
netvisor-backend/src/schemas/topology.py.
