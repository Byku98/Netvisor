# Changelog

All notable changes to NetVisor. Format: keep-a-changelog; semver tags.

## v1.19.2 — 2026-12-30

> **DATABASE MIGRATIONS**: none.
>
> **VERSION COUPLING**: unchanged — no capture-agent changes (existing agents
> pair cleanly).
>
> **RELEASE STATUS**: bugfix — GA4 analytics now actually reports page views
> on the demo, and boot no longer blanks the app / drops analytics when the
> shared-host backend is rate-limited or hangs.

### Fixed

- **GA4 reported zero page views (#102)**: the gtag bootstrap queued plain
  Arrays in `dataLayer`; gtag.js ignores Array commands and silently sent no
  collect hits (gtag.js itself loaded fine). `gtag()` now queues the standard
  `arguments` object, so page views reach GA4 (verified end-to-end: collect
  POST returns 204). The previous check only confirmed gtag.js loaded, not
  that a hit was sent.
- **Demo boot blanked the app / skipped analytics when `/api/config` was
  throttled or hung (#102)**: boot no longer blocks first render on the config
  fetch. `/api/config` is fetched in the background with a 5 s timeout and one
  bounded retry (network errors / 5xx; short 429 Retry-After honoured, a long
  LiteSpeed rate-limit gives up instead of hammering prod). The config store
  hydrates when it arrives; Google sign-in is wrapped locally in the login
  modal so hydration never remounts the app tree and self-hosted deployments
  never load the Google script.

### Changed

- **GA4 static config for the demo (#102)**: the FTP deploy now also uploads a
  static `/public_html/ga4.json` (`{"ga4MeasurementId":"..."}`) from the same
  `GA4_MEASUREMENT_ID` CI secret (never in repo/artifacts/Docker); the frontend
  fetches it at boot independently of the backend so analytics survives API
  throttling. Revoking/clearing the secret uploads OFF config (`{}` + empty
  env fragment) so analytics actually turns off. Smoke summary reports the
  static file status; contract/deployment docs updated; the literal demo
  measurement ID was redacted from historical session logs.

## v1.19.1 — 2026-12-22

> **DATABASE MIGRATIONS**: none.
>
> **VERSION COUPLING**: unchanged — no capture-agent changes (existing agents
> pair cleanly).
>
> **RELEASE STATUS**: bugfix — failed single-file PCAP uploads no longer
> leave orphaned files in the content-addressed store.

### Fixed

- **Failed single-file PCAP uploads leave orphaned blobs in pcapstore (#101)**:
  single-file uploads now parse the uploaded bytes from memory before writing
  the content-addressed blob, so corrupt, empty or zero-packet captures return
  the same 400 errors without leaving an orphaned blob behind (on Windows the
  previous write-then-parse path could not unlink the blob because scapy's
  failed `PcapReader` held the file handle). Regression tests cover corrupt,
  empty and zero-IP-packet uploads; no session row, cookie or topology file is
  created on failure.

## v1.19.0 — 2026-12-21

> **DATABASE MIGRATIONS**: none.
>
> **VERSION COUPLING**: CHANGED — the capture-agent binary changed (#39: hello
> now reports the OS hostname). The new hello field is additive and
> backward compatible (old agents still work; older NetVisor ignores the
> field), but ship updated agents alongside NetVisor to get OS hostnames in
> the UI.
>
> **RELEASE STATUS**: Sanding the Edges + AI chat/analysis UX + capture UX —
> new quick filters, analyze-into-chat, robust highlight parsing,
> post-completion mission flow, agent hostname, packet-list/resize fixes,
> log rotation, and frontend UX polish.

### Added

- **TCP retransmission filter + Errors / retransmissions quick filter (#43)**:
  new `analysis=retransmissions` query param on `/packets` and
  `/packets/endpoints`, backed by one shared computed frame-set detector
  (`tcp_analysis.py`) applied identically on tshark and scapy; 400 on unknown
  values, AND-composes with other filters; frontend filter threading +
  quick-filter recipe (EN/PL).
- **New-hosts window filter + New hosts quick filter (#91)**:
  `new_hosts_window_s` (positive float seconds) matches packets where at
  least one endpoint is still within the window after its first packet in
  the capture; shared computed frame-set layer reused from `analysis=`
  (AND/intersection); tshark packet/endpoint rows now also carry IPv6
  addresses for parity; 30 s "New hosts" quick-filter recipe (EN/PL).
- **AI analyze actions append into the current chat (#99)**: Analyze node /
  capture / stream now behave like normal chat turns — the backend accepts
  an optional `chat_id`, lazily creates a chat when none exists, persists
  the user action line + assistant answer with usage tagged to the chat and
  returns `chat_id`; the frontend opens the chat panel, appends the exchange
  as normal bubbles and continues the same chat for follow-up questions. The
  separate analysis panel is retired; Explain packet stays inline.
- **Post-completion mission flow (#53)**: terminal live-capture missions show
  a capture summary (session, hosts, duration, packets, bytes, dropped
  chunks) and three actions — Show captured traffic, Export (PCAP download),
  Start new capture (fresh composer).
- **Agent OS hostname in hello → display_hostname (#39)**: the capture agent
  reports `os.Hostname()` in its hello frame (additive protocol v1 field,
  `omitempty`); the backend stores cleaned non-empty values into
  `display_hostname` from both the connection hello and the liveness probe
  without clobbering existing values; UI already prefers it over the cert CN.
- **Agent idle / last-seen hint (#40)**: offline agents with a known
  `last_seen_at` show a localized "Idle — last seen …" hint instead of a
  flat Offline label.
- **AI analyze/explain actions gated on a configured key + icon consistency
  (#98)**: one-click analyze/explain triggers use the `Sparkles` icon and stay
  disabled with an EN/PL hint until an enterprise or personal AI key is
  active; AI config loads eagerly on sign-in and reloads on identity change /
  resets on logout.

### Fixed

- **Bounded, rotating server log (#31)**: `logs/netvisor.log` now uses a
  size-based `RotatingFileHandler` — rolls over at `NETVISOR_LOG_MAX_BYTES`
  (default 10 MiB) and keeps `NETVISOR_LOG_BACKUP_COUNT` backups (default 5,
  ~60 MiB total cap on the 1 Gi `netvisor-logs` PVC; `0` max bytes disables
  rotation, restoring the old unbounded single-file behavior). The root log
  level is configurable via `NETVISOR_LOG_LEVEL`
  (`DEBUG|INFO|WARNING|ERROR|CRITICAL`, case-insensitive; an invalid value
  fails startup loudly; default `DEBUG` preserves current behavior). Rotation
  is single-process (stdlib handler): current deployments run one process per
  instance; forked Passenger workers can at worst drop lines during a
  concurrent rollover.
- **Session-name dedup edge (#37)**: step-1 dedup matches the cleaned reason
  against every peeled variant of stored names (exact match included), so a
  reason ending in a date-tag-like suffix (`Report (07.12.2026)`) still
  collides; the ladder's final branch duplicates the timestamped name on the
  accepted same-minute edge; regression + 4th-mission tests.
- **Large-capture node packet list (#92)**: clicking a node now filters
  packets on both sides (`ip` + `ip_direction=any`), so the sidebar list
  matches the node's bidirectional packet count; PacketList owns its scroll
  container, adds a localized clickable Load more button, explicit page state
  and stale/duplicate-load guards.
- **AI highlights / insights JSON parsing (#100)**: truncated or unfenced
  insights JSON no longer leaks raw JSON into the answer or drops the
  highlight — relaxed fence matching (3+ backticks, spaced/case tags, missing
  newline), trailing-comma tolerance, balanced-brace fallback, light repair
  for truncated JSON, and fail-safe stripping of malformed insight blocks;
  prompt caps highlight list size; adapters expose `finish_reason` and warn on
  truncation; frontend renders dropped-intent objects cleanly.
- **Graph resize (#93)**: a `ResizeObserver`-driven, rAF-debounced
  `cy.resize()` keeps the graph filling its container on sidebar open/close,
  drags and mount (window-resize fallback; null-safe zoom handlers).
- **Packet formatting (#94)**: raw frame bytes in the Len column (`1514 B`),
  wider sidebar timestamp column, port-less endpoints omit `:*`, compact
  count carry (`999_999` → `1.0M`), hex offset width grows past 4 digits for
  >64 KiB packets.
- **Packet drill-down UX (#95)**: PacketTable gets a localized Load more
  fallback + explicit page state + stale-response guards + scroll reset;
  PacketList/PacketDetails localize their states, filter-aware empty states
  and a Retry action in PacketDetails; EN/PL copy added.
- **Packet detail field cap (#96)**: long layers in packet details are capped
  at 16 fields with a localized "Show all N fields" / "Show fewer" toggle.

## v1.18.0 — 2026-12-18

> **DATABASE MIGRATIONS**: none.
>
> **VERSION COUPLING**: CHANGED — this release changes the capture-agent
> binary (interface degradation #84, dropped-chunk detail note #77): deploy
> NetVisor and the capture agents together when upgrading from <= v1.17.1.
>
> **RELEASE STATUS**: hardening round — auth, capture-agent reliability,
> engine parity, release gates, frontend test framework.

### Added

- **Frontend test framework (#59)**: vitest + @testing-library/react + jest-dom
  (jsdom) with starter tests (helpers, store, hook, component) and `npm test`;
  the release Gates job now runs `npx vitest run` (renamed `Gates (version +
  ruff + pytest + tsc + vitest)`), so a failing FE test blocks build/deploy.
- **Auth: reject email-less Google ID tokens (#89)**: `POST /api/auth/google`
  rejects a token without an email claim with 401 `Google account has no
  email` before any DB access — no email-less accounts (kills the
  `users.email` UNIQUE("") 500 path).

### Fixed

- **Capture agent degrades on a dead interface (#84)**: a read error or open
  failure on one interface of a multi-interface mission no longer kills the
  mission — the agent retries/reopens briefly, marks that interface dead and
  keeps capturing on the healthy ones (`; degraded: <iface>: <err>` in the
  terminal detail); it fails only when no interface remains. Duplicate
  interface names are refused.
- **Dropped chunks are visible in the final state (#77)**: the agent appends
  `; dropped: N chunks` to non-failed terminal details; the four byte
  counters are defined (agent bytes incl. dropped, `bundled_bytes` applied,
  chunk gzip on disk, merged session) and UI counter tooltips clarified.
- **`protocol=` filters match the same frames on both engines (#82)**:
  protocol labels (`https`/`http`/`ssh`/`dns`) are matched by the shared port
  table on tshark and scapy alike (port-based, not wire dissection); unknown
  labels match nothing; the parity matrix is extended.
- **Never-dispatched offers get an honest detail (#81)**: tasks whose offer
  frame was never sent report `offer never dispatched (mission state changed
  before offer)` instead of the misleading agent-restart wording.
- **Dialer: bounded offer-send drains (#30)**: each offer frame send is
  wrapped in `NOTIFY_TIMEOUT_SEC`, so a stalled peer can no longer hang the
  probe sweep.
- **Time filter clock anchors fixed (#90)**: `resolveAnchorEpoch` now returns
  epoch seconds; typing a clock in the time filter applies the right window.
- **Flaky stop-confirmation test fixed (#83)**: cross-thread lazy ORM refresh
  on the shared session (expire_on_commit) — `mission_id` is captured eagerly
  on the main thread.

### Changed

- **Release pipeline: tag-vs-APP_VERSION gate (#88)**: Gates now fails when
  the pushed tag does not match `APP_VERSION` in
  `netvisor-backend/src/config.py` — before Build / Release / Docker / FTP.
- **Release smoke is 429-tolerant (#6)**: honors `Retry-After` without
  burning attempts (shared 600 s budget + 5-wait per-probe cap, zero →
  120 s), jittered settle; a rate-limited blind probe ends INCONCLUSIVE with
  a `::warning::` + manual-verification note (exit 0) instead of a red X;
  smoke timeout 20 → 30 min.
- **Frontend bundle split (#64)**: graph/cytoscape chunk lazy-loaded
  (`React.lazy` + Suspense, EN/PL `loadingGraph` fallback) + rolldown
  `codeSplitting` groups; initial JS 1,260 kB → ~645 kB, no chunk >500 kB.
- **Frontend cleanup (#41)**: one shared `formatBytes` (9 duplicates removed)
  and `CapturePage` split (896 → 487 lines: MissionComposer,
  CapturePageHeader, use-mission-composer hook).
- **Self-traffic capture exclusion documented + tested (#78)**: the agent
  already excludes its own `listen_addr` transport from every capture (since
  v1.16.0); now pinned by agent-layer tests and documented.
- **Ansible agent role (#79)**: collection requirement pinned
  (`community.crypto >= 2.0.0` via `requirements.yml`).

## v1.17.1 — 2026-12-17

> **DATABASE MIGRATIONS**: none.
>
> **VERSION COUPLING**: unchanged — this release does NOT change the agent
> binary. Existing agents pair fine with it.
>
> **RELEASE STATUS**: single auth bug fix + internal tooling chore.

### Fixed

- **Auth: passwords longer than 72 bytes no longer 500 (#85)**: bcrypt 5
  rejects inputs over 72 bytes, so `POST /api/auth/register` returned a 500
  for long passwords and `POST /api/auth/login` returned a 500 for ANY
  existing account when an oversized password was submitted (unauthenticated
  path). Registration now rejects passwords over **72 UTF-8 bytes** with a 422
  validation error (measured in bytes, not characters); login with an
  oversized password returns the normal **401 Invalid credentials** — never
  500 — and does not silently truncate (a 72-byte password plus extra suffix
  bytes cannot authenticate).

### Changed

- Internal: subagent model definitions switched to the current provider
  model (repository tooling only, no application behavior change).

## v1.17.0 — 2026-12-17

> **DATABASE MIGRATIONS**: YES — `a3b4c5d6e7f8` adds the `capture_csr_requests`
> table (external-CA mode CSR queue). The app auto-migrates at startup
> (NETVISOR_AUTO_MIGRATE default true); Docker/k8s installs upgrade
> automatically. The migration also fixes `e6f7a8b9c0d1`'s boolean default
> for FRESH PostgreSQL installs (#86) — existing installs are stamped past it.
>
> **VERSION COUPLING**: unchanged — this release does NOT change the agent
> binary. Existing v1.16.x agents pair fine with it.
>
> **PYTHON NOTE**: PostgreSQL support ships behind the optional extra
> `pip install .[postgres]` (psycopg) — the default SQLite install is lean
> and unchanged.

### Added

- **External database support (#2/#3/#4)**: set `NETVISOR_DB_URL` to any
  SQLAlchemy URL (PostgreSQL first via the optional extra) and NetVisor
  runs entirely against it — engine selection, startup auto-migrations and
  alembic all source the same setting verbatim; unset keeps the zero-config
  local SQLite byte-identical. Ships with a one-shot migration tool
  (`netvisor-backend/scripts/migrate_db.py`, `--dry-run`/`--force`, row
  verification, encrypted keys copied byte-for-byte) and a commented
  Postgres service + docs in the compose file (backup/restore story for
  both engines documented).
- **AI one-click analysis (#45)**: four new endpoints — `POST
  /api/sessions/{id}/analyze` (whole-capture briefing),
  `/streams/{n}/analyze`, `/nodes/{ip}/analyze`, and `/packets/{index}/explain`
  (plain-English explanation from the dissection, both tshark and scapy
  engines). One click in the UI from the AI panel, the stream-focus row,
  any node, or any packet — responses reuse the insights highlight/apply
  machinery and the enterprise rate-limit ledger; one click is stateless
  (no chat is created). Requires a signed-in user (LLM spend cannot be
  metered anonymously).
- **Host classification M1+M2 (#49)**: nodes gain hostname evidence
  (DHCP option 12 + vendor class, mDNS, NBNS, DNS — ranked with a capped
  trail) and expose `vendor` + `confidence`; the UI shows "?" tooltips
  ("Google device (conf 0.7)", "known as laptop-01 (DHCP, conf 0.9)") and
  a per-node evidence panel. Type classification ladder unchanged.
- **External-CA mode (#36)**: new `NETVISOR_CAPTURE_CA_MODE=external`
  queues agent CSRs as PENDING for an operator-owned PKI (NV never touches
  the CA key — enforced structurally), with operator endpoints to review
  and deliver signed certificates, dialer client certificate provided via
  config, and a full rotation/revocation runbook (docs/CAPTURE_PKI.md).
- **Env parametrization audit (#46)**: every deployment-varying value is
  now settable via env — new `NETVISOR_COOKIE_SECURE`, `NETVISOR_COOKIE_SAMESITE`,
  `NETVISOR_ANON_RETENTION_HOURS`, `NETVISOR_LOG_DIR`, `NETVISOR_TSHARK_PATH`,
  `NETVISOR_MERGECAP_PATH`, `NETVISOR_UVICORN_HOST/PORT` (Docker), plus
  `NETVISOR_BASE_DIR`/`NETVISOR_DATA_DIR` now relocating every child store.
  All defaults equal the previous hardcoded behavior (unset = unchanged).

### Changed

- **Auth cookie behavior is configurable (#46)**: cookie Secure/SameSite
  flags and the anonymous-session retention (one source for the cookie
  max-age and the DB expiry) — defaults identical to v1.16.4.

### Fixed

- **Fresh PostgreSQL installs (#86)**: the `e6f7a8b9c0d1` migration's
  boolean `server_default '0'` was invalid DDL on PostgreSQL
  (`DatatypeMismatch`) — any from-scratch Postgres `alembic upgrade head`
  failed. Fixed in the migration and the ORM model.
- **Alembic URL interpolation (#2 gate)**: a `NETVISOR_DB_URL` containing
  percent-encodings (e.g. `%40` for `@`) crashed the alembic path while the
  ORM accepted it — both now honor the same URL verbatim.

### Tests

- **Auth test-coverage audit (#44)**: 36 new fixture-free tests covering the
  full `/api/auth/*` surface, JWT mechanics (expired/wrong-secret/alg=none),
  cookie attributes (Secure auto-detect, 7-day max-age) and the
  `/users/me/sessions` auth gap. Backend suite: 681 → 947 passed.

## v1.16.4 — 2026-12-16

> **DATABASE MIGRATIONS**: none.
>
> **VERSION COUPLING**: unchanged from v1.16.2 — this release does NOT change
> the agent binary. Deployments jumping from ≤ v1.16.1 must still deploy
> NetVisor and capture agents together (v1.16.0 arm → release protocol).

### Added

- **Per-host mission stop (#32)**: `POST /api/capture/missions/{id}/stop/{agent_cn}`
  stops ONE host's task (owner-checked; honest 409 on an already-terminal
  task; per-task audit; reconnect re-delivery; mission finalizes when the
  last task confirms) with per-host stop buttons in the mission task rows —
  the big STOP ALL is unchanged.
- **Agent manifest view in the UI (#52)** — deliberately **read-only**
  (security decision): the modal shows the stored manifest or an empty
  state plus a server-managed note; manifest updates remain a manual
  server-side API step (`PUT /api/capture/agents/{cn}/manifest`).

### Changed

- **Capture page UX**: Start mission and STOP ALL sit together at the top
  (start submits the composer with the same field validation; missing
  capture name / host selection is highlighted in red instead of silently
  blocking); the mission detail view shows only the live graph and the
  per-host task rows while the mission is live — the status card (session
  link, compose-new, timestamps) returns when the mission is terminal.

## v1.16.3 — 2026-12-16

> **DATABASE MIGRATIONS**: none.
>
> **VERSION COUPLING**: unchanged from v1.16.2 — this release does NOT change
> the agent binary. Deployments jumping from ≤ v1.16.1 must still deploy
> NetVisor and capture agents together (v1.16.0 arm → release protocol).
>
> **RELEASE STATUS**: test and CI infrastructure only — no application
> behavior changes.

### Changed

- **Packet-engine parity harness (#42)**: a 46-case parity matrix runs BOTH
  packet engines (tshark + scapy) through the production dispatcher over the
  same synthetic capture (ARP, TCP SYN/ACK/FIN/RST streams, DNS, UDP, TLS)
  and asserts identical totals and row identity; the release gate now
  installs tshark so parity tests actually execute in CI (they previously
  silently skipped). Known intentional engine differences are documented in
  the harness; the `protocol=https` filter divergence is tracked separately
  (#82).
- **Test-suite runtime audit (#38)**: wall-clock sleeps in the dialer and
  probe tests replaced with event-driven sync; the two timing-sensitive
  tests (ping cadence, concurrent same-seq chunk race) are now
  deterministic; 45 new fixture-free tests (wsgi bridge, tshark error
  branches, topology build semantics, synthetic parser paths); coverage
  tooling wired (opt-in) and measured at 87%. Suite is faster despite 45
  more tests.

## v1.16.2 — 2026-12-15

> **DATABASE MIGRATIONS**: none.
>
> **VERSION COUPLING**: deploy NetVisor and capture agents together. The
> v1.16.0 arm → release protocol still requires matching versions.
>
> **RELEASE STATUS**: the v1.16.1 tag failed its CI test gate before build or
> deployment. v1.16.2 includes the same fixes plus test isolation for that gate.

### Fixed

- **Session deletion authorization (#5)**: deleting a session now requires
  ownership; the frontend sends credentials with session API requests.
- **Agent chunk buffering (#76)**: the default and Ansible buffer now match
  the 5 MiB chunk cap. Before upgrading an agent with an explicit smaller
  buffer, set `buffer_bytes` to at least `chunk_max_bytes`. The agent rejects
  incompatible settings at startup.
- **Capture heartbeat (#75)**: a heartbeat tick no longer interrupts a
  frame that NetVisor is still receiving.
- **Release gate test isolation (#38)**: mission API tests no longer start a
  background dialer against fake agents, and each xdist worker has separate
  capture CA files matching its encryption key.

## v1.16.0 — 2026-12-14

> **DATABASE MIGRATIONS**: none beyond v1.14.0.
>
> **VERSION COUPLING**: this release changes the capture mission flow
> (arm → release). NetVisor and the capture agents must be deployed
> TOGETHER — the new agent prepares on accept and waits for the release
> frame; the new NV always sends it. Older agents paired with this NV
> (or vice versa) will not complete missions.

> Wave 2 of the multi-host live-capture campaign (GitHub parent #8):
> synchronized start, the finalize memory fix, and capture self-traffic
> exclusion. Every fix landed through the two-axis review gate.

### Added

- **Two-phase synchronized mission start (#16)**: a multi-host mission
  now ARMS first — every selected agent accepts and prepares its capture
  — and when all have armed (or the 60 s arm timeout fires), NetVisor
  sends the new `MISSION_RELEASE` frame and all hosts start capturing
  together. The "simultaneous snapshot of the whole tenant" is no longer
  defeated by dial/backoff stagger. Partial arm: the armed hosts release
  and stragglers fail with a distinct `did not arm within {N}s` detail
  (no more misleading "mission unknown to this agent"); zero armed fails
  the whole mission. Refusals settle the arm phase immediately so healthy
  hosts are never delayed by a host that can never arm. One arm phase per
  mission lifetime, enforced (a post-release re-dispatch can never re-arm
  a timer that would fail live captures). The release frame is
  mTLS-authenticated but not ed25519-signed — the signed offer already
  authorized window/limits; the release only chooses the start moment.
- **Pre-flight hard block at mission create (#16)**: every task's agent
  must be `online` at create time; otherwise the API returns a per-host
  reason list (`[{agent_cn, reason}]`) that the UI renders as a panel —
  no more queued-to-offline tasks ending in confusing failures.
- **N-host caps (#29)**: `capture_max_hosts_per_mission` (default 10)
  enforced at create; per-task `max_bytes` is now mission-budget-aware —
  `min(capture_max_mission_bytes, capture_max_mission_bytes_total /
  host_count)` with `capture_max_mission_bytes_total` default 300 MiB —
  so an 11-host mission can no longer commit to 11 × 100 MB. `/api/config`
  serves `maxMissionDurationSec`, `maxHostsPerMission`,
  `maxMissionBytes` and the UI consumes them (no more hardcoded 900 s).
- **Armed-state UI (#28)**: the mission view labels the arm phase
  ("Armed / awaiting start"), renders per-host pre-flight failure
  reasons, and shows arm-timeout notes in task details.

### Changed

- **Agent capture self-traffic exclusion (#18)**: the agent no longer
  captures its own NV transport (both directions on its listen port) —
  including for capture-everything missions. Previously the chunk stream
  fed back into the capture (18 KB → 244 KB chunks in 30 s; a DB host
  hit the 5 MB chunk cap in seconds). Enforced at BOTH capture layers
  (kernel BPF + userspace matcher); the signed mission payload is
  unchanged; the agent's config now rejects `listen_addr` values whose
  port the agent cannot identify (`:0`, service-name ports like
  `:http`), which would silently disable the exclusion and make the
  agent undialable.
- **Logging behavior on container/shared-host deployments** (carried
  from v1.15.0's stdout change): `NETVISOR_LOG_STDOUT=false` remains the
  documented escape hatch for shared hosting.

### Fixed

- **Finalize memory (#17)**: mission finalize no longer loads the merged
  pcap and the full parsed packet list into RAM (peak went from ≥ 200% of
  capture size to ~13%) — the root cause of the 11-host OOM crash loop.
  Merge (mergecap or a streaming scapy fallback), hashing, blob storage
  and the topology fold are all streaming; the boot retry-finalize path
  uses the same pipeline.

## v1.15.0 — 2026-12-13

> **DATABASE MIGRATIONS**: none beyond v1.14.0.

> Multi-host live-capture reliability release — fixes the failure modes
> found by the 11-agent corporate PoC (2026-12-10). GitHub parent issue
> #8; every fix landed through the two-axis review gate.

### Fixed

- **Multi-host mission offer race (#9)**: `_pending_offers()` required the
  mission aggregate to still be `pending`; the first agent to accept
  flipped it to `running`, stranding every other host's task forever
  (field evidence: an 11-task mission dispatched exactly 1). Pending
  tasks are now offered while the mission is `running` as well; terminal
  aggregates stay excluded.
- **Mission settlement race (#19)**: the four dialer frame handlers ran
  concurrently and settled the mission aggregate from non-repeatable
  reads — two simultaneous stop confirmations could leave the mission
  non-terminal with every task terminal (never finalized). Handlers are
  now serialized under a mission-state lock, and the unsent-offer revert
  is race-safe against accepts (audit-row delivery check + re-settle).
- **Orphan sweep blind spot (#20)**: a mission whose aggregate was
  non-terminal while all tasks read terminal was invisible to the sweep
  and the finalize-retry scan. The sweep now heals such missions
  (settle + finalize via the shared retry path, WARNING + live-feed
  publish); fresh `pending` missions are explicitly untouched.
- **Stop no-op (#21)**: `stop_mission` returned 200 and changed nothing
  when the mission was active but every task was already terminal. Stop
  now force-settles the stranded aggregate and runs the shared finalize
  tail (the response carries the post-finalize `session_id`); a second
  stop returns the honest 409.
- **Busy-refusal offline flip (#22)**: a mission dial refused with the
  agent's `code=busy` error frame no longer flips the agent `offline` —
  liveness is proven by the answer; the retry backoff is unchanged.
- **Probe/mission connection conflict (#23)**: the 30 s liveness probe no
  longer probes agents a mission dial must reach (dispatchable pending
  offers, in addition to the pre-existing live-connection exclusion);
  the sweep itself re-kicks the dispatch for connectionless agents with
  stranded pending offers — post-restart recovery for offers whose
  creation-time notify is long gone.
- **Unknown-agent deadlock (#15)**: agents in status `unknown` (CSR
  issued, never connected) could never become `online` without manual DB
  surgery. They now join the probe sweep; a failed probe keeps them
  `unknown` (not-yet-installed is never mislabeled as down), a valid
  hello flips them `online` within one sweep.

### Added

- **Manifest approval API (#14)**: `PUT /api/capture/agents/{cn}/manifest`
  (authenticated; any logged-in user — deliberate PoC semantics).
  `approved_manifest` is what mission validation checks, but nothing
  wrote it — every fresh agent needed a manual DB edit. Ports are
  validated as JSON ints (1–65535, sorted/deduped) matching the exact
  comparison semantics of mission validation; `allow_unfiltered_capture`
  is never grantable via the API; a `manifest_approved` audit row records
  the approver.
- **Container logging (#12)**: the console handler is unconditional —
  `kubectl logs` now carries all application log lines (the old
  `isatty()` gate silenced containers). `NETVISOR_LOG_STDOUT=false` is
  the documented escape hatch for shared hosting (Passenger pipes stdout
  into the web-server error log; required there since this release —
  see the shared-hosting deploy guide). A `netvisor-logs` PVC (1Gi)
  mounted at `/app/logs` preserves log evidence across restarts.

### Changed

- **Ansible agent role deployability (#13, #24–#27)**: the systemd unit
  ships inside the role (`files/` — with an end-of-line-comment fix that
  would have made the unit fail to activate); the CSR is read back from
  the managed host (`slurp` + become — the old `lookup('file', ...)`
  ran on the Ansible controller and could never see it); the invalid
  `openssl_csr config:` parameter is dropped and `subject_alt_name`
  added to the module path; the README documents that the capture CA is
  created lazily on first use (not at boot) and where its material lands.

## v1.14.7 — 2026-12-08 (dev, unreleased)

> **DATABASE MIGRATIONS**: none beyond v1.14.0.

### Added

- **Periodic agent liveness probe for capture agents** (every 30 s,
  `NETVISOR_CAPTURE_AGENT_PROBE_INTERVAL_SEC`, <= 0 disables): agents hold
  no NV connection while idle (no active mission tasks), which left them
  showing "offline" in the agents list forever until the next mission. Each
  sweep dials ONE mTLS connection to every registered agent without a live
  connection, validates the handshake exactly like a real dial (capture CA
  trust + NV client cert, peer CN check, hello/protocol rules) and closes
  it: a valid hello marks the agent online (and refreshes its capability
  sheet), any failure marks it offline. Agents with a live mission
  connection are never probed (their connection handler owns the status),
  and a probe never dispatches or claims pending offers. Agents in status
  "unknown" (CSR issued but not yet installed / never connected) are
  excluded from probing, so "not yet deployed" is never misrepresented as
  "down"; they join the probe automatically once their first real
  connection marks them online. The dialer (and with it the probe) now
  starts at application startup instead of lazily on the first mission —
  after a fresh boot with no missions, idle agents get a truthful status
  immediately.

## v1.14.6 — 2026-12-07

> ⚠️ **DATABASE MIGRATIONS**: ONE new migration
> (`e6f7a8b9c0d1` — capture mission tasks gain `stopped_by_user`,
> server-defaulted; auto-runs at startup).

### Fixed

- **A user-initiated capture stop now ends the mission "completed"**
  (a finished capture), not "stopped" — "stopped" remains only for
  abnormal agent-side terminations. Historical missions keep their
  recorded state (the new flag is server-defaulted).
- **The finalized session's actual name is served on the mission**
  (`session_filename`, date-dedupe suffix included) — the UI shows the
  final capture name without an extra lookup.
- Test-suite race fix (finalize runs on a worker thread — the test now
  polls).

## v1.14.5 — 2026-12-07

> ⚠️ **DATABASE MIGRATIONS**: none beyond v1.14.0.

### Changed

- **Live capture, round 2** (user feedback):
  - "My Sessions" reachable from the Live Capture header
  - the mandatory text field is now the **capture name** (was "reason");
    same-name captures get the date appended to the session name —
    "Name (07.12.2026)", full timestamp on a second collision (per
    owner; other owners unaffected)
  - **one capture at a time** — starting a new capture is blocked while
    any of the user's missions is non-terminal (amber hint above the
    composer; fields stay editable)
  - stop buttons are text-only (icons removed)

## v1.14.4 — 2026-12-07

> ⚠️ **DATABASE MIGRATIONS**: none beyond v1.14.0.

### Changed

- **Live Capture flow polish** (user feedback round):
  - the Live Capture entry is ALWAYS present in the profile menu (also
    while already on the Capture page)
  - a finished mission shows a prominent "Browse captured traffic"
    button — the resulting session opens in one click
  - a "New mission" button in the mission detail + the composer stays
    visible alongside finished missions
  - stop buttons unified (the grey placeholder box on finished missions
    is gone)

## v1.14.3 — 2026-12-07

> ⚠️ **DATABASE MIGRATIONS**: none beyond v1.14.0.
> **AGENT UPDATE REQUIRED**: this backend sends `interfaces: null` for
> missions without an explicit interface selection — agents older than
> v1.14.3 refuse such missions. Update agents to the v1.14.3 binary
> (first, before this backend).

### Changed

- **Capture selection semantics: empty selection = capture everything**
  (user decision, approved deviation from the frozen design) — the
  "capture everything" checkbox is gone:
  - leaving both dropdowns empty captures EVERYTHING on all approved
    interfaces
  - selecting only ports filters to those ports on all approved
    interfaces; selecting only interfaces captures all traffic on them
  - the agent resolves empty interface selections from its allowlist
    manifest (`approved_interfaces`) instead of refusing
  - deployments whose manifest sets `allow_unfiltered_capture: false`
    keep the refusal for empty port filters

## v1.14.2 — 2026-12-07

> ⚠️ **DATABASE MIGRATIONS**: none beyond v1.14.0.

### Fixed

- **Mission stop reliability** — a mission stop could hang for up to
  ~70 s (blocking capture read woke only on the next packet; on a quiet
  filtered interface that meant the STOP click appeared ignored) and an
  agent restarted mid-mission answered `mission_stop` with silence,
  leaving the task stuck `stopping` and holding a per-agent concurrency
  slot (further missions rejected with 409). Now: the agent answers
  unknown-mission stops with a `mission_status(failed)` frame; the
  capture socket got a 500 ms read tick (stop latency measured 2 s);
  the orphan sweep no longer depends on agent connectivity — missions
  past their capture window and unconfirmed stops are swept even while
  the agent is online.
- **Deployment hardening** — committed binary artifacts removed from the
  release history hygiene (`netvisor-agent/bin/` now gitignored).

### Changed

- **Capture page selection** — interfaces and ports are chosen with
  multi-select dropdowns (checkbox rows, per-element removal, per-host
  clear-all); unapproved ports/interfaces render disabled with an
  "(not approved)" suffix.

## v1.14.1 — 2026-12-05

> ⚠️ **DATABASE MIGRATIONS**: none beyond v1.14.0 — the four capture
> migrations (`b8c9d0e1f2a3`, `c9d0e1f2a3b4`, `d0e1f2a3b4c5`, `d4e5f6a7b8c9`)
> shipped with v1.14.0 and auto-run at startup.

### Fixed

- **Login modal blank (black) screen on deployments WITHOUT Google OAuth** —
  the login view rendered the Google button unconditionally while the OAuth
  provider mounts only when `/api/config` serves a client ID; any fresh
  self-hosted/Docker/K8s deployment without `NETVISOR_GOOGLE_CLIENT_ID`
  crashed the login view. The Google button now renders only when the
  deployment actually configures it.
- **Capture port filters captured nothing** — the agent's classic-BPF
  builder encoded the unconditional jump (`BPF_JA`) skip distance in
  jt/jf, which the kernel ignores for JA: every mission with a port
  filter rejected ALL IPv4 traffic while IPv6 multicast passed (inverted
  accept/reject). JA now carries the distance in K. Regression guard: an
  in-test classic-BPF interpreter executes compiled programs over
  synthetic frames (v4/v6/TCP/UDP/ARP) — this bug class can no longer
  ship. Found and verified live on a real agent deployment.
- **Agent systemd unit blocked the passive capability sheet** —
  `RestrictAddressFamilies` lacked `AF_NETLINK`, which Go's
  `net.Interfaces()` uses, so agents reported empty capability sheets.
- **Kubernetes: the SQLite database was not persistent** — the
  `netvisor-db` PVC was mounted at `/app/data/db`, a path the app never
  writes to (the DB lives at `/app/data/netvisor.db`), so cluster data
  was lost on every pod restart. The PVC now mounts at `/app/data`; a
  new `netvisor-capture-ca` PVC persists the capture CA material
  (losing it invalidates all agent certificates) and mission chunks
  ride the `netvisor-captures` volume via subPath.

### Changed

- **Capture page UX** — selected interfaces/ports render as removable
  chips (per-element trashcan) with a per-host clear-all trashcan,
  matching the filter-panel interaction language.

## v1.14.0 — 2026-12-05

> ⚠️ **DATABASE MIGRATIONS**: this release ships FOUR new Alembic migrations
> (`b8c9d0e1f2a3`, `c9d0e1f2a3b4`, `d0e1f2a3b4c5`, `d4e5f6a7b8c9` — capture
> agents, missions, mission tasks, chunks, finalize columns). They run
> automatically at startup (`NETVISOR_AUTO_MIGRATE`, v1.12.0). The new
> feature also writes `data/capture-ca/` and `data/capture-chunks/` —
> **on Kubernetes, make sure both paths are on a persistent volume** before
> upgrading, or a pod restart invalidates every issued agent certificate
> (the shipped `deploy/kubernetes/` manifests now do exactly that: a
> dedicated `netvisor-capture-ca` PVC for the CA material, and mission
> chunks under the existing `netvisor-captures` volume via subPath).

### Added

- **Live capture agents — the flagship end-to-end feature.** Trigger packet
  capture on remote servers from the NetVisor UI and watch the topology graph
  assemble itself live. Designed for environments where pcaps must never leave
  the network (passive-only invariant; NetVisor is the sole initiator of every
  connection):
  - **Capture agent** (`netvisor-agent/`, Go, stdlib-only — zero third-party
    dependencies, readable trust story): AF_PACKET capture with structured
    filters (kernel cBPF + userspace double-check), gzipped classic-pcap
    chunks (5 s / 5 MB rotation), 2 MB rolling buffer with ack-then-delete,
    mTLS TLS 1.3 listener (per-host certificate, CN = host identity),
    ed25519 signed-mission verification, allowlist enforcement, mission-
    scoped keepalive watchdog (3 missed pings → self-stop + orphan),
    panic-file killswitch, dual audit (JSONL + host syslog). Hardened
    systemd unit + reference Ansible role. Wire contract:
    `netvisor-agent/docs/PROTOCOL.md`.
  - **Mission service** (backend): capture CA (external via config or
    auto-generated ECDSA P-256), NV mission signing (canonical-JSON ed25519,
    byte-pinned against the agent's test vectors), agent registry with
    capability sheets, CSR endpoint (deploy-token protected), owner-scoped
    mission API (mandatory reason auto-filled from the JWT, per-deployment
    limits, 6-state machine), outbound mTLS dialer with fixed-interval
    keepalive, chunk ingest (persist-then-ack, idempotent re-acks, strict
    per-agent sequence ordering), incremental topology → **ONE merged
    growing graph** streamed over SSE
    (`GET /api/capture/missions/{id}/stream`), finalization into a **standard
    NetVisor session** (full existing tooling applies: packet table, filters,
    AI), counter reconciliation, orphan sweep, retention, append-only audit
    of every transition.
  - **Capture UI**: Live Capture page (agent list with capability sheets,
    click-path picking of interfaces and approved ports, capture-everything
    toggle gated by the host's allowlist manifest, mandatory reason, duration
    dropdown capped at 15 min), own-missions list with explicit
    running/completed/stopped/orphaned/failed states, STOP ALL + per-mission
    stop, live mission view with the merged growing graph over SSE and a
    one-click handoff to the finished session.
  - New config: `NETVISOR_CAPTURE_*` (CA paths, signing keys, deploy token,
    duration/bytes/retention/concurrency limits, chunk cadence, heartbeat,
    orphan threshold, SSE keepalive, chunks dir). See
    `.opencode/knowledge/contract/api-contract.md` → "Live capture" for the
    full API surface.
- **`GET /api/capture/agents`** — browser-facing registry list (JWT-only):
  agents with capability sheets, allowlist manifests, and online state.
- **Capture PKI private keys encrypted at rest** — the auto-generated
  capture CA key and NV mission-signing key are stored as Fernet tokens
  under the SAME `NETVISOR_ENCRYPTION_KEY` that already protects stored
  personal AI keys (no new secret to manage). A stolen volume snapshot
  without the env var is useless. Plaintext legacy keys keep loading
  (mixed mode); a wrong KEK fails loudly and never regenerates over an
  existing CA. Public certificates remain plaintext.

### Fixed

- **Concurrent chunk delivery race resolved deterministically** — two
  racing deliveries of the same `(mission, agent, seq)` on Windows
  crashed with PermissionError instead of resolving as a duplicate
  re-ack; the loser now re-queries and confirms the winner's row
  (first-stored-wins preserved), so a retrying agent gets its ack
  instead of a silent no-ack loop. Linux behavior unchanged.

### Notes

- **Per-host stop granularity**: stops are per-mission (a mission spans all
  selected hosts); task-level stop is a planned follow-up.
- **Live-graph aggregation** is computed incrementally in parallel to the
  session `build_topology` path; equality is guarded by end-to-end parity
  tests, and a shared implementation core is a planned refactor.

## v1.13.1 — 2026-11-29

### Added

- **Kubernetes deployment manifests** — `deploy/kubernetes/`: a dedicated `netvisor` namespace, Secret (JWT + optional keys), split PVCs (`netvisor-db` 1 Gi / `netvisor-captures` 5 Gi), a single-replica Deployment (SQLite is single-writer; `Recreate` strategy; health probes; auto-migrations on boot), Service and Ingress — alongside Docker Compose as the second first-class self-hosting path. README gains a "Deploy with Kubernetes" section.

### Changed

- **Demo analytics delivery hardened (ops)** — the GA4 Measurement ID now reaches the demo deployment through the release pipeline itself: the deploy job uploads a one-line env fragment from the `GA4_MEASUREMENT_ID` GitHub secret, and the backend loads it as an optional layer over its own `.env`. The value still never appears in the repo, the release artifacts, or the Docker image, and self-hosted/Docker deployments (which get no fragment) remain zero-trace. Operators opt in by creating the secret; no secret → analytics stays off.

## v1.13.0 — 2026-11-27

### Added

- **Visitor analytics (demo deployment)** — the public demo now reports page views to Google Analytics 4:
  - Fully env-gated: `NETVISOR_GA4_MEASUREMENT_ID` set → gtag.js loads and reports; unset → **nothing loads at all** (no script tag, no request — self-hosted and Docker deployments are never tracked)
  - The Measurement ID is runtime configuration, never baked into the build — self-hosters cannot accidentally report to anyone else's property
  - No consent banner (site owner's choice); malformed/missing IDs are ignored defensively

## v1.12.0 — 2026-11-27

### Fixed

- **The app migrates its own database at startup** — every boot (Docker image, shared-hosting Passenger) runs pending migrations automatically, so a deploy can never again ship code the database isn't ready for (the 2026-11-27 prod outage class). Controlled by `NETVISOR_AUTO_MIGRATE` (default `true`); a failed migration is logged loudly — **"AUTO-MIGRATION FAILED"** with the manual remediation — and the app keeps serving. Migration failures never crash-loop the app.

## v1.11.0 — 2026-11-27

### Changed

- **Split-volume Docker storage** — `docker-compose.yml` now uses two independent named volumes: `netvisor-db` (SQLite) and `netvisor-captures` (uploaded PCAPs, content-addressed store, topology JSON). Replacing or recreating the container can never lose data, and either store survives independently. The image pre-creates the volume directories owned by the non-root user (older compose layouts: see the migration comment at the bottom of `docker-compose.yml` before upgrading)
- **README overhauled** — Docker is now the documented target deployment (with ports/exposure guidance and the demo linked at the top: https://netvisor.tomaszbyczek.pl); the feature documentation now covers every filtering mechanism with its semantics, the upload/session mechanics, and the AI assistant including its limitations

## v1.10.0 — 2026-11-27

### Added

- **Rename your sessions** — logged-in users can rename any of their sessions:
  - **My Sessions**: a pencil icon next to the filename opens an inline editor (Enter or click-away saves, Esc cancels)
  - **Graph view**: the session's name in the header is clickable and editable in place — the graph never re-lays-out on rename
  - Names are display labels only: dedup, source files and stored captures are untouched; the name shows up everywhere (session list, graph header, AI chat)
  - Anonymous (cookie) sessions cannot be renamed — renaming requires an account

### Fixed

- **Upload notices** — one aggregated *"N files are already on the platform"* message per add-batch (per-session Open links, never one message per file), and notices clear on every new add instead of stacking
- **Bundle limit reads below the file list** — a live "Bundle: {used} of {limit}" line under the list; the over-limit refusal message is anchored there too instead of floating above

## v1.9.0 — 2026-11-27

### Changed

- **Shared capture storage** (internal, invisible to users): uploaded and merged captures are now stored content-addressed (`SHA-256` of the capture combination) instead of one private file per session. Two accounts uploading the same files share the stored bytes transparently — nobody learns anything about anyone else's uploads — and a capture is removed from disk only when the last session referencing it is deleted or expires. Legacy sessions keep working exactly as before.

## v1.8.0 — 2026-11-27

### Added

- **Multi-PCAP upload** — drop several pcap/pcapng files on the main screen and upload them as one session:
  - Files are **merged into a single capture in chronological order** (by frame timestamp — the graph, packet list, TCP streams and search all see one true timeline), via mergecap where available and a pure-scapy fallback otherwise (identical behavior in tshark and scapy modes)
  - **Files are checked as you add them** — extension, magic bytes, per-file size and the running bundle total; invalid files turn red with the reason, and the Upload button shows the bundle ("Upload 3 files (12.4 MB)") and stays disabled until everything is valid
  - **Already-uploaded files are detected before upload** — each file is hashed locally (SHA-256) and checked against your own sessions; a file you already provisioned is removed from the list with an "already on the platform" notice and an Open-session link
  - **Naming** — the session label is auto-generated from the file names (`capture1 + capture2 (+3)`); logged-in users can rename individual files (the renames persist as the session's source files) and override the label; anonymous users get the auto-label
  - Re-uploading the same set of files in any order returns the existing session (order-insensitive dedup), and a duplicated file within one batch is rejected naming the file

### Changed

- **Anonymous sessions now expire after 24 hours** (previously 7 days) — hardcoded, logged-in users' sessions never expire; existing anonymous sessions age out on their original schedule
- **Bundle limit** — multi-file uploads are capped at 15 MB total by default, configurable via `NETVISOR_MAX_BUNDLE_BYTES` (per-file limit unchanged via `NETVISOR_MAX_UPLOAD_BYTES`)

## v1.7.0 — 2026-11-23

### Added

- **TCP flag filters** — a new **TCP flags** chip row in the filter panel: ACK, PSH, RST, FIN, SYN
  - Selecting several flags matches packets with **all** of them (ACK + PSH = data-carrying acknowledgements) — identical behavior in tshark and scapy modes
  - Flag filters participate in graph pruning like every other filter
  - Click a flag token in a packet's dissection **Flags** line to apply it to the panel
  - The **Port scans (SYN)** and **Rejected (RST)** quick filters now drive these chips (same mechanism, one-click presets)
- **AI applies are clean slates** — when the AI assistant applies filter suggestions that don't include a search term, the previous search is cleared automatically (no more manually emptying the searchbar)

## v1.6.0 — 2026-11-23

### Changed

- **Stream focus: Follow TCP Stream now shows you where you are** — clicking Follow TCP Stream on a packet marks the flow **yellow on the graph** (node border + directed edge color, uniform sizes), the camera glides to the flow's source, and the packet panel switches to the stream-filtered packet list automatically
- **The graph no longer collapses when following a stream** — all nodes and edges stay visible; the yellow marker points out the flow instead (regular packet filters still prune the graph exactly as before)
- **Uniform edge sizes with Weights on** — edge lines and arrows no longer change size with traffic; the heat colors (gray → blue → amber) and packet-count labels carry the weight reading
- **One cancel path** — the stream focus is cleared (marker removed + full packet list restored) only from the Filters tab's new amber "Stream focus" row; the graph and packet-list banner buttons are gone, and the Follow button's active state is a passive badge

## v1.5.0 — 2026-11-23

### Added

- **Packet search that actually finds things** — the searchbar now searches far beyond the packet info column:
  - One search matches packet **info**, **IP addresses** (both sides), **ports** (both sides), **protocol**, plus **payload text** and **hex bytes** of the frame — pasted hex like `d0 6a 9b` hits too
  - **Live apply**: results update ~400 ms after you stop typing (no more typing into a field that looks dead); ✕ clears the applied search immediately
  - A hint under the input lists exactly which fields are searched — served by the backend, so it stays honest per engine (tshark / scapy)
  - Zero matches now say so explicitly instead of a silent blank table
- **Richer packet info in scapy mode** — info strings now include DNS query names, TLS ClientHello server names (SNI), HTTP request lines + Host headers and ICMP type text (Wireshark-style summaries) — so realistic searches like "google" or "http" actually hit in the packet table

## v1.4.0 — 2026-11-17

### Added

- **Smarter device classification** — far fewer mystery "?" hosts:
  - Device vendors now identified from the full 50,000-entry manufacturer database (was a small hand-curated list) — laptops, phones, TVs and NAS boxes light up as clients/servers instead of unknowns
  - Operating-system and behavior hints (TTL patterns, port-spread analysis) sharpen client-vs-server calls
  - **ARP-only hosts** (addresses that only ever appeared as an ARP "who has?" target — no traffic of their own) get their own dedicated pink icon instead of a misleading gray "?", matching the pink ARP protocol chip — and the existing ARP protocol filter sweeps them off the graph
- Legend and details panel cover the new host type

## v1.3.0 — 2026-11-17

### Added

- **Starfield atmosphere** — a subtle, animated star background across the app:
  clearly visible on the upload screen, fading to near-invisible once a capture
  is loaded so the graph keeps the spotlight; stars drift slowly in three
  parallax layers and twinkle gently; theme-adaptive palette (white/pale-blue
  on dark, faint indigo/violet on light); pauses when the tab is hidden,
  freezes to a static frame when the OS prefers reduced motion
- **Filename in the header** — the graph view header now shows the loaded
  capture's filename (wraps to two lines when long) instead of an opaque
  session UUID; the filename also ships in the topology API response

### Changed

- The upload screen's ambient glow is much subtler — depth cue, not a light show

## v1.2.7 — 2026-11-17

### Added

- **Timeline filtering** — filter packets and graph by capture time:
  - New **Time** section in the filter panel with three modes: **From** (everything from a moment on), **To** (everything up to a moment), **Around** (a moment ± N seconds, default 5)
  - Click the **Arrival Time** in a packet's dissection → choose *From here / To here / ± N around* — it pre-fills the panel, Apply commits
  - Clock-time inputs handle captures that cross midnight (From 23:59 → To 00:01 means the next day)
  - Works identically with the tshark and scapy engines, and the AI assistant understands time requests like *"show me HTTPS traffic around 13:00"* as a one-click filter proposal

### Fixed

- The engine-mode badge (Scapy/tshark) in the packet table works again — the frontend was calling a non-existent endpoint path (`/sessions/status/tshark` → `/sessions/{id}/tshark-status`)

### Changed

- The AI panel's hide button is now a **right-pointing chevron** instead of an
  X — it reads as "collapse to the right" rather than "close and lose the chat"
  (tooltip unchanged: the chat is always saved and reopening restores it)

## v1.2.6 — 2026-11-17

### Added

- **AI insights** — the assistant now *shows* what it talks about and *proposes* filters:
  - **Graph highlight** — hosts and connections an answer talks about light up on the graph in green; the highlight is replaced by the next answer and can be cleared from the filter panel
  - **Filter intents** — answers can carry a one-click **Apply** card that fills the filter panel (IP, port, protocols, scope, search…) — you always confirm before anything is applied, and if the AI proposes something the capture can't express, the card says exactly what was dropped
  - Answers render as clean prose; the machine-readable part never shows as raw JSON

## v1.2.5 — 2026-11-16

### Changed

- Default upload size limit raised from **5 MB to 15 MB** for fresh
  installs and the Docker image; existing deployments keep whatever they
  configured (override anytime with `NETVISOR_MAX_UPLOAD_BYTES`)

## v1.2.4 — 2026-11-15

### Added

- Official Docker image **`tbyczek/netvisor`** — published automatically
  to DockerHub on every release (tagged with the release version +
  `latest`, amd64). Run the whole app with one command: backend, tshark
  dissection and frontend in a single container — see README "Run with
  Docker" (compose file included)
- App version served by `GET /api/config` — the running build is now
  identifiable from the outside (used by the release smoke checks)

### Notes

- The release pipeline now also runs pytest as a quality gate
- No database migrations in this release

## v1.2.3 — 2026-11-14

### Fixed

- Provider rate-limit errors (HTTP 429) now reach the browser as 429 with
  the provider's actual reason (e.g. OpenRouter's "free-model cap
  reached") instead of a generic 502 "Provider rate limit reached" —
  a provider-quota problem is no longer indistinguishable from an app
  bug. Falls back to the generic text when the provider's body is not
  parseable. The app-level enterprise rate limit (with its Retry-After
  countdown) is unchanged

### Added

- httpx >= 0.27.0 is now a declared dependency — the AI adapters import
  it, but the requirement was missing from released builds ≤ v1.2.2
  (fresh installs failed at the AI endpoints until httpx was installed
  manually)

## v1.2.2 — 2026-11-13

### Fixed

- data/encryption.key fallback now works end-to-end: the encryption-key
  availability check (AI config endpoint, personal-key gate) previously
  still reported "not configured" when the env var was empty — even with
  a valid key file in place. The gate now resolves the key the same way
  encryption does (env var first, then the key file), so personal AI
  keys can be saved and used with the file-only setup
- An invalid env value still reports "set but invalid" and never
  silently falls back to the key file

## v1.2.1 — 2026-11-13

### Fixed

- Personal AI keys: NETVISOR_ENCRYPTION_KEY is now normalized
  (whitespace stripped, missing '=' padding restored) and validated at
  startup — panels that trim env values no longer break key storage;
  an invalid key reports "invalid" instead of "not configured"
- New fallback: when the env var is empty, the encryption key is read
  from data/encryption.key (create the file via the hosting File
  Manager with the Fernet key as its content) — bypasses panel env
  passing entirely

## v1.2.0 — 2026-11-13

### Added

- AI Assistant — chat about the loaded capture:
  - Personal BYO key (OpenRouter / any OpenAI-compatible / Anthropic),
    encrypted server-side storage, survives logout
  - Enterprise key via env for all logged-in users
    (NETVISOR_LLM_*), with per-user 15-min rate limit (0 = unlimited)
    and admin kill-switch
  - Context builder: session summary + question-aware focus
    (selected node / followed stream) + protocol-spanning packet sample
  - Answers as markdown with a context chip showing exactly what was sent
- Multi-chat: "New chat" starts fresh conversations; old ones are archived
  server-side — exportable as .md and deletable from the AI Settings page
  (per-chat stats: messages + tokens), never reopenable in the panel
- AI Settings page: URL + key → provider auto-resolved → model dropdown
  fed by the provider; tabbed Usage / Chat history with pagination
- ✨ AI button in the header; AI Settings in the profile dropdown
- Graph zoom controls repositioned bottom-left — always visible when
  right panels are open

### Notes

- Requires two new database tables — run `alembic upgrade head` during
  the deploy (before the panel restart)
- AI features are opt-in: without a configured key nothing is exposed
- Full env reference in README (NETVISOR_LLM_* + NETVISOR_ENCRYPTION_KEY)

## v1.1.2 — 2026-11-12

### Added

- `/auth.md` — agent authentication metadata following the auth.md
  convention: current capabilities stated honestly (cookie sessions, no
  programmatic registration yet) plus the planned auth.md protocol profile
- `/.well-known/api-catalog` — RFC 9727 API catalog (OpenAPI spec,
  Swagger UI, health endpoint) for automated API discovery
- `Content-Signal` preferences in robots.txt — public pages explicitly
  open to AI training, search, and live AI input
- llms.txt: auth.md pointer; repo links updated to the renamed public
  repository (Byku98/Netvisor)

## v1.1.1 — 2026-11-12

### Added

- Agent-readiness basics: robots.txt explicitly welcoming AI crawlers
  (API path excluded), llms.txt machine-readable overview for agents,
  sitemap.xml, and a markdown about page with local-run instructions
- Homepage SEO metadata (description + Open Graph tags) and corrected
  page language attribute (pl → en)

## v1.1.0 — 2026-11-11

### Added

- New "Web browsing" quick filter — DNS + HTTP + TLS/HTTPS in one click
  (label adapts to the packet engine: scapy shows HTTPS, tshark shows TLS)

### Fixed

- Quick Filters are now visible when a capture is loaded — they previously
  rendered only on the pre-upload screen and vanished exactly when needed
- Global "Clear All" now also clears the Rejected (RST) filter
- Corrupt PCAP uploads return the clean 400 error on Windows as well
  (a leaked file handle masked it with a 500)

### Changed

- Quick Filters section sits at the bottom of the filter panel and has its
  own trashcan clearing preset-applied filters
- Active presets show their concrete filter expression
  (e.g. "Applied filter: tcp.flags.reset == 1")
- Presets that can't match the loaded capture are greyed out with a reason
- README: full NETVISOR_* configuration reference; corrected stale .env examples

## v1.0.2 — 2026-11-11

### Fixed

- GitHub Release page body now comes from the approved CHANGELOG.md entry
  for the tag (was: auto-generated commit list)

### Tooling / docs

- /release command: changelog approval gate — draft is shown and must be
  approved before anything is tagged
- Docker/Helm deployment (images, helm values for in-house hosting) moved
  to the low-priority backlog
- README upkeep added to the per-release checklist

## v1.0.1 — 2026-11-11

### Fixed

- Smoke test no longer races the manual Passenger restart: /api/config is
  polled up to 10 minutes (429-aware, respects Retry-After) until the new
  backend is confirmed live

### Notes

- First fully green pipeline run (gates → build → release → deploy → smoke)
- No app code changes; deploy verified live on prod

## v1.0.0 — 2026-11-11

### First official release

App (live at netvisor.tomaszbyczek.pl):

- Wireshark-grade left-panel filters: apply-mode drafting, octet IP matching
  (bare `192` matches x.x.x.192 too), protocol include/exclude chips,
  quick filters, click-to-filter in details panels
- Traffic-weighted graph view (edge heat colors + packet counts), Force/Dagre
  layouts with collision resolution, smooth cursor-anchored zoom
- Packet drill-down: table, dissection tree, hex dump, follow TCP stream —
  scapy engine fallback for hosts without tshark
- Device classification (router/switch/server/firewall/client), EN/PL i18n,
  Google OAuth + anonymous cookie sessions, session dedup
- Dynamic upload limit (backend-configured, shown in the UI)

Release engineering:

- Tag-triggered pipeline: ruff+tsc gates → build:prod → GitHub Release →
  FTP deploy → restart-aware smoke test
- Known issue: FTP deploy uses plain FTP (FTPS data channel resets from CI
  runners) — revisit SFTP
