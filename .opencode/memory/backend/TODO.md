# TODO — Backend (INDEX of GitHub issues)

> Since 2026-12-14 this file is an INDEX, not a tracker: every actionable item
> lives as a GitHub issue in `Byku98/Netvisor` and on the "NetVisor roadmap"
> project (users/Byku98/projects/1) with Area/Wave/Status. New work: create
> the issue FIRST, then reference it here. Historical narrative lives in the
> session logs (`.opencode/memory/backend/SESSION_LOG.md`) and in the issues.

## Operational rules (stay here — binding)

- **SESSION CONSTRAINT (2026-12-21, user):** user is on another network
  (not at home) — **DO NOT deploy to the local k3s lab cluster**. Session
  scope is limited to **local PC tests + demo updates** only.
- **WARN + WAIT rule (BINDING, user 2026-12-05):** before every tag/push
  touching prod/demo, the orchestrator WARNS the user and WAITS for OK.
- **Issue hygiene (2026-12-14, rules live in AGENTS.md):** every new
  issue gets type + P1/P2/P3 labels at creation (unclear → ASK the
  user — "labeling discipline", global AGENTS.md); project Status →
  "In Progress" the moment the issue's branch is created, "Done" on
  merge ("status discipline", repo AGENTS.md `25c21f2`).
- A CHANGELOG section must flag any new alembic migration (rule from the
  2026-11-27 prod outage).
- Fixture-dependent tests MUST use the shared `require_fixture_pcap()`
  helper in conftest (e061f21); release gates run `pytest -q` + ruff + tsc.
- Ops check before using the `deployment` MCP server: the supergateway
  bridge (127.0.0.1:8931) must be running (it dies on reboot).
- Deploy stages: `deploy/pack-deploy.sh` scopes `yamls | image | netvisor |
  agent | all`; ground truth = `.opencode/knowledge/workflows/deployment-stages.md`.
  Latest-only image model: single tag `tbyczek/netvisor:latest`, digest-verified
  local import, rollback = rebuild from the git tag (`deploy/kubernetes/DEV-FLOW.md`).
- Panel env vars do NOT reach the Passenger process on the prod shared host —
  `/backend/.env` is the real prod config surface; CI delivers prod env
  fragments outside the panel (GA4 via `/backend/.env.ga4` + static
  `/public_html/ga4.json` pattern, v1.13.1/v1.19.2).
- Live-capture design spec is FROZEN (main @ 26ae594): implementation must not
  re-litigate settled decisions (`plans/2026-12-02-live-capture-design.md`).

## Release status

- **v1.19.2 SHIPPED 2026-12-30** — tag `v1.19.2` on release commit `b812b37`
  (`chore(release): v1.19.2 - #102 GA4 tracking + boot resilience`). Content:
  #102 GA4 fix (queue `arguments` not Array in gtag → collect hits actually
  sent; static `/public_html/ga4.json` + 5 s timeout/bounded-retry boot
  `/config` + no provider remount) + review fixes. No migrations; no agent
  changes. Pipeline run 52764124797 ALL GREEN (Gates/Build/Release/FTP/
  Docker/Smoke ✓); demo serves 1.19.2 after manual panel restart; user
  confirmed GA4 Realtime active user. DockerHub `latest` pushed 1.19.2.
- **v1.19.1 SHIPPED 2026-12-22** — tag `v1.19.1` on release commit `2cc908a`
  (`chore(release): v1.19.1 - #101 orphaned upload blob fix`). Content:
  #101 only (single-file PCAP uploads parse from memory before
  `write_blob`, no orphaned blobs on Windows). No migrations, no agent
  binary change, no FE code change. Pipeline run 51153164814: Gates/Build/
  GitHub Release/FTP/Docker ✓; Smoke (health + config) was still running at
  session close — direct probe returned `version: "1.19.1"` on prod after
  the manual panel restart. DockerHub `latest` pushed 1.19.1.
- **v1.19.0 SHIPPED 2026-12-21** — tag on `7699dfe` (release commit `cd8402a` + CI-compat parity test fix); run 50837925342 ALL GREEN (Gates/Build/GitHub Release/Docker/FTP/Smoke); prod confirmed `1.19.0` after the manual panel restart. Content: Sanding the Edges + AI chat/analysis UX + capture UX — #31 #37 #39 #40 #43 #53 #91 #92 #93 #94 #95 #96 #98 #99 #100 + README/CHANGELOG/contract/diagram refreshes. No migrations. **VERSION COUPLING:** capture-agent binary changed (#39 hello hostname, additive/backward compatible) — ship updated agents alongside NetVisor. DockerHub `latest` pushed 1.19.0. First tag run failed Gates on a tshark-version-dependent oracle assertion; fixed in `7699dfe` and tag re-pointed. Epics #68/#69 closed; #56/#97 closed per user; #58/#55 confirmed 2027.
- **v1.16.4 SHIPPED 2026-12-16/17** — content: #32 per-host stop,
  #52 read-only manifest UI, capture page UX rounds. Release had TWO
  hiccups, both resolved: (1) first tag cut from an incomplete tree
  (missing APP_VERSION bump — workdir pathspec failure) → FAILED at
  Smoke as designed; tag re-pointed (`ac3bad5`); (2) the corrected
  run's deploy landed but the panel restart (manual by design,
  2026-11-11 decision) wasn't done in the smoke window → Smoke config
  FAIL; demo served the mislabeled build overnight; restart happened,
  demo verified `/api/config` = 1.16.4 (2026-12-17, frontend 200).
  Docker push of `latest` was blocked twice by DockerHub (auth blip →
  buildkit-image 429) — failed-job rerun completed 2026-12-17: run
  49893359514 ALL GREEN (all six jobs ✓ incl. Docker push + Smoke).
  Release artifacts final: tag + GitHub Release on `ac3bad5`, demo
  serving 1.16.4, DockerHub latest pushed, lab cluster on the same
  content. Pipeline-hardening proposals (version check at Gates;
  release-prep script) logged on the #62 umbrella awaiting user
  decision.
- **v1.16.3 SHIPPED 2026-12-16** — release run 49872922870 all green
  (Gates/Build/Release/FTP/Docker/Smoke ✓); demo verified
  `/backend/api/config` = 1.16.3. Test/CI-only patch: #42 parity gate
  (tshark now installed in CI; parity matrix ran live at the gate) +
  #38 runtime audit. CI pytest 532→674 passed while 52.5s→38.3s.
  No app/agent changes, no migrations.
- **v1.16.2 SHIPPED 2026-12-15** — release run 49503491741 all green
  (Gates/Build/Release/FTP/Docker/Smoke ✓); demo verified
  `/backend/api/config` = 1.16.2. Content: #5 session-delete auth,
  #75 heartbeat frame fix, #76 agent buffer sizing + startup validation,
  #38 CI gate isolation. **v1.16.1 was cut before the gate fix, failed CI at
  Gates (3 mission-create 400s), never deployed — superseded by v1.16.2.**
- **Finish What We Started COMPLETE (2026-12-16):** #32 (per-host stop,
  merged 62beb1d), #52 (manifest UI, merged 5a04318 + read-only a32c633).
  #34 demoted to The Attic P3 (user decision); new #84 (dead interface →
  mission fatality) filed P3 The Attic. Next milestone: 🚰 Plumbing &
  Wires (#2 first domino, #3/#4/#45/#49/#44/#46/#36).
- **Priority ladder = milestones (2026-12-14 evening):** 🔥 Fire Brigade →
  🧯 Don't Ship Garbage → 🎣 Finish What We Started → 🚰 Plumbing & Wires →
  🪚 Sanding the Edges → 🏺 The Attic (🤙 Waiting on You = user-blocked).
  Epics remain as grouping issues #68–#74.
- **VERSION COUPLING (updated 2026-12-16 evening):** the minipc LAB
  cluster is fully upgraded — NV 1.16.4 content + agent
  `v1.16.3-3-g62beb1d` (config buffer raised to 8 MiB; backups kept as
  `.v1.16.0.bak`). The vendor PoC still runs 1.16.0 agents — joint
  NV+agent redeploy required there before further capture testing.
- **v1.18.0 SHIPPED 2026-12-18** — release run 50180102500 all green (Gates incl. tag↔APP_VERSION + vitest / Build / GitHub Release / FTP / Docker / Smoke ✓); prod confirmed 1.18.0 after the manual panel restart. Content: hardening round — #6 #30 #41 #59 #64 #77 #78 #79 #80 #81 #82 #83 #84 #88 #89 #90 + README/diagrams refresh (mojibake repaired) (`9bf9131`). No migrations. **VERSION COUPLING CHANGED: agent binary changed (#84 #77) — NetVisor + capture agents deploy together.** Lab cluster (k3s) still on 1.17.0 content; DockerHub latest pushed 1.18.0.
- **v1.17.1 SHIPPED 2026-12-17** — release run 50114107125 all green (Gates/Build/Release/FTP/Docker/Smoke ✓, 9.8 min); prod confirmed 1.17.1 via smoke after the manual panel restart. Content: #85 bcrypt 72-byte auth fix + subagent-model chore (`2a131c4`, `bdc8a2e`). No migrations. Post-release main also carries the Attic fixes #89 (`755c5e8`), #84 (`d4a0ac0`), #64 (`d490d77`) — unreleased.
- main @ `79c2b7d` + release `e8475a0`/tag re-point `b39b81a` — **v1.17.0 SHIPPED 2026-12-17**, run 50036696675 all green (Gates/Build/Release/FTP/Docker/Smoke ✓). 🚰 Plumbing & Wires complete: #2/#3/#4 external-DB chain, #45 BE+FE, #49 BE+FE, #46, #36, #44 audit, #86 Postgres fix. Prod verified serving 1.17.0 via direct /backend/api/config probe (restart in-window this time). Migration flag: a3b4c5d6e7f8 (capture_csr_requests). **Lab-cluster (k3s) rollout DONE 2026-12-17**: push-dev-image.sh import verified by digest change (98f47159… -> 104e9111…), rollout restart, pod probe = 1.17.0. Vendor PoC: **user decision 2026-12-17 — deferred until the new year** (still 1.16.0 agents; joint NV+agent redeploy required before any capture testing there).

## Open items (indexed by issue)

> Newest first — closed issues stay as `[x]` lines for history.

- [x] #102 — GA4 never reports data: gtag queued plain Arrays (gtag.js ignores them) + boot blocked analytics on throttled /config (Done 2026-12-30 — merged `8271d58` + review fixes `ca89cbc` after gate PASS-WITH-NOTES both axes; Arguments queue + regression test, static demo `/ga4.json` + fallback `/config` ga4MeasurementId, immediate render + timeout/bounded `/config` retry, provider moved into LoginModal; backend 1150 passed / FE 131 passed / build OK / E2E collect 204; shipped in v1.19.2, GA4 Realtime confirmed; board Done)
- [x] #101 — Failed single-file PCAP uploads leave orphaned blobs in pcapstore on Windows (Done 2026-12-22 — filed from #55 QA, `bug` P2; merged `bf35ed2` after gate PASS-WITH-NOTES: parse uploaded bytes via `parse_pcap_bytes` from memory BEFORE `write_blob` (scapy PcapReader leaked the handle on Windows, suppressed OSError swallowed unlink); `TestFailedSingleFileUploadNoOrphan` in `test_pcap_store.py` (corrupt, empty, zero-IP); backend full 1057 passed/93 skipped, ruff clean; branch deleted local+remote; board Done)
- [x] #100 — AI highlights sometimes fail: truncated/unfenced insights JSON leaks into the answer, highlight not applied (Done 2026-12-21 — merged `9387376` after gate PASS/PASS-WITH-NOTES: robust `extract_insights` (relaxed fences, trailing commas, bare/truncated JSON repair + fail-safe stripping), prompt highlight cap, `LLMResult.finish_reason` + truncation warning; 1147 backend / 105 FE tests at gate; contract synced; shipped in v1.19.0; board Done)

> Epic grouping (2026-12-14 EOD): open issues are native sub-issues of
> epics #68–#74 (matching milestones, no due dates) on "NetVisor
> roadmap"; #62 and #30/#31/#48 deliberately standalone.

- [x] #32 — Per-task (per-host) stop: backend endpoint + dialer plumbing + FE TaskRow (Done — merged 62beb1d, 2026-12-16; UX refined live: detail status-card stop removed)
- [x] #67 — Shared hosting: v1.16.0 FTP deploy caused a transient full-app hang (closed 2026-12-16, user-confirmed resolved; reopen with evidence if it recurs)
- [x] #33 — Mission start/stop reliability remainder (fixed in v1.14.2; verified and closed)
- [x] #34 — cBPF capture filter does not match on WiFi interfaces (Closed as NOT PLANNED 2026-12-17 — dropped from The Attic by user)
- [x] #35 — First-mission chicken-and-egg (Closed 2026-12-18 by verification: liveness probe includes `unknown` agents; `_hello_online` marks online + refreshes the capability sheet — no first-mission deadlock; no code change)
- [x] #37 — Session-name dedup edge: date-tag suffix defeats step-1 dedup (Done 2026-12-21 — merged `260caf5` after gate PASS: step-1 dedup checks every peeled variant of stored names incl. exact match; ladder final branch duplicates timestamped name; regression tests + 4th same-minute test; contract synced; post-v1.18.0, unreleased; board Done)
- [x] #38 — Test suite: runtime audit + timing-test hardening + coverage push (Done — merged 73874f2 2026-12-16; 87% coverage measured; third flaky test → #83)
- [x] #39 — display_hostname never populated: agent hello carries no OS hostname (Done 2026-12-21 — merged `26311ff` after gate PASS: Go hello adds optional v1 `hostname` (`os.Hostname()`, omitempty); backend stores cleaned non-empty value into `display_hostname` from connection hello AND liveness-probe hello, no-clobber; PROTOCOL.md + contract synced; Go/backend/FE tests; post-v1.18.0, unreleased; board Done)
- [x] #41 — Consolidate formatBytes (3rd FE copy) + split CapturePage (Done 2026-12-17 — merged `af16b6d` after gate: one shared src/lib/format.ts (9 copies found+removed, 12 consumers), CapturePage 896→487 split into MissionComposer + CapturePageHeader + use-mission-composer hook; post-v1.17.1, unreleased)
- [x] #42 — Packet engine parity harness + CI wiring (Done — merged e674798 2026-12-16; follow-up #82)
- [x] #43 — Quick-filter backlog A: retransmissions/errors (Done 2026-12-21 — merged `05b1227` after gate PASS: `analysis=retransmissions` on /packets + /packets/endpoints via shared computed frame-set detector (`tcp_analysis.py`, tshark frame-number clause + scapy set; tshark tcp.analysis.retransmission only parity oracle), 400 on unknown, AND-composes, endpoints parity; FE analysis filter threading + Errors/retransmissions recipe EN/PL + vitest; contract/README synced; post-v1.18.0, unreleased; board Done. Slice B new-hosts split to #91)
- [x] #91 — Quick-filter backlog B: new-hosts (first-seen traffic) (Done 2026-12-21 — merged `3152a12` after gate PASS: `new_hosts_window_s` positive float on /packets + /packets/endpoints, host new for W s after first packet (<= boundary), shared computed frame-set layer `computed_frames.py` + `new_hosts.py` reused by analysis=; tshark IPv6 endpoint fields for parity; 400 invalid; AND-composes; contract/README synced; FE New hosts recipe (30 s) EN/PL + vitest; full backend 1117 passed at gate; post-v1.18.0, unreleased; board Done)
- [x] #44 — Auth hardening: refresh-token rotation + auth test review (Done 2026-12-17 — refresh endpoint DROPPED per user decision on the issue, single 7-day httpOnly cookie stands; audit-only slice merged 607938a: 36 fixture-free tests + coverage matrix; two bugs found and filed: #85 P1 bcrypt >72-byte 500 [FIXED — see #85] + email-less-Google-token 500)
- [x] #85 — Auth: bcrypt >72-byte password 500 on register AND login (Fixed 2026-12-17 — merged `bdc8a2e` after gate: register >72 UTF-8 bytes → 422, oversize login → 401 never 500, no silent truncation, shared MAX_PASSWORD_BYTES constant, 6 new tests; contract auth note synced; post-v1.17.0, not yet in a release; board Done)
- [x] #6 — Release smoke flaky vs LiteSpeed 429 (Fixed 2026-12-17 — merged `1dfad26` after gate — first pass FAIL on Retry-After:0 hang, fixed, re-check PASS: 90s+jitter settle, 429 never burns an attempt with shared 600s budget + per-probe 5-wait cap, zero/non-positive→120s, base-10 Retry-After; PASS/FAIL/RATE_LIMITED with INCONCLUSIVE warning exit 0 when blind; timeout 20→30; post-v1.17.1, unreleased; board Done)
- [x] #89 — Auth: Google login with an email-less ID token 500 → reject email-less tokens (Done 2026-12-17 — merged `755c5e8` after gate: google_login rejects missing/empty/blank email 401 before DB access; 2 new tests; contract auth note synced; post-v1.17.1, unreleased; board Done)
- [x] #88 — Release pipeline: move the tag-vs-APP_VERSION check into the Gates job (Done 2026-12-17 — merged `0e3b9f4` after gate: Gates step fails on tag-vs-APP_VERSION mismatch before build/deploy; smoke check stays as last defense; post-v1.17.1, unreleased)
- [ ] #87 — Docker image: turnkey PostgreSQL-flavored image (🔮 2027 — Ask Again Next Year milestone, P3 — filed 2026-12-17; user: parked to the 2027 topic)
- [ ] #103 — Enterprise LDAP / Active Directory authentication integration (🔮 2027 — Ask Again Next Year milestone, enhancement P3 — filed 2026-12-30 per user request; enterprise deployments connect to company LDAP)
- [x] #45 — AI analyze endpoints (session/stream/node) + explain-packet (Done 2026-12-17 — backend bacf63e + FE cbea7fe, both after gate; FE: AIAnalysisPanel + four triggers, panelShared extraction, i18n EN/PL, errors per contract; contract AI section in-commit)
- [x] #46 — Full NETVISOR_* env parametrization audit (Done — merged f13fa65 2026-12-17 after gate: 709 passed/91 skipped; 8 new vars + derived-path validator fix + blank-as-unset semantics; full 24-item audit table recorded as an evidence comment on the issue; conftest pins the new vars)
- [x] #36 — External-CA mode: config switch + dialer client cert + rotation docs (Done — merged b5feb97 2026-12-17 after gate: 700 passed/91 skipped incl. real-TLS loopback test; NETVISOR_CAPTURE_CA_MODE auto|external, pending-CSR operator queue, dialer cert via config, docs/CAPTURE_PKI.md)
- [x] #47 — Deployment targets B (VPS) + C (demo tunnel) (Closed as NOT PLANNED 2026-12-17 — dropped from The Attic by user)
- [ ] #48 — Agent-readiness deferred: MCP/WebMCP + OAuth discovery files (needs-triage)
- [x] #49 — Host classification M1 hostname evidence + M2 trust tooltips — BACKEND+SCHEMA Done (merged 241f500 2026-12-17 after gate: 721 passed/91 skipped, tsc clean; delta-fingerprint correctness fix in gate round; evidence fold capped at fold site). FE '?' tooltip slice in flight (ux/host-tooltips)
- [x] #50 — MCP cleanup backlog: rotate bearer token + bridge startup task (Closed as NOT PLANNED 2026-12-17 — replaced by a credential audit: NO prod credentials in git history verified — only .env.example ever tracked, 10-secret.yaml REPLACE_ME placeholders in all revisions, no PAT/private-key patterns in any diff)
- [x] #51 — Supergateway bridge resilience + minipc network stability (Closed as NOT PLANNED 2026-12-17 — dropped from The Attic by user)
- [ ] #62 — User actions pending on prod/demo (umbrella: encryption key, Docker pull-run, prod verifications, demo triage 2026-12-22 — GA4/config 200/adblock/Realtime; v1.19.1 shipped 2026-12-22, confirm release-run 51153164814 Smoke job green; follow-up candidates not filed: boot `/config` retry on 429/5xx/network errors, #101 reviewer notes) (needs-triage)
- [x] #5 — DELETE /api/sessions/{id} had no auth (Done — merged d3f1502, closed 2026-12-14)

### Vendor PoC package 2026-12-14 (v1.15.0 acceptance test — 7 new issues, sub-issues of epic #68)

> Source: `~/transfer/netvisor-vendor-package-2026-12-14.zip` on the minipc
> (vendor MDs attached to #75; raw logs kept local, never committed).
> Root causes of #75/#76 verified in code by explorer research same day.

- [x] #75 — Dialer frame desync: preserve frame reads across heartbeat ticks (merged `acf5998`, closed)
- [x] #77 — Dropped chunks not reflected in task final state + byte-counter mismatch (Done 2026-12-17 — merged `87e81fe` after gate: agent appends `; dropped: N chunks` to non-failed terminal detail (order with `; degraded:`); NV persists verbatim (tested); contract defines the 4 byte counters; EN/PL tooltips; post-v1.17.1, unreleased)
- [x] #78 — Self-capture feedback loop: unfiltered capture ingests the agent→NV chunk stream (Done 2026-12-17 — merged `01c6c79` after gate: runtime exclusion already shipped since #18/v1.16.0; branch adds agent-layer tests + PROTOCOL §8/README/contract docs + config→filter non-default port test; live 2-host verification is a deploy-time check; post-v1.17.1, unreleased)
- [x] #79 — Ansible agent role fixes (openssl_csr param, become for CSR lookup, systemd unit, README CA claim) (Done 2026-12-17 — merged `fd10819` after gate: findings 1-4 + bonus already on main 5907d66/98603e3; added requirements.yml pin community.crypto >= 2.0.0 + README/header refs; post-v1.17.1, unreleased)
- [x] #80 — New agent can never become online: liveness probe skips status `unknown` + UI gray-out (verify vs current main / #35) (Closed 2026-12-17 by verification: probe includes `unknown` agents since #15 — dialer.py _agent_probe_targets + tests; no code change)
- [x] #81 — Misleading task detail for tasks whose offer was never dispatched (Done 2026-12-17 — merged `0bbffba` after gate: distinct detail 'offer never dispatched (mission state changed before offer)' via _offer_ever_dispatched audit check; dispatched offers keep agent wording; post-v1.17.1, unreleased)

## Already tracked (no new issue — reference only)

- [x] #82 — protocol=https/http/ssh filter results diverge between engines (Done 2026-12-17 — merged `2ecbadd` after gate: protocol= now label-based on both engines via shared port table (tshark clauses mirror scapy labels; unknown labels match nothing); parity matrix 106 passed live tshark; contract synced; post-v1.17.1, unreleased)
- [x] #86 — Migration e6f7a8b9c0d1: server_default 0 on Boolean breaks fresh-Postgres alembic upgrade (Fixed 2026-12-17 — merged 4ff98a8 same-day incl. the ORM twin in models.py; verified fresh Postgres + fresh sqlite upgrade head live)
- [x] #83 — Flaky: test_concurrent_stop_confirmations_finalize_once (Done 2026-12-17 — merged `507d64f` after gate: root cause expire_on_commit cross-thread ORM refresh; eager mission_id capture; stress 120x green; post-v1.17.1, unreleased)
- [x] #84 — Agent: one dead capture interface fails the whole multi-interface mission (Done 2026-12-17 — merged `d4a0ac0` after gate: Go agent degrades on dead iface — read error → capture_read_error → bounded reopen 2x1s → capture_read_recovered or mark dead; open failure degrades if ≥1 opens; all-dead fails; terminal detail base token + '; degraded: ...'; duplicate ifaces refused; PROTOCOL.md §3; NV unchanged; 10 new Go tests; `go test -race` unavailable on Windows (no cgo); post-v1.17.1, unreleased; board Done)

- [x] #2 — External DB: env-driven DB selection (NETVISOR_DB_URL, SQLite fallback) (Done — squash-merged 3bbf284 2026-12-17 after the two-axis gate; alembic %-interpolation fix + tech-stack sync in-commit; verified 695 passed/91 skipped + ruff clean)
- [x] #3 — External DB: one-shot migration tool (SQLite → external) (Done — merged 7b28d6d 2026-12-17 after gate: 705 passed/91 skipped; metadata-derived 11-table copy, upfront head-stamp guard, byte-for-byte Fernet copy, PG sequence reset (untested vs live Postgres — verification owed in the #4 round))
- [x] #4 — External DB: compose Postgres example + docs (Done — merged dae7d41 2026-12-17 after gate; commented db service + NETVISOR_DB_URL wiring, README/DEPLOY docs, both-engine backup story; live e2e: migrate populated sqlite → Postgres + sequence reset proven; follow-up: turnkey image packaging noted in gate)
- [x] #30 — dialer: `send_pending_offers` awaits `writer.drain()` without a timeout (Done 2026-12-17 — merged `8384a7f` after gate: offer-frame sends wrapped in asyncio.wait_for(NOTIFY_TIMEOUT_SEC); stalled-writer test; post-v1.17.1, unreleased)
- [x] #31 - logging: no rotation on `/app/logs/netvisor.log` (Done 2026-12-21 — merged `9396252` after gate PASS: RotatingFileHandler w/ NETVISOR_LOG_MAX_BYTES default 10 MiB + NETVISOR_LOG_BACKUP_COUNT default 5 (~60 MiB cap), NETVISOR_LOG_LEVEL default DEBUG; docs/env table/compose/k8s PVC/CHANGELOG synced; post-v1.18.0, unreleased; board Done)
- [x] #8 — Multi-host live-capture reliability campaign (parent; Wave 1 = v1.15.0, Wave 2 = v1.16.0 SHIPPED 2026-12-14)

## Done (shipped — closed issues where created; full stories in session logs + CHANGELOG)

- [x] #76 — Agent chunk buffer default and startup validation (closed, merged to main as `98603e3`)
- [x] #65 — Capture limits in /api/config — shipped in v1.16.0 (6fc19fb)
- [x] #66 — Manifest API path to the agent registry — shipped via #14 (v1.15.0)
- [x] Capture branches 1–3 + agent liveness probe + stage-3 deploy pack + 10-secret fix — merged (873bdff / 63c62fe / 46de066 / 67192f6 / 418617e / 930bc46), releases v1.14.1–v1.15.0
- [x] Docker image per release + compose env groundwork — v1.2.4 (f17ba07) + 2cd9948; Helm DROPPED by user decision (single-docker target)
- [x] Packet search v1.5.0 · TCP flag filters v1.7.0 · multi-PCAP/shared store/rename v1.8.0–v1.11.0 · auto-migrations v1.12.0 (#7) · GA4 CI delivery v1.13.1 · K8s manifests v1.13.1 (c3a5706)
- [x] AI assistant slice 1 v1.2.0–v1.2.3 · AI insights v1.2.6 (#1) · host classification S1+S2 v1.4.0
- [x] Release pipeline + rollback runbook + agent-readiness easy wins (robots/llms.txt/auth.md/api-catalog) — v1.0.x–v1.1.2
- [x] Deployment-infra chain on the home k3s cluster — CLOSED 2026-12-02 (MCP server repair, bridge, NetVisor live at 192.168.1.125:30081)
- [x] Smart Hybrid architecture, scapy fallback, Windows pcap unlink guard, legacy checklists — superseded by real-world prod use
