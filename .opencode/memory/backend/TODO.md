# TODO — Backend

Prioritized task list for NetVisor Backend.

> Priorities use a 1–3 scale: **1 = now**, **2 = next**, **3 = later/deferred**.
> Historical P0–P12 numbering is kept in parentheses for cross-reference with
> session logs and commits.
>
> **Current work order (RESHUFFLED 2026-11-11 — AI promoted to #1 by user;
> UPDATED 2026-11-13 — AI slice 1 merged, v1.2.0 + v1.2.1 + v1.2.2
> released; UPDATED 2026-11-14 — v1.2.3 released, release remainders
> closed; UPDATED 2026-11-14 — Docker image release PROMOTED to P1 by
> user — enterprise deployment requires it; UPDATED 2026-11-15 — v1.2.4
> released: Docker image ships per release (all 6 pipeline jobs green);
> Helm DROPPED by user decision (single-docker deployment, YAGNI);
> UPDATED 2026-11-17 — AI insights contract APPROVED + IMPLEMENTED on
> feat/ai-insights; UPDATED 2026-11-18 (git-reconstructed close) —
> insights MERGED (0ad26db) + RELEASED v1.2.6; timeline filtering
> shipped v1.2.7; host classification S1+S2 shipped v1.4.0; external
> DB tracked in issues #2–#4; NEW 2026-11-21 — packet search promoted to P1
> by user (searchbar "not working"); UPDATED 2026-11-27
> (git-reconstructed close) — multi-PCAP upload + shared capture store
> + session rename shipped v1.8.0–v1.11.0; RESOLVED same day: prod 500
> (unrun migration) fixed manually + AUTO-MIGRATIONS shipped v1.12.0
> (issue #7 closed) so this class of outage cannot recur; v1.13.0 GA4
> shipped — pending user deploy+verify; EVENING 2026-11-27
> (git-reconstructed close): K8s deployment manifests shipped (c3a5706,
> UNRELEASED — rides the next tag); UPDATED 2026-11-29 — GA4 CI delivery
> shipped v1.13.1 (re-run confirmation pending), smoke version gate added,
> pytest suite parallelized (xdist) — K8s manifests RIDE v1.13.1;
> UPDATED 2026-12-02 — LIVE CAPTURE AGENTS designed (5 grilling rounds,
> 22 decisions, spec FROZEN on main @ 26ae594) + `feat/capture-agent`
> cut — the flagship work order until all three capture branches ship):**
> 1. ~~P1 — AI insights~~ — ✅ DONE 2026-11-17/18: MERGED to main
>    (0ad26db) + RELEASED v1.2.6; issue #1 closed
> 2. **P1 — Packet search** — ✅ DONE 2026-11-23: shipped v1.5.0
> 2b. ~~**P1 — TCP flag filters**~~ — ✅ DONE 2026-11-23: merged
>    (39c7265 squash; branch tip af58af7) + shipped v1.7.0;
>    test_tcp_flag_filters.py +327 lines → 258 collected.
>    `flags` param on /packets + /packets/endpoints (ack/psh/rst/
>    fin/syn, AND semantics, 400 on unknown), tshark `tcp.flags.X == 1`
>    clauses + scapy flag-bit checks via shared `parse_flag_filter()`;
>    `synOnly`/`rstOnly` stay in the API for backward compat but
>    nothing new uses them. Full design: FE TODO "TCP flag filters"
> 2c. ~~**P1 — AI apply leaves stale search**~~ — ✅ FIXED FE-side
>    2026-11-23 (36f66c1 on main) — shipped v1.7.0
> 2d. ~~**P1 — Multi-PCAP upload**~~ — ✅ DONE 2026-11-27: shipped
>    v1.8.0–v1.13.0 (multi-pcap + shared store + rename + fixes +
>    auto-migrations v1.12.0 [issue #7 closed] + GA4 v1.13.0; design plan
>    `plans/2026-11-27-multi-pcap-upload-design.md`). Prod outage the
>    same day RESOLVED (manual `alembic stamp` + `upgrade head` — story
>    in the session log addendum)
> 2e. ~~**P1 — GA4 CI delivery**~~ — ✅ DONE 2026-11-29: shipped v1.13.1
>    (release re-run confirmation pending) — repo secret
>    GA4_MEASUREMENT_ID → release.yml uploads /backend/.env.ga4 fragment →
>    config.py env_file layering (".env", ".env.ga4"); smoke version gate
>    added. Diagnosis: panel env vars do NOT reach the Passenger process on
>    the prod host — /backend/.env is the real prod config surface.
> 3. **P1 — Docker image release per release + full env parametrization**
>    (see "Priority 1 — Container image release" below; supersedes the
>    demoted P3 Docker/Helm section; image-per-release core SHIPPED in
>    v1.2.4 2026-11-15; compose now exposes ALL `NETVISOR_*` vars
>    (2cd9948) — the env-audit itself still open, Helm dropped by user
>    decision 2026-11-15)
> 4. **P2 — External DB** — GitHub issues #2 (`NETVISOR_DB_URL`) →
>    #3/#4 (blocked by #2)
> 5. **P2 — Host classification remainder** — M1 hostname evidence +
>    M2 vendor/confidence tooltips (S1+S2+ARP-phantom DONE, v1.4.0)
> 6. **P2 — Tests**: pytest suite (534 on main, post-67192f6/v1.14.7,
>    2026-12-08; parallelized with pytest-xdist — ~51 s) + auth tests
> 7. **P2 — Packet engine parity harness** + retransmissions filter
> 8. **P3 — targets B/C, public demo**
> 9. **P1 — LIVE CAPTURE AGENTS** (NEW 2026-12-02 — this is the
>    announced "MAJOR new feature"; design APPROVED AND FROZEN: 5
>    grilling rounds, 22 settled decisions, user confirmed "perfect";
>    canonical spec = `.opencode/memory/backend/plans/2026-12-02-live-capture-design.md`
>    [main @ 26ae594] — implementation must NOT re-litigate
>    decisions). **UPDATE 2026-12-04: Branch 1 `feat/capture-agent`
>    SHIPPED — the Go agent is MERGED to main (squash 873bdff,
>    archive/feat/capture-agent), pre-merge review gate exercised
>    (spec review FAIL → all 14 findings fixed in ffd4cb0), zero
>    third-party deps, linux amd64+arm64 cross-compiles green.
>    Branch 2 `feat/capture-mission-service` — **✅ MERGED TO MAIN 2026-12-05
>    (squash `63c62fe`, pushed, archived)** — ALL 4 slices + review gate
>    (2026-12-04/05: slices landed
>    dc59d8d/d1f9e6f → 6bd192e → a5fd167 → ad7ce95 → d284eed → review
>    fixes 7f5b778; gates climbed 353→404→425→451→475→490→488 passed
>    [−2 dead-seam tests], ruff clean, every number an orchestrator
>    run; review gate Standards + Spec both PASS-WITH-NOTES, must-fix
>    fixed, one waiver). **Branch 3 SHIPPED 2026-12-07: 46de066 + UX
>    rounds; releases v1.14.2–v1.14.5 — 4 LIVE CLUSTER UPGRADS via MCP;
>    live deployment verified on the minipc (CSR flow, port-filter
>    missions → sessions, stop latency 2 s); critical live bugs fixed:
>    BPF JA-in-K, k8s DB persistence, OAuth-optional, AF_NETLINK,
>    stop reliability.** **UPDATE 2026-12-08: agent liveness probe
>    (30 s) SHIPPED — merged 67192f6, deployed + live-verified on the
>    minipc; idle agents now show truthful online/offline.**
>    **UPDATE 2026-12-13 — MULTI-HOST RELIABILITY CAMPAIGN opened
>    (GitHub parent #8, pinned; children #9–#29; milestone
>    "Wave 1 — multi-host hotfix image"):** validated corporate-POC
>    bug report (11 agents, 2026-12-10) — offer race #9, settlement
>    race + sweep blind spot + no-op stop #10 (granular: #19 #20 #21),
>    offline-flip + probe conflict #11 (granular: #22 #23), stdout
>    logs #12, ansible role #13 (granular: #24 #25 #26 #27),
>    manifest-approval API #14, unknown-agent path #15. Wave 2
>    ("Wave 2 — synchronized capture start"): two-phase start +
>    pre-flight #16 (granular: #28 #29), streaming finalize #17,
>    self-traffic exclusion #18. **HARD CONSTRAINT: the next image
>    must carry real fixes for #9 + #10 minimum before the corporate
>    side redeploys** (their in-container hotfix is disposable).
>    Roadmap mirrors: GitHub Project "NetVisor roadmap"
>    (users/Byku98/projects/1) with Area/Wave/Target fields +
>    milestones; upkeep rule now in AGENTS.md ("Upkeep on shipped
>    functionality"). Follow-ups in "Capture follow-ups" below.**
>    **UPDATE 2026-12-13 (evening) — WAVE 1 ALL MERGED + RELEASED
>    v1.15.0; WAVE 2 ALL MERGED LOCALLY (NOT pushed — user
>    instruction):** Wave 1 CLOSED #9, #10 (via #19 #20 #21), #12,
>    #13 (via #24–#27), #14, #15, #22, #23 (umbrella #11 left OPEN);
>    suite 549→588. v1.15.0 tagged → pipeline green → pack sent to
>    the minipc (netvisor-deploy-pack-all-2026-12-13-1711.zip +
>    -1901 re-send; image digest ea0bdfa7; cluster verified
>    /api/config = 1.15.0). Wave 2 CLOSED #17 (6f945ba streaming
>    finalize, OOM root cause — 89.1 MiB merged → 12.9% peak),
>    #18 (406742b agent self-traffic exclusion at both layers),
>    #16+#28+#29 (6fc19fb two-phase synchronized start: MISSION_RELEASE
>    0x16, ONE arm phase per mission, pre-flight hard block, caps).
>    Backend suite 615 ×2 green. **main @ 6fc19fb = 3 commits AHEAD
>    of origin/main — push HELD for user OK; next release = v1.16.0
>    + a new pack with the REBUILT agent binary** (agents
>    self-identify via the v1.16.0 tag). Follow-up issues filed:
>    #31 (log rotation on the logs PVC), #30 (writer.drain() without
>    timeout in send_pending_offers). Full story: BE SESSION_LOG
>    2026-12-13.
>    Full checklist in the "Priority 1 — LIVE CAPTURE
>    AGENTS" section below
> 10. **P3 — Deployment-infra cleanup backlog** (home k3s cluster —
>    see the "Deployment infra" section below)
> 11. **NEW 2026-12-05 (user): design-flaw do przemyślenia — pipeline
>    sprzęga tag z automatycznym FTP na demo-hosting** ("produkcja").
>    Do rozważenia: rozdzielenie celów deployu (demo vs klaster vs
>    release-only), opcjonalny gating deployu, lub świadoma decyzja
>    o status quo. + WIĄŻĄCA zasada operacyjna: przed każdym tagiem/
>    pushem dotykającym produkcji/demo orchestrator ZNAKOMI usera
>    i CZEKA na OK.
>
> ~~Item "P2 — Release remainders"~~ — CLOSED 2026-11-14 (pytest in
> release gates, version via `/api/config`, rollback plan, README refresh
> → per-release `/release` §2b).

---

## Deployment infra — home k3s cluster (192.168.1.125) — chain CLOSED 2026-12-02 ✅

> Completes/supersedes the 2026-07-21 MCP-fix chain (July fixed the SSE
> transport + Docker-socket access; the 2026-12-02 session found and
> fixed 4 MORE root causes, added honest tool errors, and deployed
> NetVisor itself). Full story: BE SESSION_LOG 2026-12-02.

- [x] **MCP deployment server fully repaired** — missing kubectl in
  the image (deploy/status/logs silently no-op'd), no RBAC (SA
  `mcp-deployer` + ClusterRole + ClusterRoleBinding now), pre-existing
  /sse crash-loop (one global McpServer vs concurrent transports →
  exit 1 → restart every ~30s), ephemeral /opt/cicd (PVC `mcp-cicd`
  1Gi now), and honest tool errors (deploy/status return isError +
  kubectl stderr instead of "✅ success" on failure). Rebuilt image
  pinned by digest sha256:3997741e4d23bced94edb28c73d504d77590ec9dd328a84e39e37d3a82af1b8e
  (tag localhost:30500/mcp-deployment:fix2).
- [x] **OpenCode ↔ deployment MCP bridge** — supergateway
  Streamable-HTTP↔SSE on localhost:8931 (OpenCode speaks Streamable
  HTTP, the server only legacy SSE); opencode.jsonc mcp "deployment" →
  http://127.0.0.1:8931/mcp, bearer token moved out of the config into
  the gateway command. ⚠️ Bridge must RUN for the MCP to work
  (restart after reboot).
- [x] **NetVisor deployed to the cluster — LIVE** —
  http://192.168.1.125:30081 (namespace `netvisor`, Deployment 1/1,
  NodePort 30081, PVCs netvisor-db 1Gi + netvisor-captures 5Gi, image
  tbyczek/netvisor:latest = v1.13.1 at deploy time, imagePullPolicy
  Always; old netvisor-frontend deployment deleted — user approved).
  Upgrades = upload manifests + one MCP `deploy` call.
- [x] ~~Pin the NetVisor image tag instead of :latest for
  reproducible upgrades~~ — SUPERSEDED by the user decision
  2026-12-07 (evening): LATEST-ONLY model, single tag
  `tbyczek/netvisor:latest` everywhere; upgrades = local import
  (digest-verified), rollback = rebuild from the git tag. Runbook:
  `deploy/kubernetes/DEV-FLOW.md`; helper `deploy/push-dev-image.sh`
  (commit acb960a).
- [x] **First end-to-end run of the latest-only local-import flow** —
  ✅ DONE 2026-12-07/08: TWO successful runs (build on the dev box →
  `docker save | gzip` → scp → digest-verified auto-import ~6 s →
  `rollout restart` → identity proven via pod `imageID` = the
  build's config digest). The cluster now runs main @ `7768f2a`'s
  code; live-run fixes landed in `eec1c17` (import-dir creation,
  digest-change wait, tarball cleanup).
- [ ] Cleanup backlog (optional, P3): rotate the MCP bearer token +
  move it to an env var (currently plaintext in the supergateway
  command); systemd/startup task for the supergateway bridge on the
  Windows machine.
- [ ] **P3 — Supergateway bridge resilience + minipc network
  stability (NEW 2026-12-08):** the bridge dies on EVERY reboot AND
  on network flaps (the SSE child drops and must be restarted by
  hand); the minipc network flapped 3× in one session (morning
  subnet-hop, afternoon DNS outage, evening TCP hangs — ping OK
  while TCP dead: sshd wedge, SSE connect timeouts). Investigate the
  pattern; consider a watchdog/startup task for the bridge.

---

## Priority 1 — LIVE CAPTURE AGENTS (NEW 2026-12-02 — the user-announced "MAJOR feature")

> **DESIGN APPROVED AND FROZEN** — 5 grilling rounds, 22 settled
> decisions, user confirmed "perfect". Canonical spec (single source of
> truth, committed to main @ 26ae594; commit `26ae594`):
> `.opencode/memory/backend/plans/2026-12-02-live-capture-design.md` —
> READ IT BEFORE IMPLEMENTING; implementation must NOT re-litigate
> settled decisions. Concept: NetVisor triggers packet capture on
> remote servers from the UI (k8s microservices platforms incl.
> HIGH-RISK MILITARY systems); pcaps NEVER leave the environment;
> passive-only invariant (no agent code path generates traffic beyond
> the capture + its NV connection); agents Ansible-deployed on
> VMs/bare-metal hosts (NOT a DaemonSet); NV dials agents (sole
> initiator); security package all 7 (mTLS both ways / signed missions
> / keepalive watchdog — 3 missed pings → orphan / agent-side hard
> caps / allowlist enforcement / killswitch / dual audit NV-log +
> host-syslog). Missions = claims (mandatory reason, user auto-filled
> from JWT, STRICT per-user ownership, NO admin role). Live preview:
> chunk deltas → incremental topology → SSE → ONE merged growing
> graph; completion → standard pcap session (existing pipeline +
> pcapstore, extra metadata). Out of scope v1: active probing,
> pod-netns capture, four-eyes approval (config flag later), arbitrary
> network targets, agent auto-update.
> Next-session ops check: supergateway bridge (127.0.0.1:8931) must be
> running before using the `deployment` MCP server.

### Branch 1 of 3 — `feat/capture-agent` — ✅ DONE 2026-12-04 (merged 873bdff, archive/feat/capture-agent)

- [x] **Wire-protocol contract doc** — ✅ `netvisor-agent/docs/PROTOCOL.md`
  (framing: uint32-BE len = 1+len(payload), type byte, JSON control msgs,
  binary chunk frames; v1 in hello; ed25519 canonicalization PINNED by
  internal/signature/signature_test.go; refusal codes = closed set §3).
  Approved deviations documented §7/§8: classic pcap (not pcapng),
  structured filters (not free-text BPF — allowlist sound by construction)
- [x] **Agent skeleton** — ✅ `netvisor-agent/` Go module, STDLIB-ONLY
  (go list -m all = 1 module; user trust decision), static binary
  CGO_ENABLED=0; mTLS TLS 1.3 listener (per-host cert CN = identity);
  ed25519 signed-mission verification before execution; hard caps
- [x] **Capture + chunking** — ✅ AF_PACKET + cBPF + userspace
  double-check; gzip classic-pcap chunks 5 s/5 MB (headroom-correct
  size cap); 2 MB rolling buffer, 4 retries, ack-then-delete,
  overflow drop-oldest + audit; chunker mutex (concurrent-writer test)
- [x] **Hardening** — ✅ MISSION-SCOPED watchdog (survives reconnects;
  3 missed pings → stop+orphan — fixed in review round: was
  connection-scoped), allowlist, panic-file killswitch, dual audit
  (JSONL + syslog), SIGTERM clean, ExecReload removed from unit
- [x] **Capability sheet** — ✅ passive /sys/class/net + /proc/net
  parsers (port-0 noise filtered), fixture-tested
- [x] **systemd unit + Ansible role** — ✅ deploy/netvisor-agent.service
  (CAP_NET_RAW+CAP_NET_ADMIN, ProtectSystem=strict...) +
  deploy/ansible/ (on-host key gen + CSR flow, allowlist manifest,
  firewall NV-IP-only)
- [x] **Review gate + merge** — ✅ 2026-12-04: standards PASS-WITH-NOTES
  + spec FAIL (3 must-fix: chunker race / watchdog-vs-connection /
  PROTOCOL traps; 5 should-fix) → ALL 14 fixed (ffd4cb0) → orchestrator
  re-verified gates (build/vet/gofmt, 11/11 test pkgs -count=1,
  amd64+arm64 cross-compile) → squash-merged 873bdff, pushed.
- ⚠️ **Remaining (post-merge):** live-Linux verification (real AF_PACKET
  run on home k3s/VM — needs Branch 2 backend first); Go 1.27.4 now on
  the dev box (go.mod stays 1.21 minimum).

### Branch 2 of 3 — `feat/capture-mission-service` (P1; SLICE 1/4 DONE 2026-12-04)

> Owned by visible kanban thread `thr_dp3hwb58ua` (slices 2–4); slice 1
> landed via orchestrator thread. Commits dc59d8d + d1f9e6f, PUSHED;
> pytest 353 (317+36) + ruff clean, verified.

- [x] **SLICE 1 — config + CA + signing + DB + registry + CSR** ✅:
  `NETVISOR_CAPTURE_*` settings (duration 900 s / 100 MiB / retention 0 /
  concurrency 2 / chunk 5 s / CA+signing+token paths, capture_ca_dir);
  `services/capture_ca.py` (external CA load-or-verify OR auto-generated
  ECDSA P-256 @ data/capture-ca/; NV ed25519 keypair; sign_csr 825 d
  clientAuth); **canonical-JSON Python encoder byte-verified vs Go
  (8/8 cases — omitempty rules, nil-vs-empty slices, escapes)**;
  migration `b8c9d0e1f2a3` (capture_agents [cn PK, capabilities JSON,
  approved_manifest], capture_missions [owner NOT NULL #14/#21, 6-state
  machine, window, bundled_bytes], capture_mission_tasks
  [filter_json=agent shape], capture_audit APPEND-ONLY no-FK);
  registry service (upsert/capability/online-offline) + record_audit()
  funnel + `POST /api/agents/csr` (Bearer capture_deploy_token, 403 when
  unset, token never logged)
- [x] **SLICE 2 — mission API + dialer + signing issuance** — ✅ DONE
  2026-12-04 (later session; wip 1607568 + fixes 6bd192e, PUSHED).
  Milestone A: mission_service.py + mission_protocol.py + owner-scoped REST +
  schemas. Milestone B: dialer.py + frame_codec.py. Orchestrator gate run
  PERSONALLY: pytest 425 passed (was 404 pre-fixes), ruff clean. Explorer gap
  analysis vs PROTOCOL.md found 3 real bugs + 3 hardening items, ALL FIXED in
  6bd192e: FIXED-interval ping cadence (silence-triggered pings would orphan
  healthy streaming missions — agent refreshes watchdog only on NV frames),
  dispatch send-failure reverts unsent offers to pending (no stuck-"starting"),
  error frames/malformed JSON/unknown types/unanswered pings count as FAILED
  sessions for backoff (no 2 s busy-retry hammer), pong seq validation, hello
  agent_id==peer-CN spoofing guard, mission_status downgrade guard. +21 tests.
  Work done in worktree C:\Users\Byczki\AppData\Local\Temp\opencode\wt\
  netvisor-capture-mission-service (main checkout contested by the docs/viz
  session, now sitting on main). B4 known issue (stopping-task stuck after
  orphan-during-outage) documented in dialer.py docstring → slice 4.
- [x] **SLICE 3 — chunk ingest + live graph** — ✅ DONE 2026-12-04
  (3A a5fd167: chunk_ingest.py persist-then-ack, idempotency anchor
  UNIQUE (mission_id, agent_cn, seq) [multi-host missions share mission_id,
  each agent counts seq from 0 — naive (mission_id, seq) would drop host B's
  capture], migration c9d0e1f2a3b4; 3B ad7ce95: mission_live.py strict
  seq-ordered apply + ONE merged growing graph (TopologyResponse-shaped) +
  SSE GET /api/capture/missions/{id}/stream (snapshot/deltas/status,
  owner-scoped, keepalive) + capture_chunks.applied migration d0e1f2a3b4c5 +
  device_classifier incremental refactor (faithful extraction, verified by
  orchestrator). 451 → 475 passed.
- [x] **SLICE 4 — finalization + audit + contract** — ✅ DONE 2026-12-04
  (d284eed: capture_lifecycle.py finalize_mission [strict (agent_cn, seq)
  assembly → existing pcap_merge → pcapstore → STANDARD SessionModel with
  capture_meta, idempotent claim, zero-data finalizes w/o session], counter
  reconciliation, orphan sweep [retires the B4 known issue,
  capture_orphan_threshold_sec=300], retention startup sweep, audit
  completeness, api-contract.md Live capture section, migration d4e5f6a7b8c9;
  schemas/topology.py untouched — no FE types needed. 475 → 490 passed.)
- [x] Pre-merge review gate (code-review skill) — ✅ DONE 2026-12-04/05.
  Standards PASS-WITH-NOTES + Spec PASS-WITH-NOTES (spec reviewer
  independently re-ran all 173 capture tests green). Must-fix (missions on a
  live agent connection were never dispatched — test had codified the gap as
  intended, WRONG) + should-fixes ALL ADDRESSED in 7f5b778; final gates
  pytest 488 + ruff clean (orchestrator's own runs). WAIVED by orchestrator
  (user sign-off requested): standards #7 mission_live re-implements
  build_topology aggregation — guarded by e2e parity tests, shared-fold
  refactor deferred. Branch merge-ready @ 7f5b778 (10 commits → squash to
  one). ✅ MERGED 2026-12-05: squash `63c62fe` on main, pushed, branch
  archived `archive/feat/capture-mission-service` (remote untouched).
  Gates re-run on main post-squash: pytest 488 + ruff clean. ⚠️ ONE
  timing flake observed once post-merge (ping-cadence test, machine
  had just restarted; green 3× isolated + full suite re-run) — P2:
  harden before the next release (release gate runs pytest).
- [x] **✅ DONE 2026-12-05..08** — Branch 3 FE shipped (merged 46de066,
  v1.14.1 + UX rounds through v1.14.5; release CHANGELOG flagged the 4
  new migrations), cluster deploy done (now via the latest-only
  local-import flow), manual agent deploy on the minipc done
  (2026-12-05), live UI test done (v1.14.2–v1.14.5 live sessions) —
  details in the Branch 3 section + session log.
- **Process rules for this branch (locked 2026-12-04, see SESSION_LOG):**
  work happens in the VISIBLE kanban thread thr_dp3hwb58ua (it works in the
  MAIN checkout — its BB worktree thr_dp3hwb58ua-1 is STALE at eeac448,
  clean up at session close); spinner rule + evidence-over-narration
  (file mtimes / agent_traces, never trust "running in background" claims);
  bb CLI = `$env:BB_CLI` via `cmd /c "bb ..."`, NOT the GUI bb.exe.

### Branch 3 of 3 — `feat/capture-live-ui` — ✅ DONE 2026-12-05 (merged to main as 46de066, squash of 4 commits; review gate Standards+Spec PASS-WITH-NOTES, fix round 27f0456; waivers: per-host stop → per-mission stop, aggregation duplicate; FE TODO marked UNBLOCKED→DONE context there)

- [x] Capture page, missions list (own only), STOP ALL + per-mission
  stop, live merged growing graph over SSE, orphaned/failed states,
  i18n EN/PL, dev-only SSE mock (DEV-hard-gated)

### Agent liveness probe — ✅ DONE 2026-12-08 (merged to main as 67192f6, squash of 5 commits; branch archived `archive/feat/agent-liveness-probe`; review gate Standards + Spec + delta re-review PASS-WITH-NOTES; deployed to the k3s minipc + live-verified)

- [x] **Periodic agent liveness probe (30 s)** — idle agents now show
  truthful online/offline in the UI. Previous behavior was BY DESIGN:
  NV dialed agents lazily (mission dispatch only), so an idle healthy
  agent read "offline" forever. New config
  `capture_agent_probe_interval_sec: int = 30` (<=0 disables; conftest
  disables via env); sweep on the DialerThread's asyncio loop per
  registered agent with a listen endpoint: mTLS dial (same
  `_tls_context`/timeouts), peer-CN check, hello validation via shared
  `_hello_violation`; valid hello → mark_online + capability-sheet
  refresh; failure → offline via `_probe_mark_offline(cn,
  probe_started_at)` — a SINGLE conditional UPDATE (`last_seen_at IS
  NULL OR <= probe_started_at`) so a probe can never supersede a
  fresher connection's online mark. Exclusions: agents with a live
  `_connections` entry + status "unknown" (CSR issued, never
  connected). 11 new probe tests; suite 534 passed (orchestrator-
  verified); APP_VERSION 1.14.7 + CHANGELOG.
- [x] **Eager dialer start** — `ensure_dialer_started()` called from
  `startup_init()` (covers ASGI lifespan + WSGI import-time): the
  dialer thread was created lazily on first mission notify, so without
  this the probe never ran on a fresh boot (verified live).
- [x] **Deployed + live-verified on the minipc** — two digest-confirmed
  push cycles (`MINIPC_USER=minime ./deploy/push-dev-image.sh`; the
  first lacked the eager-start fix, the second included it), rollout
  restart; pod 1/1, `/api/config` version=1.14.7, agent `minipc`
  status=online with last_seen advancing across sweeps (10:22:35 →
  10:23:36) with NO mission created.
- Known residual (documented, accepted): a mission dispatch dialing
  while a probe connection is open to the same agent can be rejected
  once by the agent's one-connection rule; the reconnect loop retries
  sub-second later. Note: successful probes log nothing — judge probe
  health via the agents endpoint, not log grep.
- [x] **Post-merge full validation green (orchestrator, 2026-12-08):**
  main @ 67192f6 — pytest 534 passed (xdist ~51 s) + ruff clean, FE
  build green incl. tsc (known chunk-size warning = the already-tracked
  code-splitting item), Go agent `go test ./...` all 11 packages +
  `go vet` clean — and the same code deployed to the k3s cluster.

### Capture follow-ups (2026-12-05, user-agreed)

> **UPDATE 2026-12-09 — stage-3 deploy pack SHIPPED (squash-merged
> `418617e`, `feat/deploy-pack`):** `deploy/pack-deploy.sh` + the
> ground-truth workflow doc
> `.opencode/knowledge/workflows/deployment-stages.md` +
> `.gitignore` `deploy/_pack/`; scopes yamls | image | netvisor |
> agent | all; e2e verified (all + yamls); inaugural `pack all`
> DELIVERED (`netvisor-deploy-pack-all-2026-12-09-2111.zip`, 128 MB)
> to minime@192.168.1.125:/home/minime/transfer/. Two real deploy
> bugs found by the pack survey and FIXED first (both squash-merged):
> `930bc46` (10-secret.yaml — item above) and `1512fbd`
> (`fix/agent-csr-auth`: the ansible role never sent the Bearer
> deploy token → enrollment always 403; README URL wrong — the real
> endpoint is `/api/agents/csr` on NodePort 30081, plain HTTP; review
> fixes folded in: `no_log: true` on the uri task, request body
> registers `listen_addr`/`listen_port` so NV can dial the agent
> [probe/dispatch], `changed_when` corrected, `ca_path` optional).
> ⚠️ **Branch state:** main @ `418617e` is 3 commits AHEAD of
> origin/main — push PENDING USER OK (binding rule: warn + wait
> before push touching prod/demo).

> **UPDATE 2026-12-13 — two follow-up issues filed from the campaign
> review rounds (both OPEN):** **#31** — logging: no rotation on
> `/app/logs/netvisor.log` (unbounded growth on the 1Gi logs PVC);
> **#30** — dialer: `send_pending_offers` awaits `writer.drain()`
> without a timeout (a stalled peer can hang the probe sweep).

- [ ] **Session-name dedup edge (review flag 2026-12-07, waived for
  merge):** a reason ending in a date-tag-like suffix ("Report
  (07.12.2026)") defeats step-1 dedup in `_session_filename`
  (capture_lifecycle.py) — `_session_base_name` peels the trailing tag,
  so bare duplicates are allowed. Pre-existing hole, more exposed since
  the mission tag was dropped. Also: the "duplicate allowed on same
  minute" ladder edge is documented but untested (no 4th-mission case).

- [ ] **P1 — MISSION START/STOP RELIABILITY (user verdict 2026-12-05
  evening: "ani nie startuje ani nie stopuje — działa chujowo")**.
  Live symptoms from the minipc session: (a) STOP → task stuck in
  `stopping` when the agent answers `mission_stop_unknown`
  (agent restarted mid-mission → mission not in agent memory →
  audit-only answer, NO status frame → nothing confirms the stop);
  (b) stuck `stopping`/`running` tasks hold the per-agent concurrency
  slot → **further missions 409 "concurrency cap 2 reached"**;
  (c) **orphan sweep does not rescue** — its staleness criteria check
  the NV↔agent CONNECTION state, which is ALIVE (NV holds the
  connection for slot-holding tasks), so "connected but mission
  unknown" is never swept; (d) manual unstick was a direct SQLite
  update (unstick2.sh pattern). Next-session plan: re-trace the full
  start/stop path live; fix sweep criteria (mission-known state, not
  just connection state); decide stop semantics for
  `mission_stop_unknown` (treat as confirmed-stopped?); consider
  agent-side: unknown mission → send mission_status(failed) instead of
  audit-only; then re-test start/stop repeatedly until boring.
- [ ] **Live findings from the first real agent deployment (minipc, 2026-12-05):**
  - [ ] **cBPF filter does not match on WiFi** — mission with `ports:[22]`
    on `wlp1s0` captured ZERO packets while `capture_all` on the same
    interface streamed fine (bundled_bytes 16 KB in 12 s). Suspected
    802.11 vs Ethernet header offsets in the kernel cBPF (or the
    userspace double-check sharing the same assumption). Needs a real
    diagnosis on wired vs wireless; until fixed the UI/deploy docs
    should hint that port-filters on wireless interfaces may not match.
  - [ ] **Manifest has no API path to the registry** — `upsert_agent`
    does not accept `approved_manifest`; on the live deployment I set it
    by direct SQLite update (kubectl exec). Add the manifest to the CSR
    request (operator declares it at provisioning time, Ansible-shaped)
    or a registry endpoint; the FE already renders/gates on it.
  - [ ] **First-mission chicken-and-egg** — mission validation requires
    task interfaces to be "reported by the agent" (capability sheet),
    but the sheet arrives only with the first hello (first dial happens
    at mission creation). Either accept manifest-approved interfaces
    when the sheet is empty, or dial+hello on agent registration.
  - [x] **10-secret.yaml template sync** — ✅ FIXED 2026-12-09
    (squash-merged `930bc46`, `fix/k8s-secret-deploy-token`):
    `10-secret.yaml` was missing `NETVISOR_CAPTURE_DEPLOY_TOKEN`
    while `30-deployment.yaml` secretKeyRef's it (a fresh apply
    crash-looped); README walkthrough + manifest table synced.
- [ ] **External-CA mode (config switch)** — three parts, per the user:
  (1) a config switch selecting auto-CA (NV signs CSRs immediately,
  current behavior) vs EXTERNAL CA (CSRs land in a PENDING queue — an
  operator signs them in their own PKI/HSM and the signed cert is
  delivered back; NV NEVER touches the CA key); (2) in external mode
  NV's OWN client certificate (the one the dialer presents to agents)
  must also be provided via config, signed by that external CA — not
  auto-issued; (3) documented rotation/revocation story. This is the
  military-grade posture; commercial-relevant.
- [ ] **Per-task (per-host) stop** — backend endpoint + dialer
  per-task stop plumbing + FE TaskRow button (waived for v1.14.0:
  per-mission stop only).
- [ ] **Capture limits in /api/config** — expose duration/bytes caps
  so the FE dropdown reflects the real deployment limits instead of
  the spec default 900 s (backend re-validates regardless).
- [ ] **Consolidate formatBytes** (FE, 3rd copy flagged by review) +
  consider splitting CapturePage (499 lines) at the next FE milestone.
- [ ] **Test-suite runtime audit + reduction (user-priority 2026-12-05:**
  "waiting 15 minutes for something to finish is a waste of time"). Audit
  what the wait is actually spent on: `pytest --durations=25` (local) +
  the release pipeline's test job duration; then cut what does not earn
  its wait. Prime suspects: real-`time.sleep`-based TLS loopback tests in
  test_capture_dialer.py (TestPingCadence alone ~17 s), busy-poll waits,
  orphan-sweep wall-clock thresholds; replace wall-clock sleeps with
  virtual clocks/event-driven sync wherever the logic allows, keep only
  genuinely-async integration coverage. Acceptance: local full suite
  meaningfully shorter, CI test job notably faster, no coverage loss on
  the contract-critical paths (framing, ack semantics, state machine).
- [ ] **Harden the two timing-sensitive tests** (ping-cadence,
  concurrent-same-seq chunk race) before the next release — both
  flaked once under machine load; release gate runs pytest.
- [ ] **P2 — display_hostname never populated (NEW 2026-12-09):**
  host identity = agent cert CN — the ansible role
  (`netvisor-agent/deploy/ansible/templates/agent-cert-req.cnf.j2`)
  sets `CN = {{ inventory_hostname }}`, the CSR goes to
  `POST /api/agents/csr`, and the backend takes CN verbatim from the
  CSR subject. The hello frame carries NO OS hostname (`agent_id` =
  CN) and the DB column `display_hostname` is NEVER populated — the
  UI falls back to CN. Optional feature (NOT agreed, do not start):
  agent reports `os.Hostname()` in hello → store into
  display_hostname (wire-protocol change, PROTOCOL.md §2).

---

## Priority 1 — Packet search (NEW 2026-11-21, user-promoted)

> **STATUS 2026-11-21: IMPLEMENTED on `feat/packet-search` (5 commits:
> 1ccdfcb backend, 2be7e1c FE, 9632ebd review fixes, 498b8d3 payload+hex
> search, 121c599 FE labels) — pending merge + release. Gates: pytest
> 226 ✅, tsc + vite build ✅, live engine parity verified against
> tshark 4.4.5 (incl. `^`, whitespace, padded, payload-text, hex terms).**
> SESSION CLOSE 2026-11-21 (git-reconstructed): work items below marked
> done where commit evidence exists; test count 226 re-verified via
> `pytest --collect-only` on the branch (was 182 on main).
> **UPDATE 2026-11-23: MERGED (0db3c11 squash incl. the pre-merge
> placeholder fix 6b3cf80 "In packet info..." → "Search packets...")
> + RELEASED v1.5.0** (tag ecc53ba; one ruff-gate re-point). Branch
> archived `archive/feat/packet-search`. Remaining: CI parity harness
> (P2) + user verification on prod.

> User report: "the normal packet search is not working — you can put any
> string in the searchbar and it doesn't find it in the packets info."
> Also required: a SHORT DESCRIPTION shown to the user of which fields
> are actually searched.

### Diagnosis (explorer research 2026-11-21, file:line evidence)

- Search is fully wired FE→BE (server-side): input in
  `netvisor-frontend/src/components/graph/TopologyFilters.tsx:575-599`
  → `filters.search` store → `sessions.api.ts` `search` param →
  `get_packets` (`src/api/routes/sessions.py:108,138`) and
  `/packets/endpoints` (yes, endpoints honor search too).
- BOTH engines search ONLY the `info` column text:
  - tshark: `lower(_ws.col.info) contains "term"` (`services/tshark.py:316-321`)
    — ⚠️ lowercase `lower()` is Wireshark 4.x-only; on 3.x the filter
    errors out (500), not silent empties
  - scapy: `search.lower() not in p.info.lower()` (`services/scapy_packets.py:209`)
- **Root cause on prod (scapy mode): info strings are impoverished.**
  `parser.py:_build_info` (:153-169) produces `"{src_port} → {dst_port}
  [{flags}]"`, `"DNS 5353 → 5353"`, or just a protocol name — NO hostnames,
  NO domains, NO payload text. Realistic searches ("google", "http", a
  domain) can never match; only port numbers/flag words/protocol names work.
- Engine parity is broken for search specifically: tshark's `_ws.col.info`
  is rich (Wireshark summary), scapy's is not.

### Work items (backend side)

- [x] **Widen scapy search surface** — ✅ DONE (1ccdfcb + 9632ebd +
  498b8d3, both engines): `info` + srcIp + dstIp + srcPort + dstPort +
  protocol (OR, case-insensitive substring, protocol label aliases
  HTTPS↔TLS / DHCP / QUIC) + payload text + hex bytes in the frame
  bytes; tshark version-aware clause (4.x WSRE `matches "(?i)…"`,
  3.x degrades to Info-only — never a 500).
- [x] **Enrich scapy `_build_info` toward Wireshark-like summaries** (the
  real fix for "search finds nothing in packets info"): DNS query names,
  TLS SNI, HTTP request line/host, ARP opcode + addresses, ICMP type.
  Token-cheap; also improves packet-table readability generally.
  ✅ DONE (1ccdfcb) — scope note: DNS query/response name+type, TLS
  ClientHello SNI, HTTP request line + Host / response status, ICMP type
  text shipped; TCP/UDP/ARP formats UNCHANGED (ARP opcode + addresses
  not included) — revisit only if search misses ARP-shaped queries.
- [x] **Respond with the effective search-field list** — ✅ DONE
  (1ccdfcb): `searchFields` served via `GET /api/config`
  (AppConfigResponse schema; FE renders the hint from it, never
  hardcodes); per-engine differences documented in
  `.opencode/knowledge/contract/api-contract.md` (3.x degradation
  included).
- [ ] **Parity**: `search` is already in the P12 parity-harness param
  list — when the harness lands, assert both engines return identical
  row sets for the same term. (Live parity verified MANUALLY on the
  branch — tshark 4.4.5 + crafted pcap, incl. /packets/endpoints,
  caret/whitespace/padded/hex cases; the CI harness itself is still
  pending with the P2 item.)
- [x] Tests: pytest cases for scapy search across the widened fields
  (happy + no-match + special chars), tshark filter-build unit test if
  tshark present locally. ✅ DONE — test_packet_search.py (+508 lines
  across 1ccdfcb/9632ebd/498b8d3: hex classification matrix,
  clause-builder units, scapy hit/miss/case/separator/fallback on a
  crafted pcap, live engine parity incl. /packets/endpoints,
  caret/whitespace parity, unknown-version shape); 226 collected on the
  branch (was 182 on main).

### Contract with the frontend side (see FE TODO "P1 — Packet search")

- Backend decides + documents the searched-field list (single source of
  truth); the frontend renders a short description under/near the search
  input from it (i18n EN/PL).
- Keep `search` as one substring term (no multi-term DSL) unless decided
  otherwise.


## Shipped 2026-11-27 — v1.8.0–v1.11.0 ✅ (record added at close) — ⚠️ PROD P0 below

- [x] **Multi-PCAP upload** — v1.8.0 (f465e04 + feedback 40e6dd0,
  `archive/feat/multi-pcap-upload`): chronological merge (mergecap /
  scapy fallback, both engines), per-file validation (extension,
  magic bytes, size, bundle total), SHA-256 per-file dedup +
  "already on the platform" notice with Open link, per-file rename
  (logged-in), order-insensitive session dedup, anonymous expiry
  7 d → **24 h**, bundle cap 15 MB via `NETVISOR_MAX_BUNDLE_BYTES`.
  **Migration `b7c8d9e0f1a2` (session source_files) added.**
- [x] **Shared capture storage** — v1.9.0 (243b176,
  `archive/feat/shared-pcap-store`): content-addressed blobs
  (SHA-256 of the capture combination), transparent cross-user
  sharing, reference-release GC (lock-guarded), legacy paths
  untouched, `NETVISOR_PCAPSTORE_DIR`; test_pcap_store.py +425.
- [x] **Session rename** — v1.10.0 (3ac6738,
  `archive/feat/rename-session`): PATCH endpoint owner-only; display
  label only (dedup/source files untouched; anonymous cannot rename).
- [x] **Notice + bundle-line fixes** — v1.10.0 (4f7e3e4 one
  aggregated platform notice per add-batch, cleared on new add;
  f3a6ed3 bundle-limit line under the file list).
- [x] **Split-volume compose + README overhaul** — v1.11.0 (9df0f46 +
  a16030c + fae6e1c, `archive/docs/readme-overhaul`): `netvisor-db` +
  `netvisor-captures` named volumes; Docker as documented target
  deployment; demo link; full feature/filter/AI docs.
- [x] **P0 — RESTORE PROD (user step, NOT done):** `/backend/health`
   → 500 verified LIVE 2026-11-27 at close; all four release smokes
   failed on it (health 500 / config 500–429 — "new backend not live
   yet"; runs 46011596784, 46020978468, 46020997902, 46023538915).
   Check the panel error log → `alembic upgrade head` (b7c8d9e0f1a2)
   → manual panel restart → verify health 200 + an upload works.
   Then verify on prod: multi-pcap upload, rename, 24 h expiry.
   RULE going forward: a CHANGELOG section must flag any new alembic
   migration.
   ✅ **USER VERIFIED 2026-12-04: multi-PCAP upload, rename and 24 h
   anonymous expiry all confirmed working on prod.**


## Completed — P0–P6 ✅

All project setup, database, parser, API endpoints, validation, user handling, and
the Smart Hybrid architecture are done. See session log: `docs/SESSION_LOG.md`

---

### Smart Hybrid Architecture (was P6)

- [x] Schema redesign — removed Node/Edge/Packet tables, added `cookie_id`, `expires_at`, `topology_json_path` to Session
- [x] Topology saved as JSON file at `data/topology/{session_id}.json`
- [x] `load_topology()` reads from JSON file instead of rebuilding from DB
- [x] tshark integration — `src/services/tshark.py` for packet filtering
- [x] Cookie-based anonymous sessions with 7-day expiry
- [x] Startup cleanup for expired anonymous sessions
- [x] Alembic migration `2817dbafedb9` (drops old tables, adds new columns)
- [x] Frontend API layer updated for new schema
- [x] Topology filter UI (protocol toggles, min-packets slider, isolate node)
- [x] Packet drill-down filter bar (protocol/port dropdowns, search, color-coded rows)
- [x] Session dedup via SHA256 checksum — same PCAP won't create duplicate sessions
- [x] Session list filtered by cookie/user — was returning all sessions, now scoped to owner
- [x] Alembic migration `c4d5e6f7a8b9` — adds `file_checksum` column

---


## Completed — Scapy fallback (was P11.5) ✅ (2026-10-19, commit b5e65eb)

> tshark is unavailable on shared hosting (no root). Scapy is pure-Python and already
> a dependency (parser) — build a no-tshark fallback so ALL packet features work anywhere.

**Parity result: 11/12 filter combos identical between modes.** The one diff (TLS
"Application Data" info text — tshark-only dissection depth) is covered by the
Scapy mode badge in the UI.

- [x] **Strategy pattern in packet services** — `PacketSource` interface: `TsharkSource` (current, preferred) vs `ScapySource` fallback; auto-select via `check_tshark_available()`, report via `/tshark-status` (extend: `mode: "tshark" | "scapy"`)
- [x] **ScapySource: filter_packets** — protocol/port/ip/src/dst/subnet/search filters implemented in Python over scapy-parsed packets; pagination server-side
- [x] **ScapySource: get_packet_detail** — scapy layer dump (fields per layer, less rich than `tshark -V` but structured); raw hex already works via scapy
- [x] **ScapySource: TCP stream index** — homegrown stream tracking (connection tuple + sequence analysis) OR degrade: stream features disabled in scapy mode with clear UI hint
- [x] **Frontend: capability awareness** — read mode from `/tshark-status`, show badge ("Scapy mode — simplified dissection"), hide/disable tshark-only UI where sensible
- [x] **Perf guardrails** — scapy parsing large PCAPs is slow/memory-heavy: cap file size for scapy mode, cache parsed results per session where possible

---


## Priority 2 — Quality gate: tests & tech debt (was P8; demoted below AI 2026-11-11)

- [x] **FIXED: PCAP packet storage optimization** — Smart Hybrid: topology in JSON, packets in PCAP, DB has only metadata
- [x] **FIXED: `get_session()` performance** — now reads from JSON file, no packet loading
- [x] **FIXED: `_classify_host` router detection** — router now detected via gateway convention (.1/.254), ARP origination, home-router OUIs (TP-Link); parser no longer drops ARP packets; OUI evidence restricted to local subnet (remote IPs only ever see the router's MAC); fixed misplaced `min()` in confidence formula; broadcast/multicast MACs filtered from behavior ✅
- [x] **FIXED: `TopologyResponse.elements` typing** — now typed with `CytoscapeElements` (nodes/edges), no more raw dict ✅
- [x] **FIXED: `/payload` off-by-one** — scapy 0-indexed vs tshark 1-indexed frame numbers; payload endpoint now returns the correct packet's bytes ✅
- [ ] Add test framework — pytest is INSTALLED as a dev dependency (pyproject.toml
  ✓). **534 tests on main (post-67192f6 / v1.14.7, 2026-12-08;
  verified by orchestrator run, xdist ~51 s; progression: 488
  post-capture-mission-service 2026-12-05 → 534
  post-agent-liveness-probe; earlier 317 post-v1.13.1, 2026-11-29,
  308 post-v1.11.0, 258 post-v1.7.0, 182 post-v1.4.0,
  102 at v1.2.4, 133 with insights before the merge)** (additions
  since: +425 lines test_pcap_store.py + multi-pcap/rename tests
  [308 on main post-v1.11.0],
  +508 lines test_packet_search.py [226 on main post-v1.5.0],
  +327 lines test_tcp_flag_filters.py [258 post-v1.7.0], +31
  test_ai_insights.py, +320 test_time_filtering.py, +49
  test_topology_filename.py, +174 test_device_classifier.py —
  earlier: 96 at the 2026-11-13 close, of which 85 at the v1.2.0
  slice-1 merge — adapters 6, endpoints 34, chat history 23, context
  builder 3, key resolution 15, migration backfill 4 — plus 11
  key-resolution file-fallback tests added with v1.2.2);
  parser/topology/packet coverage still to build (target 80%).
  ⚠️ New fixture-dependent tests MUST use the shared
  `require_fixture_pcap()` helper in conftest (e061f21) — two release
  runs failed in CI before it existed.
  NEW 2026-11-29 (`refactor/pytest-speed`, shipped v1.13.1): suite
  PARALLELIZED — pytest-xdist>=3.6, addopts `-n auto --maxprocesses=4
  --dist worksteal` in [tool.pytest.ini_options], serial escape hatch
  `-n 0`; plain `pytest -q` in release gates picks it up; 317 tests
  throughout, nothing skipped, zero fixture changes (per-worker conftest
  isolates env/DB/data dirs); timing ~36s serial → ~21–28s. Follow-up
  flagged (NOT acted): tshark filter_packets spawns 2 subprocesses per
  term (~30 spawns per parity test) — merging count+page passes would
  halve parity cost but touches production pagination (needs contract
  verification).
- [ ] Add auth tests — register, login, Google OAuth, JWT refresh
- [ ] Add refresh token rotation endpoint (`POST /api/auth/refresh`)
- [x] ~~CI/CD pipeline — GitHub Actions for lint (ruff), test, build~~ — SUPERSEDED
  by the tag-triggered release pipeline (ruff+tsc gates live); PR-triggered CI
  dropped 2026-11-11 (user decision). Remaining value = pytest in the gates,
  which lands automatically once tests exist.
- [x] **VERIFIED: Vite proxy forwarding** — confirmed working 2026-10-01 (frontend ↔ backend via proxy) ✅

---


## Priority 1 — AI Traffic Assistant — backend (THE flagship, promoted to #1 2026-11-11)

> **Main differentiator: AI analyzes the traffic.** Branch: `feat/ai-chat`
> (one branch for the whole AI effort, delivered in slices — FE brainstorm
> gate decides the design BEFORE any code; this backend slice implements what
> the agreed design needs).
>
> **STATUS 2026-11-14:** slice 1 MERGED to main (f552bd6) + released:
> **v1.2.0** (CHANGELOG a7c4a00), **v1.2.1** (encryption-key
> robustness), **v1.2.2** (encryption_issue() gate fix), **v1.2.3**
> (429-reason fix 6e70851 + httpx>=0.27.0 dep — run 43579954327 green).
> 102 pytest tests. `feat/ai-chat` renamed to `archive/feat/ai-chat`
> (confirmed 2026-11-13). Design:
> `plans/2026-11-12-ai-chat-slice1-design.md` (a9c696e).

- [x] **LLM provider abstraction** — ✅ slice 1: OpenAI-compatible + Anthropic adapters (`src/services/llm/`), personal BYOK encrypted in DB (`user_llm_keys`, Fernet), enterprise env key, provider auto-resolution + model listing (`POST /api/ai/list-models`)
- [x] **`POST /api/sessions/{id}/ask`** — ✅ slice 1: non-streaming proxy chat endpoint, errors normalized (401/403/404/400/429/502)
- [x] **Capture context builder** — ✅ slice 1: topology summary + question-aware focus + packet sample (~4k budget), never raw packet dumps
- [x] **Cost guards** — ✅ slice 1: enterprise rate limit `NETVISOR_LLM_RATE_LIMIT_15MIN` (default 20, 0=unlimited; personal keys never limited), context truncation, token accounting on `ai_usage`
- [x] **Multi-chat + chat history** (added 2026-11-13, merged): `ai_chats` table + `chat_id` attribution on `ai_usage`; user-scoped chat list; archived chats exportable as .md, deletable, never reopenable in the panel
- [x] **Release the httpx runtime-dep fix (v1.2.3)** — ✅ DONE 2026-11-14
  (v1.2.3, run 43579954327 green). e0066cd added `httpx>=0.27.0` to
  pyproject + requirements.txt (AI adapters import it); v1.2.3 shipped it
  for fresh-install correctness (every tag ≤ v1.2.2 lacked the dep).
- [ ] **Prod encryption-key setup (user step, v1.2.1)** — generate a
  Fernet key:
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
  → set it as `NETVISOR_ENCRYPTION_KEY` in the panel env (v1.2.1
  tolerates padding stripped by the panel UI) OR create
  `data/encryption.key` via the hosting File Manager (plain file, key as
  its only content) → manual panel restart → then run the FE key-mode
  verification checklist
- [ ] **Analyze endpoints** — `POST /api/sessions/{id}/analyze` (session), `/streams/{n}/analyze`, `/nodes/{ip}/analyze` — one-click AI insight
- [ ] **Explain-packet** — `POST /api/sessions/{id}/packets/{index}/explain` — plain-English explanation from the tshark dissection
- [x] **Surface the provider's 429 reason** — ✅ DONE 2026-11-14 (merged
  6e70851, shipped in v1.2.3; `LLMRateLimitError` now 429 not 502 — bonus
  fix). The adapters (`openai_compat.py` / `anthropic_adapter.py`) parse
  the provider's 429 body (`error.message`, defensive try/except,
  200-char truncation, generic fallback on unparseable) and thread it
  through the API detail; the FE banner already renders raw detail when
  no Retry-After — zero FE changes needed.
- [x] **Structured follow-ups** — ✅ DESIGNED + IMPLEMENTED + MERGED +
  RELEASED (merged 0ad26db 2026-11-17, shipped in **v1.2.6**, run
  green; issue #1 closed; `feat/ai-insights` →
  `archive/feat/ai-insights`): contract approved via grill-with-docs
  (12 user decisions; canonical spec
  `.opencode/memory/backend/plans/2026-11-17-ai-insights-contract-design.md`,
  GitHub issue #1 [ready-for-agent], ADR-0001, GLOSSARY.md). Insights
  ride `POST /ask` as an optional field; the model emits fenced JSON,
  the backend parses + strips it from answer_md with best-effort
  validation + visible drop feedback. New `src/services/llm/insights.py`
  (typed pydantic Filter Intent vocabulary) + 31 tests in
  test_ai_insights.py (suite 102 → 133 at merge; 182 on main now).

---

## Priority 1 — Container image release per release + full env parametrization (added 2026-11-14, promoted from P3 by user)

> **Why P1:** enterprise/self-hosted deployment ships as a container — every
> release must produce a new DockerHub image, and that image must be fully
> configurable from the outside (Helm values / docker env) so a config change
> NEVER requires a rebuild. The image is the deploy unit; env vars are the
> config surface. Detailed checklist lives in the former P3 section below
> ("Docker images + Helm for in-house deployment") — this item is the
> promoted, release-integrated version of it.
>
> STATUS 2026-11-15: image-per-release core DONE — design approved
> (5efc77a), implemented (f17ba07), released in v1.2.4 (run 43701605205
> all 6 jobs green; `tbyczek/netvisor:1.2.4` + `latest` on DockerHub,
> amd64; CI image-smoke verifies the version field). Still open below:
> full env-parametrization audit (Helm chart DROPPED 2026-11-15 — user
> decision, single-docker deployment). Design doc:
> plans/2026-11-14-docker-image-release-design.md (closed).

- [x] **Dockerfile (backend)** — ✅ DONE 2026-11-15 (v1.2.4, f17ba07):
  all-in-one image decided — multi-stage (node:20-alpine FE build with
  VITE_API_URL=/api → python:3.13-slim + tshark); frontend dist served
  from the SAME origin as the API (no separate nginx container). Scapy
  slim variant: not built
- [x] **Image publish rides the release pipeline** — ✅ DONE 2026-11-15
  (f17ba07 + first exercised green in run 43701605205): NEW `docker` job
  in release.yml (build + image-smoke + push), tags
  `tbyczek/netvisor:{version}` + `latest`, amd64; DockerHub
  `DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN` secrets configured (the green
  run proves it); namespace `tbyczek/netvisor` (auto-created repo)
- [ ] **Full env parametrization (the core requirement)** — every
  deployment-varying value must be settable via env (k8s or docker):
  `NETVISOR_*` settings audit (pydantic BaseSettings covers most — audit
  gaps: cookie flags, data dir paths, binding host/port), plus the version
  baked in at build (APP_VERSION — image builds from the tag so it is
  inherently correct). Progress: compose/.env.example env groundwork
   landed with f17ba07; compose now exposes ALL `NETVISOR_*` variables
   with commented defaults + docs pointers (2cd9948, 2026-11-18); NEW
   2026-11-27: `NETVISOR_MAX_BUNDLE_BYTES` + `NETVISOR_PCAPSTORE_DIR`
   documented in compose + .env.example (df0ee15); the
   full NETVISOR_* audit itself is NOT evidenced — next up. NEW 2026-11-29
   (env-audit implication, prod finding from the GA4 debug): **hosting-panel
   env vars do NOT reach the Passenger process on the shared host** —
   document /backend/.env as the prod config surface; CI now delivers prod
   env fragments outside the panel (GA4 via /backend/.env.ga4 from repo
   secret GA4_MEASUREMENT_ID, v1.13.1) — the same pattern is available for
   any future prod-only env value.
- [x] ~~**Helm chart / values.yaml**~~ — DROPPED 2026-11-15 (user decision
  during the brainstorm: deployment target is single-docker — Helm machinery
  earns nothing there; compose file is the delivery path; revisit only if a
  real cluster deployment shows up). Was: image repo+tag, env mapping for ALL
  `NETVISOR_*` vars, PVC sizing/mount for `data/`, ingress/host, resource
  limits — so an enterprise install is values-only configuration
- [x] **docker-compose reference** — ✅ DONE 2026-11-15 (f17ba07):
  `docker-compose.yml` at repo root — one all-in-one container, `data/`
  volume (PCAPs, topology JSON, SQLite), env file, restart policy
- [x] **Smoke the image** — ✅ DONE as a CI step (f17ba07): the docker
  job runs the container and checks health + `/api/config` version ==
  tag ("Image smoke PASSED (version ... confirmed)"). ⚠️ A human
  pull + run of the published image is still UNVERIFIED — user step

## Priority 2 — Host classification: most hosts render "unknown" (?) (user request 2026-11-17)

> Audit done 2026-11-17 (see session log). Current classifier:
> `src/services/device_classifier.py` — hardcoded 1,492-prefix OUI dict +
> first-match behavior ladder; fixture measurement: 87.5% of IPs land
> "unknown" (7 of 14 = ARP-phantom IPs with zero evidence; 3 of 4 real MACs
> missing from the dict). Approved plan below; FE has a 5-place type sync
> hazard (NetworkGraph/GraphLegend/NodeDetails/network.types/schema comment).

- [x] **S1 — Vendor DB** — ✅ DONE 2026-11-18 (87135a4, shipped in
  v1.4.0, run green): scapy's vendored manuf DB as fallback after the
  hardcoded dict + vendor-name→type keyword map; 34x coverage;
  +174 lines of test_device_classifier.py
- [x] **S2 — Wire already-collected signals** — ✅ DONE 2026-11-18
  (same commit/v1.4.0): TTL majority, `behavior.protocols`, port-set
  spread read from `_IpBehavior`
- [ ] **M1 — Hostname evidence (parser extension)**: DHCP option 12/vendor class, mDNS (5353), NBNS (137), DNS qnames → per-host names; enables hostname labels in UI
- [ ] **M2 — Trust surface**: expose vendor + confidence to FE (schema + the 5 sync spots) → "?" tooltips like "Google device (conf 0.7)". PARTIAL: the ARP-phantom ("latent") treatment DECIDED + SHIPPED in the same commit — new phantom type + pink icon, FE 5-place sync done (87135a4); the vendor/confidence tooltips still open
- [ ] **L — defer**: behavioral model rewrite (port-rate/flow-asymmetry scoring replacing the brittle ladder) — only if S1+S2+M1 don't close the gap on real captures

---

## Priority 2 — External database support (user request 2026-11-17)

> Tracked on GitHub (new issue tracker; specs live in the issues):
> #2 env-driven DB selection (`NETVISOR_DB_URL`, SQLite fallback) →
> #3 one-shot migration tool (SQLite → external, blocked by #2) →
> #4 compose Postgres example + deployment docs (blocked by #2).
> Start with #2; squash-merge per convention; close issues with evidence.

- [ ] #2 — `NETVISOR_DB_URL` setting + engine/alembic honoring it, `[postgres]` extra, FK-cleanup reconciliation
- [ ] #3 — `scripts/migrate_db.py` (dry-run, verify, refuse-non-empty-target) — BLOCKED by #2
- [ ] #4 — compose `db` service block + deploy-guide/README integration — BLOCKED by #2

---

## Priority 2 — Release flow + CI/CD (was P11 — shipped; remainders only)

> Goal: proper release flow, automated tests, and deployment to user's hosted server via FTP.

### Server assessment — SEOHost.pl shared hosting (UPDATED 2026-10-08: VIABLE!)
User's server: `srv94329@h65` (SEOHost.pl shared, DirectAdmin, SSH available).
**DirectAdmin "Aplikacje internetowe" (CloudLinux Passenger) UI discovered:**
- ✅ **Python 3.13.15** selectable per app (system python3 is 3.9 but Passenger envs are per-app!)
- ✅ App root dir + URL mapping (user's domain: **tomaszbyczek.pl**) + startup file + **WSGI entry point** ("Skonfiguruj obiekt wsgi")
- ✅ Environment variables UI (secrets: SECRET_KEY, OAuth creds)
- ✅ Persistent home dir (SQLite + PCAPs), Let's Encrypt SSL
- ❌ **tshark/tcpdump** — still impossible (no root) — hard blocker for tshark-dependent features
- ℹ️ Node.js selector also exists — up to Node 24.20.0 (modern; dropdown defaults to old 10.24.1, pick manually). Not strictly needed (frontend is built in CI/locally, served by FastAPI static mount), but enables optional build-on-server flow (git pull → npm ci → vite build) as a no-CI fallback for deploys
- pip via app venv (CloudLinux selector)

**Verdict: FULL app deployable on shared hosting (~95% functionality) — via Passenger WSGI + Scapy fallback.**

### Deployment targets (decide)
- [x] **Target A (shared SEOHost.pl — DONE 2026-10-12, LIVE at https://netvisor.tomaszbyczek.pl)** ✅
  - Passenger (Python 3.13.15) → FastAPI via custom `src/wsgi_bridge.py` (ASGI→WSGI)
  - Frontend dist served from public_html by LiteSpeed; built with `VITE_API_URL=/backend/api`
  - `NETVISOR_JWT_SECRET` via panel env vars; data persistent in backend/data
  - **Verified live:** health 200, PCAP upload 200 (16 nodes/15 edges), topology load, tshark-status graceful 503s
  - [ ] **Remaining:** Google OAuth config (origins DONE ✅ — user added https://netvisor.tomaszbyczek.pl to Authorized JavaScript origins):
    - ✅ **Runtime config implemented (2026-10-12):** `GET /api/config` returns `googleClientId`; frontend `main.tsx` boots async and mounts GoogleOAuthProvider from it — same bundle works locally + prod, no build-time client ID
    - **Where to put the values:**
      - `NETVISOR_GOOGLE_CLIENT_ID` → **panel env vars** (production backend) AND **`netvisor-backend/.env`** (local backend) — same var, both places
      - `NETVISOR_JWT_SECRET` → panel env vars (prod, already set ✅) + `.env` (local, already generated ✅)
      - Frontend needs NOTHING — it fetches `/api/config` at runtime
      - Google client SECRET — not needed at all (GSI flow is token-verification based)
    - [ ] User: paste client ID into `.env` (local) ✅ DONE 2026-10-12 — verified: `/api/config` serves it locally
    - [ ] Deploy the config-endpoint changes to prod (backend src + rebuilt dist) — **IN PROGRESS**:
      - Panel env var `NETVISOR_GOOGLE_CLIENT_ID` set ✅
    - [x] Deploy the config-endpoint changes to prod (backend src + rebuilt dist) ✅
  - [x] Browser test: **Google button renders + login works on prod** ✅ (2026-10-18 — OAuth LIVE)
  - [x] **Cookie-auth 401 FIXED (2026-10-19, commit 83392be):** two stacked causes —
    WSGI bridge bug #7: request headers sent with the `HTTP_` prefix intact
    (`http_cookie`) so Starlette saw NO client headers — all cookie auth broken on
    prod while content-type-only flows (login, upload) worked; plus a token-design
    flaw: 15-min access token with a refresh token that nothing ever used. Fix:
    proper header mapping in the bridge + single 7-day httpOnly cookie, `Secure`
    auto-detected from HTTPS
  - **Deploy war stories (all fixed in `src/wsgi_bridge.py`):** panel placeholder `import imp`; asgiref WsgiToAsgi was the wrong direction → a2wsgi deadlocked with lswsgi → custom bridge; fork-safe lazy event-loop init (threads die on fork); chunked body reads (lswsgi partial reads); **str vs bytes header keys** (the final boss — Starlette never saw content-type)
  - ⚠️ Git-bash MSYS path mangling: `VITE_API_URL=/backend/api` became `C:\Program Files\Git\backend\api` — always build with `MSYS_NO_PATHCONV=1`
- [ ] **Target B (VPS)**: uvicorn + nginx + tshark — full 100% incl. tshark-grade dissection
- [ ] **Target C (demos)**: Cloudflare Tunnel from dev PC

### Release strategy — tagged official releases
- [x] **Versioning**: semver tags — **v1.0.0 (ba17e2d) AND v1.0.1 tagged**;
  GitHub Releases live via the pipeline ✅ (2026-11-11)
- [x] **Tag flow**: tagging IS the release button — push the tag, the pipeline
  runs gates → build → Release → FTP deploy → smoke ✅ (exercised 4×:
  v1.0.0, v1.0.1, v1.0.2, v1.1.0)
- [x] **GitHub Releases**: on tag push, a GitHub Action creates the Release page
  (auto-notes from commits + artifacts) — DONE via the release pipeline
  (`release.yml`, 025928e)
- [x] **CHANGELOG.md** — DONE 2026-11-11 (v1.0.2, commit 38a2406): created with
  v1.0.0 + v1.0.1 backfilled; from v1.0.2 on the `/release` command drafts it,
  user approves, and the pipeline posts the approved section as the GitHub
  Release body (91f13ea — wiring untested at run time until next release's
  page is eyeballed)
 - [x] **Eyeball the v1.1.0 GitHub Release page body** — ✅ CONFIRMED by user
   ("changelog is good", 2026-11-12): the release page shows the approved
   changelog text. The changelog loop is fully closed end-to-end:
   draft → approval → repo file → GitHub Release page.
- [x] **README refresh per release** — DONE 2026-11-14: moved into the
  `/release` command §2b (README pass + APP_VERSION bump ride the
  changelog commit each release — no longer a standing TODO; the AI
  section was already added with v1.2.0).
- [x] **Version string served by `GET /api/config`** — DONE 2026-11-14
  (8e61793, `feat/version-in-config`): `APP_VERSION` constant in
  `src/config.py` wired into `FastAPI(version=...)` + `/api/config`.
  (On main but NOT in the v1.2.3 tag — rides the next release.)

### CI pipeline (GitHub Actions, on PR + push to main)
- [x] **Release pipeline (tag-triggered) — DONE 2026-11-11, commit 025928e**
  (`.github/workflows/release.yml`: gates ruff+tsc → build (build:prod) →
  GitHub Release (auto-notes + artifacts) → FTP deploy (upload-only, protects
  data/ + .env) → 429-aware smoke incl. maxUploadBytes check. Design:
  plans/2026-11-11-cicd-release-pipeline-design.md. First release: v1.0.0.
  Manual panel restart after deploy = user step. FIRST RUNS 2026-11-11
  (v1.0.0 tag): 4 attempts, all failed — action pin v4.4.0 (81685cb), FTPS
  ECONNRESET → plain FTP (e2cfa97, ba17e2d), smoke raced the manual panel
  restart → 10-min 429-aware poll (5890a49). First FULLY GREEN run: v1.0.1
  (2026-11-11, all 5 jobs ✅) — see item below)
- [x] Backend: ruff lint ✅ (gate live, 0 errors after refactor/ruff-clean) +
  pytest ✅ DONE 2026-11-14 (`a402bb8`, `refactor/pytest-release-gate`):
  `pytest -q` added to the release.yml gates job (renamed "Gates
  (ruff + pytest + tsc)"); first fires on the NEXT tag push.
- [ ] Frontend: `tsc --noEmit` ✅ (gate live) + vitest (needs test framework — see FE TODO) + `vite build` (build = de-facto type gate)
- [x] ~~PR-triggered CI~~ — DROPPED 2026-11-11 (user decision): we squash-merge
  directly to main without PRs, so PR-triggered CI would never fire; local
  gates (ruff/tsc) + the release pipeline's gates cover the need. Revisit
  push-to-main CI only if bad commits start slipping through.
- [ ] Frontend eslint (optional, decide)

### CD pipeline (deploy via FTP) — SHIPPED in release.yml (025928e); FIRST FULLY GREEN RUN 2026-11-11 (v1.0.1, run 43067027462 — all 5 jobs)
- [x] Trigger: on release tag publish (or manual `workflow_dispatch`)
- [x] Build job: `npm run build:prod` (cross-env `VITE_API_URL=/backend/api` — portable across shells) + backend package (source + alembic + requirements)
- [x] FTP upload action (samkirkland/ftp-deploy-action) — server-dirs relative to the FTP LOGIN dir (account root IS the domain dir — 6c4da4c); secrets: FTP_HOST, FTP_USER, FTP_PASS
- [ ] Target B prerequisites: Python 3.10+ (ideally 3.12) via venv, `tshark` installed, persistent `data/`, HTTPS + `Secure` cookies, Google OAuth redirect URI for the domain (see P9)
- [x] Post-deploy smoke check job — 429-aware, incl. maxUploadBytes check (release.yml) so a broken deploy is visible; polls up to 10 min for the manual Passenger panel restart (5890a49 — proven live by the green v1.0.1 run)
- [x] **Iterate to the first GREEN release run** — ACHIEVED (2026-11-11): v1.0.1
  run 43067027462 fully green — all 5 jobs ✅ (gates, build 22s, Release,
  FTP deploy 10s, smoke PASS 6m35s incl. the maxUploadBytes marker on prod;
  health 200). No panel restart needed — backend identical to the running
  v1.0.0 build; the smoke proved the restart tolerance anyway. (History:
  v1.0.0 = 4 runs, 4 fixes — see session log)
- [x] Rollback plan — DONE 2026-11-14 (`f76dfbb`, `docs/release-runbook`):
  `docs/DEPLOY_SHARED_HOSTING.md` § Rollback rewritten for the pipeline
  era (previous tag's GitHub Release assets → same FTP paths → panel
  restart; version field identifies the live build)

**Sequence recommendation:** test frameworks first (P8/FE) → CI gates → release branch flow → CD via FTP. CI without tests is just lint; do it in that order.

## Priority 1 — Windows-only dev bug — DONE ✅ (2026-11-11)

- [x] pcap.py except-block cleanup guard — corrupt PCAP on Windows returned
  500 (unlink PermissionError, scapy PcapReader leaks handle in __enter__)
  instead of the clean 400. FIXED (7518c45, `archive/fix/pcap-unlink-guard`):
  `contextlib.suppress(OSError)` around the cleanup unlink so the original
  HTTPException(400) always survives. Verified via TestClient: garbage upload
  → 400 "Failed to parse PCAP: Not a supported capture file" (bug reproduced
  against unpatched code first, then re-verified with the fix).

---


## Priority 3 — Legacy manual-testing checklist (was P7 — mostly superseded by real-world use; kept for reference)

> **Everything below needs manual testing before merge. Not yet verified end-to-end.**
> DEMOTED to P3 2026-11-11: most of this has been exercised in real use
> (uploads, sessions, filters, drill-down all verified live on prod many times).
> The one item with remaining value: 7.6 cleanup verification below.

### 7.1 — Upload Flow
- [ ] **Upload a PCAP file as anonymous user**
  - [x] Tested — upload works, returns TopologyResponse
  - [x] Topology JSON saved to `data/topology/{session_id}.json`
  - [x] PCAP file saved to `data/pcaps/{session_id}.pcapng`
  - [x] DB row in `sessions` table exists
  - [x] `cookie_id` set, `expires_at` set for anonymous
  - [ ] Need to verify: `Set-Cookie: netvisor_session=...` header in response

- [ ] **Upload a PCAP file as logged-in user**
  - Not tested yet

- [ ] **Upload invalid file**
  - Not tested yet

### 7.2 — Session Retrieval
- [x] **GET /api/sessions** (list by owner)
  - ✅ Verify: returns array of `SessionListItem` objects
  - ✅ Verify: each has `id`, `filename`, `totalPackets`, `totalBytes`, `uniqueHosts`, `durationSec`, `createdAt`
  - ✅ Verify: filtered by `cookie_id` for anonymous, `user_id` for logged-in
  - ✅ Verify: returns empty array if no cookie and no user

- [ ] **GET /api/sessions/{id}** (get topology)
  - ✅ Verify: returns full `TopologyResponse` (same shape as upload response)
  - ✅ Verify: topology loaded from JSON file (check logs for "load_topology" or compare sizes)
  - ✅ Verify: nodes have `id`, `label`, `type`, `totalPackets`, `totalBytes`, `protocols`
  - ✅ Verify: edges have `id`, `source`, `target`, `weight`, `protocols`, `totalBytes`, `totalPackets`
  - ✅ Verify: stats have `totalPackets`, `totalBytes`, `uniqueHosts`, `protocols`, `duration`, `startTime`, `endTime`

- [ ] **GET /api/sessions/{id}** with non-existent ID
  - ✅ Verify: returns 404

### 7.3 — Packet Filtering (requires tshark installed)
> tshark found at `C:\Program Files\Wireshark\tshark.exe` — auto-detected by `_find_tshark()`
> ~~**BUG: `GET /api/sessions/{id}/packets` returns 500 Internal Server Error**~~ — FIXED 2026-09-20

- [x] **GET /api/sessions/{id}/packets** (no filter)
  - [x] tshark is available (check_tshark_available() returns True)
  - [x] Returns packets correctly

- [ ] **GET /api/sessions/{id}/packets?protocol=tcp**
  - Not tested via HTTP (blocked by 500 bug)

- [ ] **GET /api/sessions/{id}/packets?port=443**
  - Not tested via HTTP (blocked by 500 bug)

- [ ] **GET /api/sessions/{id}/packets?src_ip=10.0.0.1**
  - Not tested via HTTP (blocked by 500 bug)

- [ ] **GET /api/sessions/{id}/tshark-status**
  - [x] Returns `{"available": true}` when tshark is installed

### 7.4 — Packet Payload
- [ ] **GET /api/sessions/{id}/packets/0/payload**
  - ✅ Verify: returns hex dump of first packet

- [ ] **GET /api/sessions/{id}/packets/999999/payload**
  - ✅ Verify: returns 404

### 7.5 — Session Deletion
- [ ] **DELETE /api/sessions/{id}**
  - ✅ Verify: removes database row
  - ✅ Verify: removes PCAP file from `data/pcaps/`
  - ✅ Verify: removes topology JSON from `data/topology/`

### 7.6 — Anonymous Session Cleanup
- [ ] **Test cleanup:**
  - Manually set `expires_at` to past time: `sqlite3 data/netvisor.db "UPDATE sessions SET expires_at = '2020-01-01' WHERE cookie_id IS NOT NULL"`
  - Restart backend
  - ✅ Verify: startup logs show "Cleaned up N expired anonymous sessions"
  - ✅ Verify: expired session rows are gone from DB
  - ✅ Verify: their PCAP and JSON files are gone from disk

---


## Priority 3 → PROMOTED P1 2026-11-14 — Docker images + Helm for in-house deployment (was P2, demoted 2026-11-11, RE-PROMOTED 2026-11-14)

> User wants the solution dockerized and deployment-configurable from the
> container/K8s environment — settings become env-driven, images become the deploy unit.
> RE-PROMOTED to P1 2026-11-14 (enterprise deployment needs the image per
> release) — see "Priority 1 — Container image release" above; the checklist
> below remains the detailed working list for that work.

- [x] **Dockerfile** — DONE 2026-11-15 in v1.2.4 (f17ba07): all-in-one
  image (multi-stage node FE build → python:3.13-slim + tshark; FE served
  from the same origin — no separate nginx container)
- [x] **docker-compose** — DONE 2026-11-15 (f17ba07): `docker-compose.yml`
  at repo root, `data/` volume, env file
- [x] **K8s manifests** — ✅ DONE 2026-11-27 evening (c3a5706,
  `archive/feat/kubernetes-manifests`; git-reconstructed close, commit
  evidence): NEW `deploy/kubernetes/` — dedicated `netvisor` namespace,
  Secret (JWT + optional Fernet/Google), SPLIT PVCs (netvisor-db 1Gi +
  netvisor-captures 5Gi, mirroring the compose volume split),
  Deployment (replicas HARD-CAPPED at 1 — SQLite single-writer; Recreate
  strategy; readiness+liveness /health probes; FORWARDED_ALLOW_IPS;
  NETVISOR_AUTO_MIGRATE=true), Service, Ingress + README 'Deploy with
  Kubernetes' section (Docker + K8s as the two first-class paths;
  top-of-page pointer 74baaee). ⚠️ NOT cluster-verified — no evidence
  of an actual apply; **RODE v1.13.1** (2026-11-29 — released pending
  the corrected tag re-run confirmation)
- [ ] **Helm values config for in-house deployment** — a `values.yaml` covering:
  image tag/repository, env-var mapping for all `NETVISOR_*` settings,
  PVC sizing/mount for `data/`, ingress/host settings, resource limits;
  pipeline could publish the image to GHCR on tag (extends release.yml)
- [ ] **Config surface audit** — every deployment-varying value must be an env setting
  (pydantic BaseSettings already covers most); document them in the deploy guide
- [ ] Upload limit as the reference example: `NETVISOR_MAX_UPLOAD_BYTES` (default 5 MB)
  + `GET /api/config` exposes it to the frontend (✅ done 2026-10-24)

## Priority 2 — Packet engine parity + quick-filter backlog (was P12)

> Today's bugs (ARP slipping past IP filters in scapy, ARP rows with empty
> src/dst in tshark, silent precedence traps) all lived in ONE engine and
> only surfaced in the other environment. Local dev now defaults to scapy
> (matches prod), but nothing STOPS the engines from drifting again.
> Fix the class of bug, not the instance.

- [ ] **Parity test harness** — run BOTH engines over the same PCAP fixture with the
  same filter params (protocol/port/src/dst/ip/prefix/subnet/stream/search/syn_only),
  assert identical: totals, per-row fields (srcIp/dstIp/srcPort/dstPort/protocol),
  and filter-endpoint IP sets. Golden PCAPs should include ARP-heavy + TCP/UDP + TLS traffic
- [ ] **Wire into CI** — once P8 (pytest) exists, parity runs on every PR; env-gated
  locally (tshark present → full parity, absent → scapy-only smoke)
- [ ] **Close the known display gap** — TLS "Application Data" info text is tshark-only
  dissection depth (the 12th filter-combo diff from P11.5); document or approximate in scapy
- [ ] **Diff on purpose, not by accident** — any intentional engine difference must be
  listed here with a reason (e.g. scapy mode badge), never silent

#### Documented intentional scapy-mode detail diffs (vs tshark -V)

- No checksum validation — scapy does not verify checksums on parse
- No conversation completeness / SEQ-ACK cross-analysis ("ACK to frame N",
  RTT to ACK) — deep cross-packet analysis, tshark's home turf
- No window scaling factor — needs TCP options parsing (possible later)
- Relative seq/ack shown only when the stream's SYN was captured
  (mid-stream captures fall back to raw numbers)

### Quick-filter backlog (statistically common investigations)

- [ ] **Retransmissions / errors** — `tcp.analysis.flags` (tshark) needs a new filter
  capability (analysis fields, not plain display match); scapy equivalent = track
  seq/ack gaps. Candidate quick filter: "Errors / retransmissions"
- [ ] **New hosts / first-seen traffic** — packets between hosts not seen before in
  the capture (sliding window over time)

---


## Priority 3 — Public exposure / demo (was P9, deferred)

> Brainstormed 2026-10-01. GitHub Pages is NOT viable (backend required for PCAP parsing/tshark).
> Decision pending: temporary demo vs permanent deployment.

| Option | Effort | Cost | Lifespan | Catch |
|---|---|---|---|---|
| A. Cloudflare Tunnel / ngrok | ~30 min | Free | While dev PC runs | PC must stay on; ngrok URL rotates |
| B. Free PaaS (Render/Fly.io) | ~2-3h | Free tier | Always on | Sleeps + wipes disk (PCAPs lost); tshark needs Docker install |
| C. VPS + Docker (~$5/mo) | ~half day | ~$5/mo | Permanent | Needs a server |

**Pre-requisites regardless of choice:**
- [ ] Dockerfile for backend with `tshark` installed (`apt-get install tshark`)
- [ ] Serve built frontend SPA from FastAPI (single URL, no CORS pain) — or separate static hosting
- [ ] Google OAuth: add public redirect URI in Google Cloud Console
- [ ] Cookies need `Secure` flag over HTTPS; review CORS settings
- [ ] `data/` (PCAPs + topology JSON) must be persistent storage on the target host

**Recommended for quick demo:** Option A — build frontend, mount SPA in FastAPI, single cloudflared tunnel.

---


## Priority 3 — Agent-readiness for the public site (added 2026-11-11, low prio, user request)

> Make netvisor.tomaszbyczek.pl score well on https://isitagentready.com/
> (Cloudflare's scanner: robots.txt, markdown negotiation, AI bot rules,
> protocol discovery, commerce).

- [x] **Easy wins first** — DONE 2026-11-12 (v1.1.1, run 43282565463, all 5
  jobs ✅; verified live): robots.txt (all major AI crawlers explicitly
  allowed, /backend disallowed, sitemap directive), llms.txt (llmstxt.org
  format: demo + GitHub + OpenAPI links, agent notes), sitemap.xml,
  about.md (markdown w/ local-run instructions), homepage meta description
  + OG tags, lang="pl" → lang="en". NOTE: repo renamed/made PUBLIC
  (Byku98/Netvisor — links now work for visitors). True content-negotiation
  (Accept: text/markdown) remains out — needs LiteSpeed server config.
- [ ] **Later — protocol discovery** (natural fit for the AI roadmap on
  `feat/ai-chat`): MCP Server Card / WebMCP so AI agents can discover NetVisor
  as a tool (e.g. "upload this pcap / query that session" as agent skills);
  OAuth discovery if/when API access for agents becomes a thing
- [x] **Auth.md** — DONE 2026-11-12 (`/auth.md` ships with v1.1.2): self-contained
  form per the auth.md spec (WorkOS) — honest current state (cookie sessions,
  NO agent registration/token endpoints — stated explicitly), planned full
  profile (RFC 9728 PRM + RFC 8414 agent_auth + ID-JAG + RFC 8628 claim
  ceremony) documented as roadmap. Linked from llms.txt.
- [x] **API Catalog (RFC 9727)** — DONE 2026-11-12 (`/.well-known/api-catalog`,
  application/linkset+json): anchor = API root, service-desc = openapi.json,
  service-doc = Swagger UI, status = /backend/health — all links real.
- [x] **Content Signals** — DONE 2026-11-12: `Content-Signal: ai-train=yes,
  search=yes, ai-input=yes` in robots.txt (matches the open-AI stance).
- [x] ~~Link headers (RFC 8288) + Markdown negotiation~~ — DROPPED 2026-11-12
  (user decision): both require .htaccess in public_html (LiteSpeed);
  overwriting an existing .htaccess via the FTP deploy was deemed too risky.
  Revisit only if the host config changes (e.g. moving to a controllable
  server where headers/negotiation can be set safely).
- [ ] **DEFERRED by honesty decision, not forgotten:** `/.well-known/oauth-protected-resource`
  + `/.well-known/oauth-authorization-server` with the `agent_auth` block are
  NOT published — NetVisor has no OAuth AS / registration / token endpoints,
  and advertising nonexistent endpoints would break agent flows. These become
  publishable the moment the agentic registration endpoints are implemented —
  **design input for the AI-assistant brainstorm** (feat/ai-chat): if the
  agentic API lands, build the endpoints in auth.md-profile shape so the
  discovery files can go live with it.
- [ ] Commerce protocols (x402/MPP/UCP/ACP) — N/A for NetVisor, skip
- Scan type for the check: **API / Application** (not Content Site)

## Known Issues

- ~~tshark returns 503 if not installed~~ — RESOLVED by P11.5 Scapy fallback
- **LiteSpeed rate limiting on prod** — observed 429 with `Retry-After: 300` after just
  2-3 quick API calls from one IP while debugging (2026-10-19). Serve-side HTML block,
  not from the app. Keep in mind for smoke tests / CI probes
- Sessions uploaded while cookie-auth was broken (pre-2026-10-19) are saved as
  anonymous (`cookie_id`, no `user_id`) — they won't appear under the account; re-upload
