# Session Log

Running log of work sessions. Each entry summarizes what was done and what's planned next.
Read this file at the start of every session for context.

⚠️ **GOTCHA (2026-11-12, post-close):** the session-close agent switched the repo
checkout to `main` to commit logs — while the dev Vite server was running on the
UNMERGED `feat/ai-chat`. Disk changed under Vite → the AI button "disappeared"
from the user's browser. Nothing was lost (feature lives on the branch). RULE:
before session-log commits, note the current branch; if an unmerged feature
branch is checked out with dev servers running, switch back to it afterward —
and never interpret a "disappeared feature" as lost work before checking
`git branch --show-current`.
---

## 2026-12-30 — #102 GA4 fixed (Arguments queue + static /ga4.json + non-blocking boot); v1.19.2 shipped

> Backend-owned orchestration session; full story in the BE session log.

- **#102 (`8271d58` + review fixes `ca89cbc`, merged; board Done).**
  Root cause: gtag bootstrap pushed plain Arrays — gtag.js ignores them and
  sent zero collect hits since v1.13.0; fixed to push `arguments` object with
  a regression test. Boot no longer awaits `/config` (renders immediately;
  fetch has 5 s timeout + one bounded retry; `Root` no longer remounts —
  `GoogleOAuthProvider` lives inside `LoginModal`). Demo GA4 initializes from
  static `/public_html/ga4.json` (uploaded by FTP deploy from the CI secret,
  offline-capable during backend throttle); `/config` `ga4MeasurementId`
  remains fallback; unset/malformed secret uploads OFF config.
- **Tests/verification.** New `analytics.test.ts` (16) + `boot-config.test.ts`
  (10); FE full suite 131 passed, tsc clean, `build:prod` OK; headless E2E
  with hung config emits GA4 collect 204. Contract, README, deployment docs,
  gotchas and TODO operational rule synced.
- **Release.** v1.19.2 tag `b812b37`, run 52764124797 ALL GREEN; user
  confirmed GA4 Realtime active user after release. Docs-only release commit
  on main; no FE code change beyond #102.

## 2026-12-22 (addendum) — v1.19.1 released (#101 backend-only fix), demo serves 1.19.1

> Backend-owned orchestration session; full story in the BE session log.

- **Done.** Release commit `2cc908a` (`CHANGELOG.md` v1.19.1 +
  `APP_VERSION = "1.19.1"`), tag `v1.19.1` pushed after user OK. Run
  51153164814: Gates ✓ (FE tsc + vitest included), Build ✓, GitHub
  Release ✓, FTP deploy ✓, Docker push ✓; Smoke test still in progress
  at close (direct `/backend/api/config` probe returned `1.19.1` after
  the panel restart). No frontend code changes; frontend rebuilt and
  redeployed. No migrations, no agent binary change.
- **Branch state.** `main` @ `2cc908a`, pushed; origin holds `main` + tags.
- **Next.** Confirm Smoke green on run 51153164814; #62 GA4 Realtime
  check; boot `/config` retry candidate needs priority.

## 2026-12-22 — Triage/demo QA; #55 QA complete + closed; #101 backend blob fix; #58 narrowed to TLS keylog

> Backend-owned orchestration session; full story in the BE session log.

- **Done.** Demo QA verified via scripted browser on `1.19.0` (Scapy
  mode): upload, Errors/retransmissions, New hosts 30 s, node click #92
  (`30 of 37` -> Load more `37 of 37`), raw frame bytes `951 B`, graph
  resize #93/#94 (cy matches container 845x906 then 585x786); packet
  detail Show-all covered by unit tests. #55 manual QA completed and
  closed Done (anonymous cookie HttpOnly, logged-in upload, invalid-file
  HTTP, anonymous startup cleanup). #101 (`bf35ed2`) merged from the #55
  QA finding; backend full suite 1057 passed / 93 skipped, ruff clean.
  #62 refreshed with the triage comment; #70 closed completed (#54 stays
  2027); #58 narrowed to TLS keylog file only, 2027.
- **GA4 finding (follow-up candidate, NOT filed — needs priority).** Clean
  normal-UA `/config` 200 loads gtag.js `G-XXXXXX`; the shared demo
  host intermittently throws LiteSpeed 429 / hangs API requests and
  `boot()` fetches `/config` with no retry, so analytics can silently fail.
  Candidate: retry boot `/config` on 429/5xx/network errors. User still to
  verify config 200 / adblock / GA4 Realtime.
- **Reviewer notes (non-blocking, not filed).** Corrupt blob from older
  versions not reclaimed on blob-hit fallback; #101 tests Windows-only
  fail-before/pass-after; no test locking no Set-Cookie on anonymous
  failed upload.
- **Gotchas.** Visible user browser = T3 preview browser
  (`preview_*` tools), not OpenCode `browser.*`; board status via T3
  tracker tools (`gh project` PAT-blocked); never QA on the main checkout
  (worktree + branch first).
- **Branch state.** `main` @ `bf35ed2`, pushed; origin holds only `main`;
  QA/fix worktrees removed. No release tag or deploy.
- **Next.** Boot `/config` retry candidate (needs priority), #101
  reviewer follow-ups, #54 2027, #62 user actions.

## 2026-12-22 — Branch cleanup: 103 merged remote refs deleted; remote branches now deleted at squash-merge

- **Cleanup.** Audited all 103 `origin/*` work branches: every one was
  already merged into `main` (90 by ancestry / exact squash patch-id; 13
  patch mismatches confirmed merged under issue commits because the squash
  included review fixes; 3 partials merged too). Zero unmerged parked
  branches existed on origin (#58 `feature/packet-decryption` was already
  reset to main tip, 0 ahead). Deleted all 103 remote refs + pruned; origin
  now holds only `main` (verified via `git branch -r` and GitHub branches API).
- **Convention updated (2026-12-22).** After squash-merge delete the branch
  locally AND on origin (`git push origin --delete <name>`); origin holds
  only `main` + intentionally parked branches under `parked/<name>`.
  Docs synced: `AGENTS.md`, `.opencode/knowledge/workflows/workflows-gotchas.md`,
  `.opencode/agents/netvisor.md`, frontend TODO operational rule,
  `.opencode/command/release.md` bookkeeping. Supersedes the legacy
  `archive/<category>/<name>` / "never delete merged branches" rules.
- **Branch state.** Docs-only branch `docs/branch-lifecycle-prune`
  squash-merged to `main`; local + remote branch deleted after merge.

## 2026-12-21 (addendum 5) — #100 insight parsing FE fix + v1.19.0 SHIPPED on demo

> Backend-owned orchestration session; full story in the BE session log.

- **Done.** #100 `9387376`: DroppedIntent.intent typed unknown +
  `droppedIntentLabel` JSON.stringify rendering + test (105 FE tests at
  gate). FE verified tsc/vitest/build clean; #100 board Done.
- **v1.19.0 released** (`cd8402a` + CI test fix `7699dfe`, tag v1.19.0):
  pipeline all green, demo serves 1.19.0 after panel restart. Includes all
  FE work since v1.18.0: #40 #43 #53 #91 #92 #93 #94 #95 #96 #98 #99 #100.
- **Next.** #62 user triage (demo/local PC; no cluster); #54 2027.

## 2026-12-21 (addendum 4) — #99 analyze-into-chat FE + tracker (visual pass accepted)

> Backend-owned orchestration session; full story in the BE session log.

- **Done.** #99 `90d8f4b`: analyze API sends JSON `{chat_id}`; ai.store
  `runAnalysisTurn` opens chat panel + optimistic user line + assistant
  answer with usage/insights + adopts returned chat_id for continued
  chatting + shared highlight/rate-limit; aiAnalysis.store routes into chat
  with #98 gate/loading/concurrency; `AIAnalysisPanel.tsx` deleted + mount
  and 4 dead i18n keys removed; explain packet stays inline; tests
  aiAnalysis.store.test.ts (7), ai.api.test.ts (2), AIAssistantPanel/
  NodeDetails extended (100 total). Reviewer PASS/PASS-WITH-NOTES.
- **Tracker:** #56 and #97 (visual pass) closed Done per user; #58/#55
  confirmed 2027.
- **Next:** #62 release approval / demo triage; review note candidate:
  clear AI chat state on session switch.

## 2026-12-21 (addendum 3) — #53 post-completion flow + #98 AI icon/key gating

> Backend-owned orchestration session; full story in the BE session log.

- **Done.** #53 `8be3cab`: terminal MissionDetail capture summary + 3 buttons
  (Show captured traffic / Export anchor / Start new capture resetting
  composer via resetComposer); EN/PL keys; MissionDetail.test.tsx (5).
  #98 `da023cc`: Sparkles icon for Analyze node + all analyze/explain
  triggers; `selectAiReady` gate (enterprise/personal, loaded, not
  signedOut) + `aiActionNeedsKey` hint EN/PL + eager load/identity-change
  reload/logout reset in App; aiAnalysis.store + PacketDetails guards;
  AIAssistantPanel/ai.store tests added (88 total at gate).
- **Review rounds on #98:** three (anonymous 401 reset loop + masked title
  hint -> sign-in reload gap -> PASS).
- **Verification.** tsc 0, vitest 88 passed (16 files), vite build clean.
- **Next.** #97 visual pass (user; local dev stack running on :5173/:8000),
  #62 user actions/release approval.

## 2026-12-21 (addendum 2) — #56 split into #93-#97; #93-#96 deterministic FE polish merged

> Backend-owned orchestration session; full triage story in the BE session log.

- **Done.** #93 `948b240`: `use-cytoscape-resize.ts` (ResizeObserver,
  rAF-debounced cy.resize, window fallback, null-safe zoom handlers, 4
  tests). #94: `formatPacketLength` raw frame bytes, `formatCompactCount`
  carry handling, PacketList timestamp width / port-less endpoints,
  PacketDetails hex offset width. #95: PacketTable Load more fallback +
  generation/loadingMore stale guards + explicit page + localized states;
  PacketList/PacketDetails localized + filter-aware empty + Retry; 17
  EN/PL keys. #96: LayerSection 16-field cap + Show all N / Show fewer.
  Tests: PacketTable.test.tsx (5), PacketDetails.test.tsx (6),
  use-cytoscape-resize.test.tsx (4), PacketList +3, format +2.
- **Verification.** tsc 0, vitest 61 passed (13 files), vite build clean;
  reviewer PASS/PASS-WITH-NOTES.
- **Next.** Only #97 remains under #56 (user visual triage — local PC or
  demo; no cluster). Demo release of unreleased changes awaits user OK.

## 2026-12-21 (addendum) — #91 FE: "New hosts" quick filter (30 s window)

> Backend-owned orchestration session; full story in the BE session log.

- **Done.** #91 `3152a12`: `newHostsWindowS` in `filters` (default null),
  threaded through `fetchPackets`/`fetchPacketEndpoints` (`new_hosts_window_s`),
  App graph pruning, PacketTable, PacketList, `activeFilterCount`; "New
  hosts" recipe (UserPlus, toggles 30 <-> null, expression
  `new_hosts_window_s == 30`, trashcan/clear-all/badge); EN/PL
  `presetNewHosts*` copy polished; TopologyFilters/ui-store/use-graph-state
  vitest extended (41 tests total).
- **Verification.** tsc 0, vitest 41 passed (10 files), vite build clean;
  reviewer PASS/PASS-WITH-NOTES; backend 1117 passed.
- **Next.** Sanding the Edges remaining: #56 (FE UX polish cluster — needs
  scoping).

## 2026-12-21 — Sanding the Edges FE: #40 + #43a filter UI + #92 P1 node packet list fixed

> Backend-owned orchestration session; the full batch story (5 issues, gates,
> gotchas) lives in the BE session log, same date. Session constraint: no
> local k3s cluster deploys; local PC tests + demo updates only.

- **Done.**
  - **#40** `1dceb3a` (ux/agent-idle-last-seen): offline agents with
    `last_seen_at` show localized "Idle — last seen …" hint instead of flat
    Offline; `relativeTimeParts` neutral buckets in `lib/format.ts` mapped to
    EN/PL templates (`agentStatusLastSeen*`, singular day), localized
    datetime tooltip; AgentCard.test.tsx (6) + format tests. First gate FAIL
    (PL mixed-language "3m ago") → fixed, re-review PASS.
  - **#43a FE** `05b1227` (feat/errors-retransmissions-filter): `analysis`
    threaded through api/store/graph pruning/PacketTable/PacketList/filter
    count; "Errors / retransmissions" quick-filter recipe (RefreshCw icon,
    disabled without TCP, applied expression); EN/PL `presetRetransmissions*`;
    TopologyFilters.test.tsx (3) + store/hook tests.
  - **#92** `7d674ea` (fix/node-packet-list-large-captures, P1 bug):
    NodeDetails now passes `ip` + `ipDirection="any"`; PacketList owns its
    scroll container, adds localized Load more button + explicit page state
    + generation/duplicate-load guards; EdgeDetails wrapper fix; api exposes
    `ipDirection`; contract documents `ip_direction`. First gate FAIL
    (locale-dependent test assertions -> en-US CI) → fixed with computed
    `toLocaleString()`, re-review PASS.
  - **Docs:** README quick-filter preset list + PL copy (`49b1f45`);
    docs/viz diagrams 01/05 refreshed for the analysis filter (`41addbf`).
- **Verification on merged main:** FE `tsc --noEmit` 0, `vitest run` 36
  passed (10 files), `vite build` clean; backend full suite 1041 passed
  (reviewer at #43a gate).
- **Branch state.** main synced; all work branches squash-merged and local
  branches deleted (remote refs kept). Everything since v1.18.0 unreleased.
- **Next.** Sanding the Edges left: #56 (FE UX polish cluster — needs
  scoping), #91 (new-hosts quick filter — semantics TBD). Review candidates:
  EdgeDetails reverse-direction packets; activeFilterCount omits flags/time.

## 2026-12-17 (late night) — Sanding the Edges FE slices: #90 + #41 merged

> Backend-owned orchestration session; full batch story (11 issues, 6
> worktree streams, gates) lives in the BE session log, same date.

- **Done.** #90 `80a0cb8`: resolveAnchorEpoch returns epoch seconds
  (midnight/1000 + clockSec) + updated/new tests. #41 `af16b6d`: formatBytes
  consolidated into src/lib/format.ts (NINE copies removed, 12 consumers) and
  CapturePage (896 lines) split into MissionComposer.tsx + CapturePageHeader.tsx
  + use-mission-composer.ts hook (487 lines left); format.test.ts added.
  #77 `87e81fe`: EN/PL tooltips on the capture byte counters (applied vs
  received wording).
- **Verification.** merged main: npx tsc --noEmit exit 0; npx vitest run 19
  passed; npx vite build exit 0 (chunks: index 456.86 kB, cytoscape-core
  435.38 kB, NetworkGraph 182.02 kB, vendor-react 189.63 kB — no warning).
- **Branch state.** main synced; all worktrees removed; branches deleted.
  Post-v1.17.1 FE work (#64 #59 #90 #41 #77 tooltips) unreleased.

## 2026-12-17 (night) — Attic FE slices: #64 code splitting, #59 vitest gate, #90 filed

> Backend-owned orchestration session; the full story (release v1.17.1, the
> Attic sweep, gates, gotchas) lives in the BE session log, same date.

- **Done.**
  - #64 `d490d77` (refactor/cytoscape-code-splitting): React.lazy + Suspense
    around NetworkGraph in both importers (App, MissionLiveView) with EN/PL
    `loadingGraph` fallback; Vite 8/rolldown codeSplitting groups
    `vendor-react` + `cytoscape-core`; initial JS 1,260.54 kB -> ~644.5 kB,
    lazy NetworkGraph 182.02 kB + cytoscape-core 435.38 kB; the >500 kB
    warning is gone (no chunk-size limit override). Two-axis gate PASS.
  - #59 `770142f` (feat/fe-test-framework): vitest 4.0.18 + jsdom 26 +
    @testing-library/react 16 + jest-dom 6 (pinned for the Node 20 CI
    runner); vite.config `test` block + `src/test/setup.ts`; scripts
    `test`/`test:watch`; 17 starter tests in 5 files (lib helpers, ui store,
    use-graph-state hook, SessionRenameInput component); release Gates job
    renamed `Gates (ruff + pytest + tsc + vitest)` + `npx vitest run` step.
    ESLint decision: skipped (optional; tsc strict stays the type gate).
    Gate PASS/PASS-WITH-NOTES. Note: vitest 4.0.18 nests Vite 7 (app builds
    on Vite 8) — future ^4.1.x bump dedupes.
  - #90 filed (bug, P2, Sanding the Edges): pre-existing `resolveAnchorEpoch`
    ms/s mix in `src/lib/time-filter.ts` found while writing #59 tests; the
    pinning test is annotated KNOWN PRE-EXISTING BUG (fix: midnight/1000 +
    clockSec + tests).
  - #61 closed NOT PLANNED (user: desktop/enterprise tool, no mobile).
    #57 closed NOT PLANNED earlier. The Attic is empty.
- **Verification.** #64: tsc exit 0, vite build exit 0, chunk list as above,
  no warning. #59: vitest 17 passed (5 files), tsc exit 0, vite build exit 0
  (chunks unchanged), npm ci --dry-run ok.
- **Branch state.** main synced; all branches squash-merged, local branches
  deleted (remote refs kept). Post-v1.17.1 FE changes (#64, #59) are
  unreleased — the next release round picks them up.
- **Next.** Sanding the Edges (18 open; quick wins #90, #88); release round
  for the five post-1.17.1 fixes.

## 2026-12-17 — Plumbing & Wires FE slices (AI analyze UI + host tooltips)

> Backend-owned milestone session; the full milestone story (7 issues,
> gates, gotchas) lives in the BE session log, same date.

- **Done.** Two FE slices shipped through the two-axis gate:
  - #45 FE `cbea7fe` (feat/ai-analyze-ui): analyzeSession/Stream/Node +
    explainPacket API calls, new `AIAnalysisPanel` + `aiAnalysis.store`
    (own panel, never the chat store), new `panelShared.ts`/`markdown.ts`
    extractions shared with the chat panel, triggers in the AI panel
    header / stream-focus row / NodeDetails / PacketDetails, EN+PL i18n
    (incl. fixing the pre-existing hardcoded drag-to-resize title),
    error UX per contract (401 sign-in, 429 Retry-After, 403 detail).
  - #49 FE `6b2b88c` (ux/host-tooltips): hand-rolled Cytoscape hover
    tooltip overlay (no new dep; cleared on pan/zoom/layout/destroy),
    "Google device (conf 0.7)" + "known as laptop-01 (DHCP, conf 0.9)"
    copy, NodeDetails hostname-evidence section, `lib/host-evidence.ts`
    helpers, EN+PL; null-guarded for pre-#49 cached topologies.
- **Verification.** Both slices: `npx tsc --noEmit` exit 0 + `npx vite
  build` clean in their own worktrees; NodeDetails.tsx conflicted between
  the two parallel FE branches at merge (both intents kept by hand) and
  the merged tree was tsc+build-verified before the squash.
- **Gotcha.** Two parallel FE agents on SEPARATE worktrees still collided
  at the FILE level on merge (NodeDetails/i18n) - not a checkout problem,
  but plan FE slices that touch shared detail surfaces sequentially or
  expect hand-merges.
- **Branch state.** main @ `cbea7fe`, clean, synced; all six milestone
  worktrees removed; merged local branches deleted per convention.

## 2026-12-16 (evening) — v1.16.4 shipped; capture UX rounds + manifest read-only


> Backend-owned release session; full story (stage completion, lab
> cluster upgrade, incident root cause, gotchas) lives in the BE session
> log, same date.

- **Done.** FE code shipped tonight: manifest view/approve modal (#52,
  merged `5a04318`), per-host stop buttons in task rows (#32 FE slice,
  merged `62beb1d`), mission-level stop button removed from the detail
  status card, mission status card hidden while the mission is live
  (live graph + hosts only), top-bar Start mission / STOP ALL pair with
  the Start button submitting the composer form (same validation; the
  in-card START removed), and red highlighting of missing required
  fields (capture name + host selection). **User security decision:
  manifests are read-only in the UI** (`ux/manifest-view-only`, merged
  `a32c633`); updates are a server-side API step only.
- **Verification.** Every round: `tsc --noEmit` exit 0 + `vite build`
  clean + two-axis review gate + live cluster rollout verified (pod
  Running, frontend HTTP 200) — four image rollouts to the lab cluster
  tonight, each hard-refresh-verified by the user.
- **Gotcha.** Parallel FE agents on the shared checkout collided
  (branch switched mid-task); the combined tree was verified by both and
  committed transparently — future FE tasks get their own worktree.
- **Branch state.** `main` synced; demo cluster (lab) current with main.

## 2026-12-16 — v1.16.3 shipped (test/CI-only patch)

> Backend-owned release session; full story (stage-2 completion: #67
> closed, #42 parity harness, #38 runtime audit, v1.16.3 tag) lives in
> the BE session log, same date.

- **Done.** No FE code changes. Housekeeping: fully-merged local branches
  deleted per the post-squash-merge rule (incl. `feat/packet-decryption`
  = parked #58; origin refs remain, #58 stays open in The Attic).
- **Branch state.** `main` @ release commit `17fe7b4` + memory docs
  commit, clean, synced. Demo verified 1.16.3.

## 2026-12-15 — v1.16.2 shipped (FE-relevant slice)

> Backend-owned release session; the full story (v1.16.1 CI gate failure →
> #38 test isolation → v1.16.2 ship + demo verification) lives in the BE
> session log, same date.

- **Done.** No FE code changes this session. The shipped v1.16.2 demo now
  serves the sessions-API `credentials: include` fix (`d3f1502`, #5,
  2026-12-14). FE TODO: #60 marked Done — stale bb worktrees
  (`thr_ajmmnr2qb9-1` / `thr_dp3hwb58ua-1`) + stray `docs/viz/diagrams.html`
  cleaned and closed 2026-12-15 (`1abe5ec`).
- **Branch state.** `main` @ `1abe5ec` + this close-out docs commit, clean,
  synced with origin. Leftover fully-merged local branches
  (`feat/packet-decryption` = parked #58, `ux/isolate-to-quick-fill`,
  `ux/packet-focus-marker`) are deletion candidates; nothing unmerged, so
  no dev-server branch-switch risk this close.

## 2026-12-14 — Project agent inventory

- Reviewed the seven repository Codex role definitions in `.codex/agents/` and their OpenCode counterparts in `.opencode/agents/`.
- The Codex definitions were untracked in the local `main` checkout. This session made no application, issue, release, or deployment changes.
- Sandboxed `gh` failed before receiving an HTTP response. With approved network access, GitHub accepted the stored fine-grained PAT for `Byku98` and allowed NetVisor repository reads. GitHub rejected the roadmap GraphQL request because fine-grained PATs do not support user-owned Projects.

## 2026-12-14 — Local Codex configuration

- Added NetVisor Codex role definitions and a bootstrap section in AGENTS.md. Codex loads the project and global guidance and discovers project-viz.
- The deployment MCP endpoint is configured but its bridge did not accept connections on port 8931. GitHub rejected the active local PAT with HTTP 401, so roadmap access was not verified.
- The changes are local and uncommitted on main. No app, issue, release, or deployment work was performed. The desktop project still needs to be added from this folder.

## 2026-12-14 (evening) — sessions-API `credentials: include` fix shipped with #5 (d3f1502)

> FE-relevant slice of the evening orchestrator session; the full
> story (vendor PoC package → issues #75–#81, milestone tiering, the
> #5 backend work) lives in the BE session log, same date.

**Done:**

- **Sessions-API calls now send `credentials: "include"`** — the only
  FE change this session, inside the #5 merge `d3f1502`:
  `deleteSession` / `renameSession` / `fetchSessions` in
  `netvisor-frontend/src/api/sessions.api.ts`. Explicit-documentation
  on same-origin; needed for cross-origin deployments now that
  `DELETE /api/sessions/{id}` enforces auth.
- `fetchSessionTopology` + packet-endpoint calls deliberately left
  as-is — those backend endpoints are still unauthenticated (follow-up
  issue pending user OK).

**Style note for later:** `sessions.api.ts` is now mixed-style (3 of 9
fetches explicit) — unify once the packet endpoints gain authz.

**Gates:** FE green (tsc + build, exit 0).

**Branch state:** main @ `ded6fac` + this close-out docs commit,
clean, synced with origin.

---

## 2026-12-13 — Wave-2 FE slice (#28) shipped LOCALLY + Export action + `ux/capture-host-selection` MERGED (rides the big orchestrator session: Wave 1 + v1.15.0 released + Wave 2 local)

> Orchestrator session (FE-relevant slice). The full campaign story —
> GitHub issues #8–#31, the v1.15.0 release, the Wave-2 backend —
> lives in the BE session log, same date.

**Done:**

- **`ux/capture-host-selection` MERGED (`34f64b4`)** — closes the
  2026-12-09 story: review gate ran (two rounds, PASS-WITH-NOTES),
  squash-merged, and the local cluster was REDEPLOYED on the merged
  main image (the "cluster runs an unmerged branch image" warning is
  resolved; byte-verified via the served asset hash).
- **Export action in My Sessions rows** — rides the backend
  session-export merge `5ab81ba` (`GET /api/sessions/{id}/export`,
  owner-only 404 semantics). User tested locally ("works great").
- **#28 pre-flight + armed-state UI (`6fc19fb`, LOCAL ONLY)** — with
  the two-phase synchronized start backend (#16/#29): pre-flight
  panel with per-host reasons, Armed/awaiting-start labeling, caps
  consumption (hosts 10, per-task max_bytes from `/api/config`).
  FE gates green (tsc + build). NOT pushed — Wave 2 stays local until
  the user decides.

**Open / next:**

- **Manifest-approval UI affordance still OPEN** — the API shipped
  (#14, `cfcd8c9`: `PUT /api/capture/agents/{cn}/manifest`) but the
  FE has no surface for viewing/approving an agent's manifest yet.
- Branch state: main @ `6fc19fb`, 3 commits ahead of origin/main —
  push held per user instruction; the next release (v1.16.0) carries
  the FE slice + a rebuilt agent binary.
- Post-completion mission flow: still NEEDS USER THINKING (2026-12-08
  item below, unchanged).

---

## 2026-12-09 — PER-HOST CAPTURE SELECTION on `ux/capture-host-selection` (STILL UNMERGED) — live-verified on the cluster, user approved

> Feature session (orchestrator). User need: choose WHICH hosts
> trigger capture — until now a mission composed a task for EVERY
> registered agent (CapturePage mapped all agents). The backend
> `POST /capture/missions` already accepts an arbitrary subset via
> `tasks: [{agent_cn, ...}]` — this was a FE-only gap.

**Done (2 commits on the branch, off main @ 52ab7a8):**

- `82f30ed` — per-host include selection + slim agent rows.
- `dd76d90` — always-visible dropdowns + status at far right.
- Files: `CapturePage.tsx`, `AgentCard.tsx`, `i18n.ts` (+1 new key
  pair EN/PL). `MultiSelectDropdown` gained `disabled` + `leading`
  props.

**Settled UX:**

- Default NONE selected; only online agents selectable (offline/
  unknown disabled + tooltip).
- Select all / Clear all (online-only union) + n/m counter.
- A selected host with no picks = capture_all:true (semantics
  unchanged).
- Submit gated on ≥1 selected online host (`captureSelectAgent` key
  rewritten).
- An included host that flips offline stays selected with an amber
  "skipped until online" note.
- Selection survives refetch (Set keyed by agent_cn).

**Verification:** tsc + vite build green (orchestrator ran
`npm run build` twice). DEPLOYED twice to the local k3s cluster via
the stage-2 flow and live-verified by served asset hash
(`index-zx2bwJwk.js`, then `index-DDNmwgh6.js` after dd76d90). User
approved the result ("ok now i got it").

**Remaining:** pre-merge review gate + squash-merge of
`ux/capture-host-selection` + REDEPLOY the main image to the cluster
(the cluster currently runs the unmerged branch image,
v1.14.7-content).

**Branch state:** `ux/capture-host-selection` unmerged (2 commits,
LOCAL ONLY — no upstream push yet; push when the review gate runs);
main @ `418617e`, 3 commits ahead of origin — push pending user OK.
No other FE branches in flight; parked: `feat/packet-decryption`,
`ux/isolate-to-quick-fill`.

**Next:** review gate → merge → rename to
`archive/ux/capture-host-selection` → redeploy main to the cluster.

---

## 2026-12-07/08 — CAPTURE COMPLETION UX ROUND (6f18948) + reason-only session filename rides along — cluster now live on main

**Done:**

- **`6f18948` ux(capture) — completion UX round** (user feedback):
  - ONE "Browse captured traffic" CTA — both instances removed from
    `MissionLiveView`; the single button lives in the mission-detail
    status card; the missions-list "Open" is untouched.
  - "New mission" button only in terminal states.
  - `completed` chip recolored blue → emerald.
  - Files: `MissionDetail.tsx`, `MissionLiveView.tsx`,
    `capture-status.tsx`.
- **Rides along (backend `aeef309`):** the finalized session filename
  now carries the REASON ONLY — the `[mission id8]` mission tag is
  dropped; the dedup ladder (bare → +date → +date+time) is kept and
  historical tagged names still peel in dedup. api-contract.md
  synced; backend 523 tests + ruff green. The review-waived dedup
  edge lives in the backend TODO.
- **NEW in FE TODO: "Post-completion mission flow — NEEDS USER
  THINKING (2026-12-08)"** — what should happen in the mission detail
  view after a mission completes is an open product question; DO NOT
  design until the user brings their thinking.

**Live verification:** two full cycles of the new latest-only deploy
flow put main @ `7768f2a`'s code on the cluster (both fixes above
included); `/api/config` serves 1.14.6 (no version bump on main);
identity proven via pod `imageID`. Deploy story + gotchas (incl. the
`crictl rmi --prune` pause incident) in the BE log.

**Branch state:** main @ `7768f2a` (+ this docs commit), pushed to
origin; no FE branches in flight; parked: `feat/packet-decryption`,
`ux/isolate-to-quick-fill`.

**Next:** post-completion mission flow once the user brings their
thinking; a11y of the capture dropdowns (Esc global, arrows) remains
the standing open FE item.

---

## 2026-12-04 - REPO-WIDE DOCS/TOOLING: GitHub-native diagram docs on docs/viz-github-svg-pages (pushed, NOT merged) + project-viz skill v4

> **CLOSE-OUT (same day):** squash-merged to main as `cc189f7`; local branch
> renamed `archive/docs/viz-github-svg-pages` (remote untouched); stray
> gitignored diagrams.html deleted from disk; memory TODO closed. Skill v4
> verified. Branch state note below is historical - work is ON MAIN now.

No FE app code this session - docs/tooling work, repo-wide (closest stack
logged here since the backend is untouched).

**Done:**

- **GitHub-native diagram docs shipped on branch
  `docs/viz-github-svg-pages`** (4 commits, pushed to origin, clean
  tree):
  - `diagrams.json` updated to the 2026-12-04 set (agent merged
    873bdff, mission service slice 1/4) - cherry-picked from
    `feat/capture-mission-service` (that branch untouched).
  - `docs/viz/DIAGRAMS.md`: 10 diagrams as themed embedded SVGs +
    notes + legend swatches + collapsible mermaid sources; verified
    sources match diagrams.json byte-for-byte.
  - `docs/viz/svg/`: 10 diagram SVGs (mermaid-cli, white bg, same
    theme as the old HTML sheet) + 4 legend swatches.
  - `docs/viz/build_svgs.py`: committed regenerator (reads
    diagrams.json); win32 quirks in Gotchas below.
  - README: hero link + Documentation & Diagrams section.
- **OWNER DECISIONS:** keep ONLY the GitHub-rendered version; the
  interactive/Pages layer removed (workflow, docs/index.html,
  build_html.py deleted). `diagrams.html` remains a gitignored build
  artifact (a stray old copy may exist on disk in docs/viz/).
- **GitHub Pages: NOT enabled, not needed anymore** (owner dropped the
  interactive version).
- **project-viz skill (user-level,
  ~/.config/opencode/skills/project-viz) rewritten to v4
  STYLE_VERSION:** renders diagrams.json -> svg/*.svg + DIAGRAMS.md
  (GitHub-native, no HTML). render.mjs + refresh.mjs updated, SKILL.md
  + data-schema.md rewritten. Verified end-to-end on the NetVisor
  diagrams.json into a temp dir (all 10 SVGs, MD matches JSON, GitHub
  anchors correct).

**Gotchas:**

- `build_svgs.py` on win32 needs `shell=True` for npx and a
  MERMAID_EXECUTABLE fallback - chrome-headless-shell DLL-crashes
  (0xC0000142) on this machine; point it at the real Chrome path.
- `feat/capture-mission-service` still holds HALTED WIP (mission
  service slice 2) - separate workstream; do not touch it from docs
  work.

**Branch state:** `docs/viz-github-svg-pages` checked out at close,
tree clean, = origin, NOT merged. `main` untouched.
`feat/capture-mission-service` parked with its WIP.

**Next:**

- Owner reviews the branch on GitHub, then squash-merge
  `docs/viz-github-svg-pages` to main (docs-only, code-review gate
  exempt); afterwards rename the local branch to
  `archive/docs/viz-github-svg-pages`.
- Separate workstream: mission service slice 2 WIP on
  `feat/capture-mission-service` (backend contract for
  `feat/capture-live-ui` - the FE branch stays blocked until it
  lands).

## 2026-12-05/07 — LIVE CAPTURE UI SHIPPED (Branch 3) + 3 UX rounds z live-testingu na k3s klastrze

**Shipped:**

- **Branch 3 `feat/capture-live-ui`** — merged to main (46de066, squash
  z 4 commitów: milestone A Capture page + missions list + stops,
  backend GET /api/capture/agents, milestone B live view SSE + merged
  growing graph). Review gate: Standards+Spec PASS-WITH-NOTES; fixy w
  27f0456 (mock DEV-hard-gate, inline duplikaty, status union narrowing,
  kanoniczny zbiór stanów terminalnych). Release v1.14.0→v1.14.2.
- **v1.14.4 flow polish (user feedback round 1):** Live Capture z
  każdego widoku (persistent top-bar button — **user korekta: wpis w
  menu ZAWSZE widoczny** zamiast przycisku, także na stronie Capture);
  CTA „Przeglądaj przechwycony ruch" (duży, w banerze terminalnym +
  karcie + wierszach misji, realna nawigacja przez onLoadSession);
  „Nowa misja" w detalach misji + composer obok terminalnych; stop-
  buttons unified (szary ghost-box na zakończonych misjach zniknął).
- **v1.14.5 round 2 (user feedback):** „Moje sesje" dostępne z nagłówka
  Live Capture; pole „Powód" → **„Nazwa przechwytywania"** (placeholder
  „oznaczy powstałą sesję"); **one-capture-at-a-time** (composer start
  gated przy nieterminalnej misji usera — bursztynowy hint, pola
  edytowalne); stop-buttons **TEXT-ONLY** (ikony usunięte per user).
- **v1.14.6 backend pod spodem:** misja z user-stop kończy się
  „completed" (nie „stopped"); `MissionOut.session_filename` — finalna
  nazwa sesji (z datowym dedupem) na liście i w szczegółach misji.
- **v1.14.3 semantics (user decision):** checkbox „capture everything"
  ZNIKONITY — **pusty wybór = przechwytywanie WSZYSTKIEGO** (porty
  puste = bez filtra portów [backend derive capture_all]; interfejsy
  puste = wszystkie zatwierdzone [agent rezoluuje z allowlisty]);
  niezatwierdzone porty/interfejsy widoczne-wyłączone z dopiskiem
  „(niezatwierdzony)".

**Live cluster verification (Chrome, zero console errors):** login
modal bez crasha na deploymentie bez Google OAuth (fix w v1.14.2),
Live Capture page z dropdownami (cni0 wybieralny po rozszerzeniu
allowlisty, down/niezatwierdzone disabled), menu profilu z zawsze-
obecnym wpisem.

**Nauki procesowe:**
- Przy modyfikacji plików z em-dash: EDIT TOOL, nie PowerShell
  Get/Set-Content roundtrip (mojibake â€" + BOM psuje Go JSON).
- `netvisor-agent/bin/` w głównym .gitignore (binarki wchodziły do
  commitów 2× przez `git add katalog` przy build-artefaktach w tree).
- Branch hygiene: nie wycinać nowej gałęzi będąc na innej feature-
  gałęzi (mieszane commity — reviewer wyłapał).

**Pozostałe otwarte (FE):** a11y dropdownów (Esc globalny zamyka
wszystkie, brak strzałek); `text-blue-300` w SelectedRow — słabszy
kontrast na light (pre-existing wzorzec).

---

---

---

## 2026-12-02 — LIVE CAPTURE AGENTS specced (entry 2 of 2 for the date, after the INFRA session): FE branch PLANNED (`feat/capture-live-ui`, P3) — nothing to implement yet

No FE code this session — design-only continuation of the day. The
user-announced "MAJOR new feature" got grilled + specced; the full
22-decision story lives in the BE log (same date).

**Done:**

- **The feature = LIVE CAPTURE AGENTS**: trigger packet capture on
  remote servers from the UI (use case: k8s microservices platforms
  incl. HIGH-RISK MILITARY systems; pcaps NEVER leave the environment;
  NetVisor runs inside the target cluster; agents are Ansible-deployed
  Go binaries on hosts; NV dials agents). 5 grilling rounds, 22
  settled decisions, design APPROVED AND FROZEN (user confirmed
  "perfect"). Canonical spec — single source of truth, committed to
  main @ 26ae594:
  `.opencode/memory/backend/plans/2026-12-02-live-capture-design.md`.
- **FE part = branch 3 of 3: `feat/capture-live-ui` (P3)** — Capture
  page (hosts → interfaces/ports click-path, src/dst IP optional,
  "capture everything" toggle, MANDATORY reason field — user auto-
  filled from JWT, duration dropdown), missions list (own missions
  only), big STOP ALL + per-host stop, live mission view with ONE
  merged growing graph over SSE, orphaned/failed states surfaced.

**Gotchas:**

- **UNBLOCKED 2026-12-05: the backend contract LANDED** — Branch 2
  `feat/capture-mission-service` COMPLETE + review-gated @ 7f5b778
  (merge pending user sign-off; api-contract.md now has the full Live
  capture section: mission endpoints, SSE event shapes, state
  machine). Next FE session: cut `feat/capture-live-ui` from main
  AFTER the squash-merge, implement per the frozen spec + FE TODO.
- The spec is FROZEN — implement it as written; do not re-litigate
  settled decisions.

**Branch state:** main @ 26ae594 (+ this docs commit), synced with
origin, clean. `feat/capture-agent` (backend branch, empty, ready for
Phase 1) is checked out locally. No FE branches in flight; parked:
`feat/packet-decryption`, `ux/isolate-to-quick-fill`.

**Next:**

- Wait for the P2 backend contract (mission API + SSE + wire-protocol
  doc) → then implement `feat/capture-live-ui` per the spec section
  (also copied into the FE TODO).

---

## 2026-12-02 — INFRA SESSION (no FE code): NetVisor UI LIVE on the home k3s cluster; deployment MCP toolchain repaired; MAJOR feature announced for next session

No frontend code this session — pure ops/infra (full story in the BE
log). FE-relevant outcomes recorded here because the next session
starts a MAJOR new feature.

**Done:**

- **NetVisor UI is LIVE on the home k3s cluster** —
  http://192.168.1.125:30081 (UI + API same origin; /health verified
  200). Served by the all-in-one image `tbyczek/netvisor:latest`
  (v1.13.1 at deploy time, imagePullPolicy Always) in namespace
  `netvisor` (Deployment 1/1 Running, Service NodePort 30081, PVCs
  netvisor-db 1Gi + netvisor-captures 5Gi). Manifests = repo
  deploy/kubernetes/*.yaml uploaded via the MCP server to
  /opt/cicd/netvisor/k8s/; NodePort instead of ClusterIP and
  50-ingress skipped per user decision. The 133-day-old
  `netvisor-frontend` deployment/service (squatting NodePort 30080)
  was DELETED with user approval.
- **Deployment MCP server fully repaired (4 root causes: missing
  kubectl, no RBAC, /sse crash-loop, ephemeral /opt/cicd) + an OpenCode
  transport bridge** (supergateway Streamable-HTTP↔SSE on
  localhost:8931, wired into opencode.jsonc as mcp "deployment") —
  future frontend deploys to the cluster are now ONE MCP `deploy`
  call; rollback/logs/status tools all work. Image pinned by digest
  sha256:3997741e... (tag :fix2).

**Gotchas:**

- None FE-side. Cross-session notes (BE log): the gateway bridge must
  be RUNNING for the deployment MCP to work in OpenCode (restart it
  after reboot); :latest is what's deployed — pin a release tag for
  reproducible upgrades.

**Branch state:** main clean + this docs commit, synced with origin.
No FE branches in flight; parked: `feat/packet-decryption`,
`ux/isolate-to-quick-fill`.

**Next:**

- **NEXT SESSION — MAJOR NEW FEATURE (user-announced, "next feature
  will BLOW YOUR MIND" — their words): ask the user what it is, then
  start fresh planning/branch per the branch conventions (feat/ ...).**
- Backlog unchanged: UX polish bundle (design/readability pass,
  packet-info formatting, sidebar/packet-detail appearance,
  drill-down states).

---

## 2026-11-29 — ADDENDUM (post-close): v1.13.1 re-run ALL GREEN — prod serves the GA4 ID, tracking LIVE

- Corrected v1.13.1 re-run all 6 jobs ✅; orchestrator curl verified
  `/api/config` → `version 1.13.1` + `ga4MeasurementId G-XXXXXX`
  (restart caught during the smoke window). FE `analytics.ts` defensive
  layers now see a valid ID on prod → gtag.js loads. Remaining user
  eyeball (whenever): DevTools `gtag/js?id=G-XXXXXX` + GA4 Realtime.

---

## 2026-11-29 — EVENING (FE-relevant slice of a joint session): GA4 delivery mechanism CHANGED — CI secret, not panel env; v1.13.1 re-run IN FLIGHT at close

No FE code shipped today — this entry records the FE-visible outcome of the
user-directed GA4 debug + release session (full backend/ops story in the BE
log, incl. the release-run incident and pytest xdist).

**Done:**

- **GA4 "no data yet" DIAGNOSED on prod:** /api/config served 1.13.0 +
  `ga4MeasurementId:""` → the FE correctly did NOT load gtag.js (the
  defensive layers in `src/lib/analytics.ts` working as designed — empty ID
  means no tracking). Backend was live but the env var never reached it:
  **DirectAdmin panel env vars do NOT reach the Passenger process on this
  host** (user restarted TWICE; NETVISOR_GOOGLE_CLIENT_ID from the same
  panel list IS served — it comes from the server-side /backend/.env).
- **DELIVERY MECHANISM CHANGED to CI** (user decision: "put it in CI/CD via
  GitHub secrets, invisible in repo/image"): repo secret GA4_MEASUREMENT_ID
  → release.yml uploads a one-line /backend/.env.ga4 fragment → backend
  env_file layering (".env", ".env.ga4"). FE contract UNCHANGED:
  /api/config `ga4MeasurementId` → `initAnalytics()` loads gtag.js only on
  a valid `G-[A-Z0-9]+` ID. Demo-only policy preserved — the ID exists only
  in the GitHub secret + the server fragment, never in repo/artifacts/image.
- **RELEASE v1.13.1** (changelog + APP_VERSION, 887f53b on main): first tag
  run FAILED on a wrong-HEAD tag (tagged an agent branch with APP_VERSION
  1.14.0 — the Docker version check caught it); tag re-pointed + force-
  pushed → corrected re-run. ⚠️ **AT CLOSE the corrected v1.13.1 re-run was
  IN FLIGHT** — result NOT seen; prod still served 1.13.0 + empty ga4.
  User: "can't see shit. i have to fix it next time".
- Smoke hardening: release smoke now also greps the config `version` against
  the tag (rides the NEXT release) — a smoke PASS will then mean the
  restarted backend serves exactly the tagged code.

**Process gotcha (recorded in both logs):** shared working tree + background
subagents = HEAD theft — a subagent branch switch caused (a) a commit
landing on the wrong branch and (b) `git tag` tagging the wrong HEAD.
Verify `git branch --show-current` before ANY commit/tag when agents are
live.

**Next (user steps to close GA4):**
1. Check the v1.13.1 re-run result (gh run list). Deploy green → restart the
   app in the DirectAdmin panel.
2. Verify: /api/config serves 1.13.1 + non-empty ga4MeasurementId → DevTools
   Network: gtag/js request with the ID → GA4 Reports → Realtime shows the
   visit (GA4 property stays empty until this lands).
3. Manual /backend/.env edit on the server UNNECESSARY (CI delivers
   .env.ga4); if the user already added the line manually, harmless (same
   value, CI fragment overrides).

---

## 2026-11-27 — ADDENDUM (post-close): GA4 shipped v1.13.0 — PENDING user deploy + Realtime verification; feedback fixes already in v1.10.0

**Done (continuation of the 2026-11-27 session):**

- **GA4 visitor analytics SHIPPED in v1.13.0** (f08240a squash of
  `feat/ga4-analytics`, tag c45d798): FE half = `src/lib/analytics.ts`
  `initAnalytics()` — loads gtag.js ONLY when /api/config serves a valid
  `G-[A-Z0-9]+` ID; 4 defensive layers (older-backend missing field /
  empty string / malformed ID / double-injection guard); wired in
  main.tsx boot() after the config fetch, before React mounts; config
  store mirrors the other fields (no dedicated AppConfig type in
  src/types — the store's AppConfigState IS the typed surface).
  **DEMO-ONLY POLICY (user): the real ID (value redacted from repo) lives only in the
  prod panel env — repo/compose/.env.example/README contain no ID and no
  mention of the variable; self-hosted deployments are zero-trace.**
  No i18n keys (headless feature); no consent banner (user decision).
- **Status: PENDING user steps** (delay expected, user's words):
  v1.13.0 FTP deploy → set `NETVISOR_GA4_MEASUREMENT_ID` in the panel →
  restart → verify gtag/js request in DevTools + GA4 Realtime + version
  1.13.0. Full checklist: FE TODO work order item 1.
- Backend half story in the BE log addendum (v1.12.0 auto-migrations,
  prod recovery). Smoke "failures" of the day = LiteSpeed 429s, tracked
  as issue #6.

---

## 2026-11-27 — MULTI-PCAP UPLOAD UI + SESSION RENAME + NOTICE/BUNDLE UX (v1.8.0–v1.10.0); README overhaul rides v1.11.0 — git-reconstructed close

> **Provenance note:** the closing conversation carried no work content
> — reconstructed from git + the design plan + `gh run` evidence
> (commits 44f23d7..fae6e1c, 2026-11-27). Release/ops story in the BE
> log — ⚠️ prod 500 live at close, user action required.

**Done:**

- **Multi-PCAP upload UI SHIPPED in v1.8.0** (f465e04 — 21 files
  +1809/−224 overall incl. backend; FE: `components/upload/
  UploadPanel.tsx`, `hooks/use-pcap-upload.ts`, NEW
  `src/lib/pcap-files.ts`, `api/pcap.api.ts`, `App.tsx`,
  `stores/config.store.ts`, `types/network.types.ts`, `i18n.ts`;
  feedback fixes 40e6dd0):
  - staged file list: per-file validity coloring + reason, running
    bundle total, upload button shows "Upload N files (X MB)" and
    stays disabled until everything is valid;
  - per-file rename (logged-in; renames persist as the session's
    source files), "already on the platform" notice with a
    per-session Open link, EN/PL i18n throughout;
  - logout returns to the start screen; staged files cleared on auth
    change.
- **SESSION RENAME UI — v1.10.0** (3ac6738, 10 files; FE: NEW
  `components/sessions/SessionRenameInput.tsx`, `MySessions.tsx`,
  `api/sessions.api.ts`, `App.tsx`, `i18n.ts`): pencil icon in My
  Sessions → inline editor (Enter or click-away saves, Esc cancels);
  the session name in the graph header is clickable and editable in
  place — the graph never re-lays-out on rename. Backend PATCH
  endpoint owner-only (BE log); display label only — dedup/source
  files untouched; anonymous sessions cannot rename.
- **NOTICES + BUNDLE-LINE UX — v1.10.0** (4f7e3e4 + f3a6ed3): ONE
  aggregated "N files are already on the platform" message per
  add-batch (per-session Open links) instead of one per file, and
  notices clear on every new add instead of stacking; the live
  "Bundle: X of Y" line sits under the file list with the over-limit
  refusal banner anchored there instead of floating above.
- **README OVERHAUL — v1.11.0** (9df0f46,
  `archive/docs/readme-overhaul`; repo-level docs): Docker as the
  target deployment, demo link (netvisor.tomaszbyczek.pl),
  split-volume storage, full feature/filter/AI documentation.
  Compose volumes split db/captures + migration comment (a16030c).
  CHANGELOG v1.8.0–v1.11.0 + APP_VERSION bumps (0bf5721, 3aec34c,
  df39e48, fae6e1c).
- **FE TODO updated in-session** (336a061): GA4 promoted to TOP
  PRIORITY with the full how-to checklist + the DEMO-ONLY rule
  (tracking runs ONLY on netvisor.tomaszbyczek.pl; the env var is
  never mentioned in compose/.env.example/README).

**Gotchas:**

- **All four release runs' smokes failed — prod 500 verified LIVE at
  close** (health 500, config polls 500/429; likely the unrun
  migration b7c8d9e0f1a2 + panel restart pending). Full story + fix
  path in the BE log. The FE code itself gated clean — the failures
  were smoke-only.
- Two concurrent pipelines (v1.9.0 + v1.10.0 tags pushed 6 s apart)
  hammered the smoke probes → LiteSpeed 429s interleaved (BE log).

**Branch state:** `main` = origin/main (fae6e1c) + tags
v1.8.0–v1.11.0, tree clean, checkout on main (no dev servers running
on an unmerged branch — the header gotcha does not apply). Archived
this session: `archive/feat/multi-pcap-upload`,
`archive/feat/rename-session`, `archive/fix/multi-pcap-feedback`,
`archive/fix/bundle-limit-placement`, `archive/fix/duplicate-notices`,
`archive/docs/readme-overhaul` (+ backend-side
`archive/feat/shared-pcap-store`). Parked: `feat/packet-decryption`,
`ux/isolate-to-quick-fill`.

**Next:**

- P0: prod restore (BE log) → then user-verify multi-PCAP upload,
  rename, notices, bundle line on prod.
- GA4 implementation — TOP PRIORITY per the FE TODO checklist
  (blocked on the user's Measurement ID; demo-only rule).
- UX polish bundle remains: design/readability pass, packet-info
  formatting, sidebar/packet-detail appearance, drill-down states.

---

## 2026-11-23 — PACKET SEARCH SHIPPED (v1.5.0); STREAM FOCUS + CONSTANT EDGE WIDTH (v1.6.0); TCP FLAG CHIPS + AI APPLY FIX (v1.7.0) — three releases, one session

**Done:**

- **Packet search FE SHIPPED in v1.5.0** (0db3c11 squash of
  `feat/packet-search` incl. FE commits 2be7e1c + 121c599 + the
  pre-merge placeholder fix 6b3cf80): "In packet info..." →
  "Search packets..." EN/PL — the stale placeholder was the last open
  packet-search TODO item. Live-apply (400ms debounce), searched-fields
  hint from `/api/config` `searchFields` (incl. payloadText +
  hexBytes), explicit empty state all ride along. Branch archived
  `archive/feat/packet-search`.
- **CONSTANT EDGE WIDTH** (a1e792f, `archive/ux/edge-arrow-size`;
  shipped v1.6.0): user: "don't want to see the difference in sizes of
  arrows depending on weights". Edge width now constant 4 (selected
  5, ai-highlight 5) — Cytoscape scales arrows with edge width, so
  constant width = uniform arrows. Weights still read via heat colors
  + packet-count labels.
- **STREAM FOCUS — the old "Show on Graph" rework** (ad2a56d,
  `archive/ux/stream-focus-marker`; shipped v1.6.0): three design
  iterations; final behavior per user:
  - "Show on Graph" button DELETED. Follow TCP Stream is the trigger:
    sets a yellow marker (node static amber border + edge/arrow COLOR
    ONLY — no pulse, no width overrides) on the stream's source node +
    directed edge; camera animates to center (zoom only in).
  - Packet panel AUTO-RETURNS to the stream-filtered packet list on
    follow (no manual Back).
  - Graph NO LONGER prunes to stream endpoints (followedIps fetch +
    streamElements intersection removed from App.tsx) — all
    nodes/edges stay visible; other packet filters still prune as
    before.
  - ONE cancel path: the Filters tab's amber "Stream focus"
    SectionHeading row (unfollow + clear marker). Removed cancel
    points: graph banner (gone), packet-table banner × (replaced with
    a plain-text indicator, i18n `followingStream`), Clear-all (no
    longer unfollows), re-click Follow (no-op; the active state is a
    passive badge, not a button).
  - Tap on a different node/edge clears the marker only — the stream
    keeps filtering the list.
  - Store: `streamFocus { srcIp, dstIp }`; cleared in the
    setFollowedStream(null) cascade + reset().
- **v1.6.0 RELEASED** (tag 92f308e) — all 6 pipeline jobs green,
  first try. README "Stream focus" bullet under Traffic Filtering.
- **AI APPLY CLEARS STALE SEARCH** (36f66c1,
  `archive/fix/ai-apply-clears-search`; shipped v1.7.0): user report —
  when the AI applies filter intents without a search term, the
  searchbar kept the old search. Fix: AIAssistantPanel handleApply
  initializes `patch.search = ""` (AI apply REPLACES search);
  the TopologyFilters draft-sync effect propagates it to the input.
- **TCP FLAG CHIPS** (39c7265 squash of `feat/tcp-flag-filters`
  [branch tip af58af7 incl. the api-contract.md line]; shipped
  v1.7.0): "TCP flags" chip section in the left panel — immediate
  apply like protocol chips, per-section trashcan, Clear-all covers
  it. Quick-filter presets "Port scans (SYN)" / "Rejected (RST)"
  MIGRATED onto the chips (synOnly/rstOnly no longer written by
  presets — fields stay in API/store for backward compat, AI intents
  still write them). PacketTable + PacketList + endpoints effect all
  thread `flags`; `packetFiltersActive` counts flags; click-to-filter:
  flag tokens in the dissection "Flags" line apply to the panel
  (TcpFlagTokens component in PacketDetails). EN/PL i18n
  (`tcpFlags`, `clickFilterTcpFlag`, `followingStream`). Backend
  story in the BE log.
- **v1.7.0 RELEASED** (tag 945f64f) — all 6 jobs green, first try.
  CHANGELOG + README bullets (TCP flags under Traffic Filtering, AI
  clean-slate applies) + APP_VERSION 1.7.0.
- **GA4 discussion (no code):** user asked about "token from Google"
  for visitor tracking — pointed to the existing P2 TODO and
  clarified it needs a GA4 Measurement ID (G-XXXXXXX from
  analytics.google.com, different from the OAuth client ID). Agreed
  shape: `NETVISOR_GA4_MEASUREMENT_ID` env var → /api/config →
  gtag.js loads only when present (env-gated, no rebuild). Waiting on
  the user's Measurement ID — agreed next step after the env-audit
  P1 item.

**Gotchas:**

- **Discarded iteration lived uncommitted on `ux/packet-focus-marker`**
  (packet-driven marker with pulse — user rejected the pulse/width
  approach in favor of the static stream focus design). The branch is
  EMPTY (no unique commits) — delete or ignore; do not mine it for
  design intent.
- **Cancel-point creep caught at design time:** stream focus had
  accumulated cancel affordances across features (graph banner,
  table ×, Clear-all, re-click Follow) — collapsed to ONE at user
  direction. When a state has "clear" affordances in several places,
  pick the canonical path deliberately, not by accretion.

**Branch state:** `main` = origin/main (945f64f) + tags
v1.5.0–v1.7.0, tree clean at close (memory docs committed on main).
Archived this session: `archive/feat/packet-search`,
`archive/ux/edge-arrow-size`, `archive/ux/stream-focus-marker`,
`archive/fix/ai-apply-clears-search`, `archive/feat/tcp-flag-filters`.
`ux/packet-focus-marker` empty (discarded). Parked:
`feat/packet-decryption`, `ux/isolate-to-quick-fill`.

**Next:**

- USER STEP (prod, after panel restarts for v1.5.0–v1.7.0): verify
  packet search incl. hex, uniform edge sizes, stream focus flow, TCP
  flag chips, AI search-clear.
- GA4 once the Measurement ID arrives (env-gated gtag — ~small FE
  change; agreed shape 2026-11-23).
- UX polish bundle remains: design/readability pass, packet-info
  formatting, sidebar/packet-detail appearance, drill-down states.

---

## 2026-11-21 — PACKET SEARCH FE: live-apply + searched-fields hint + explicit empty state (feat/packet-search, NOT merged) — git-reconstructed close

> **Provenance note:** closing conversation carried no work content —
> reconstructed from git + the in-branch FE TODO brief (commits 2be7e1c
> + 121c599 on `feat/packet-search`, 2026-11-21 11:10/11:39; backend
> story in the BE log).

**Done:**

- **FE half of the packet-search fix** (user report: searchbar "not
  working"; UX trap identified in the brief: apply-mode gave zero
  feedback while typing):
  - **Search live-applies ~400ms after typing stops** (2be7e1c) — UX
    option (b) from the brief: search is a lookup, not a
    graph-reshaping filter; every OTHER filter keeps the draft/Apply
    convention. Only applied values (`filters.search`) drive the
    packet table + graph pruning (wiring unchanged); the X clear
    button clears the applied value immediately.
  - **"Searches: …" hint under the input** (2be7e1c) — derived from
    `GET /api/config` `searchFields` via config.store (no second
    fetch, no hardcoded field list; renders nothing when the field is
    missing → older-backend safe). Labels extended with payload text +
    hex bytes (121c599).
  - **Explicit localized empty state in PacketTable** (2be7e1c): "No
    packets match the current filters" when any packet filter is
    active, plain "No packets" otherwise (was hardcoded English).
  - All new strings EN/PL. Files: `TopologyFilters.tsx`,
    `PacketTable.tsx`, `i18n.ts`, `main.tsx`, `config.store.ts`.
- Search SURFACE itself is backend-side (info/IPs/ports/protocol +
  payload text + hex bytes — BE log).
- FE TODO "P1 — Packet search" work items marked done at close
  (evidence-backed); the stale placeholder ("In packet info…" — search
  now covers much more) is the one FE item left open.

**Gotchas:**

- **Apply-mode UX trap**: with draft/Apply on search, typing gave zero
  feedback → users concluded the feature was broken. Live-apply chosen
  specifically FOR search — don't generalize it to the graph-reshaping
  filters without user say-so.
- The hint deliberately renders nothing when `searchFields` is absent —
  an older backend must not show an empty hint line.

**Branch state:** ⚠️ repo checked out on `feat/packet-search` (unmerged)
at close — per the header gotcha above, the session-log commit went to
`main` (1e9561d + the new docs commit) with the checkout switched BACK
to `feat/packet-search` afterward. Branch PUSHED this close, NOT
merged. No other FE branches in flight; parked:
`feat/packet-decryption`, `ux/isolate-to-quick-fill`.

**Next:**

- User verifies in dev: type an IP / port / protocol / domain / payload
  text → live results; hint line matches the real search surface; empty
  state shows on 0 matches; × clears the applied search.
- Squash-merge → `archive/feat/packet-search` → release (rides the
  usual `/release` flow; version the user's call).

---

## 2026-11-17 (late) → 2026-11-18 — AI INSIGHTS MERGED + RELEASED (v1.2.6); timeline filtering (v1.2.7), starfield + filename header (v1.3.0), ARP-phantom icon (v1.4.0) — git-reconstructed close

> **Provenance note:** closing conversation carried no work content —
> reconstructed from git + `gh run`/`gh issue` evidence (commits
> 0ad26db..cec5f28; the release/ops/backend story lives in the BE log).

**Done:**

- **AI insights SHIPPED** (0ad26db squash-merge of `feat/ai-insights`
  → main; released as **v1.2.6**, run green; issue #1 CLOSED): the
  previous entry's implementation is live — insights contract types in
  `src/api/ai.api.ts`, `aiHighlight` in ui.store + auto-apply in
  ai.store, NetworkGraph class-based highlight layer
  (`ai-highlight`/`ai-highlight-edge`), InsightsCard in
  AIAssistantPanel, 20 EN/PL i18n keys. Branch archived as
  `archive/feat/ai-insights` (verified via `git branch --list`).
- **Timeline filtering FE** (6be5ac4, `archive/feat/time-filtering`;
  shipped in **v1.2.7**): Time section (From/To/Around) in
  TopologyFilters (+187), timestamp click-to-filter in PacketDetails
  (+125), NEW `src/lib/time-filter.ts`, ui.store + sessions.api +
  ai.api (AI time intent) + AIAssistantPanel + App + PacketTable,
  i18n +28.
- **AI panel hide chevron** (3881326, `archive/ux/ai-panel-hide-arrow`):
  right-pointing chevron replaces the X on the AI panel.
- **tshark-status path fix** (7a37255, `archive/fix/tshark-status-path`):
  `sessions.api.ts` had been calling `/sessions/status/tshark` (404) —
  corrected to `/sessions/{id}/tshark-status` (+ PacketTable badge
  wiring); **the Scapy-mode badge works again** (bug found live
  in-session).
- **Starfield atmosphere + session filename in header** (c024ca8,
  `archive/ux/visual-atmosphere`; shipped in **v1.3.0**): NEW
  `src/components/atmosphere/Starfield.tsx` (+256; honors
  `prefers-reduced-motion` — verified in source), App.tsx rework (118
  lines touched), visible light-mode stars, filename in the header
  (backend supplies it), network.types +2.
- **Host classification FE 5-spot sync** (87135a4, shipped in
  **v1.4.0**): `network.types.ts` + NetworkGraph + GraphLegend +
  NodeDetails — ARP-phantom node type with a pink icon (the type-sync
  hazard flagged in the BE TODO, closed in the same commit as the
  backend work).
- v1.2.5 (15 MB upload limit) shipped 2026-11-16 — interim, unlogged;
  see the BE log.

**Gotchas:**

- **tshark-status 404:** a wrong endpoint path survived unnoticed until
  the badge was exercised in-session — smoke every endpoint consumer
  after API changes.
- Fixture-test CI failures (v1.2.7 + v1.3.0 first runs, one tag
  re-point each) — shared with the BE log: new fixture-dependent tests
  must use the conftest `require_fixture_pcap()` helper from the
  start.

**Branch state:** `main` = origin/main (cec5f28) + tags v1.2.5–v1.4.0,
tree clean, checkout on main. No FE branches in flight. Archived this
session: `archive/feat/ai-insights`, `archive/feat/time-filtering`,
`archive/feat/host-classification`, `archive/ux/visual-atmosphere`,
`archive/ux/ai-panel-hide-arrow`, `archive/fix/tshark-status-path`.
Parked: `feat/packet-decryption`, `ux/isolate-to-quick-fill`.

**Next:**

- User-verify on prod (after the panel restart): AI insights highlight
  + InsightsCard Apply, timeline filtering, starfield (incl. reduced
  motion), ARP-phantom pink icons.
- GA4 visitor analytics (FE TODO) — env-gated gtag snippet; shape
  (build-time vs /api/config) to decide at implementation.
- Design/readability pass — the starfield part shipped; the
  Linear/Vercel-style design-language pass + general readability item
  remain open.

---

## 2026-11-17 — AI INSIGHTS IMPLEMENTED ON feat/ai-insights (highlight layer + InsightsCard) — NOT merged, verification pending

**Done:**

- **Contract first** (grill-with-docs, 3 rounds — the brainstorm gate
  honored): 12 user-approved decisions; canonical spec
  `.opencode/memory/backend/plans/2026-11-17-ai-insights-contract-design.md`;
  GLOSSARY.md created (Filter Intent, Graph Highlight, Insight) +
  ADR-0001; GitHub issue #1 labelled `ready-for-agent`. Insights ride
  `POST /ask` as an optional field; Filter Intents = propose + one-
  click APPLY (never auto); Graph Highlight = auto-applied styling
  layer (never prunes, replaced by the next answer, × clear).
- **Implementation on `feat/ai-insights`** (970633f, pushed, NOT
  merged; backend story in the BE log):
  - Insights contract types in `src/api/ai.api.ts`.
  - `aiHighlight` state in `ui.store` + auto-apply in `ai.store`
    sendQuestion (edge-pair min–max normalization).
  - **NetworkGraph greenfield class-based highlight layer**:
    `ai-highlight` / `ai-highlight-edge` stylesheet selectors,
    theme-aware, never adds/removes elements, re-applied after the
    debounced element swap + remount.
  - **InsightsCard in AIAssistantPanel**: one-click Apply → a single
    setFilters patch + setProtoMode (PATCH semantics), "N of M
    applied" partial-failure line, Applied ✓ state.
  - 20 new EN/PL i18n keys.
- **Verified by the orchestrator (not just the agents):** tsc --noEmit
  exit 0 + vite build green (backend: pytest 133 passed — 102 + 31 new
  test_ai_insights.py — and ruff clean; BE log).

**Gotchas:**

- gh fine-grained PAT saga (shared with the BE log): a 401/403 after
  "regenerating" a token can mean the keyring still holds the OLD
  secret, or the wrong token was pasted — check WHICH token is in the
  keyring vs WHICH one was edited. Final working set: Metadata +
  Administration R/W + Issues R/W + Contents R/W.

**Branch state:** ⚠️ **repo left checked out on `feat/ai-insights`**
(tree clean, = origin) — the header gotcha above applies: this log was
committed on `main`, then the checkout switched BACK to
`feat/ai-insights`. Branch NOT merged; `main` = origin/main (d719f0c,
incl. earlier unreleased work: 15 MB default upload limit + v1.2.5
draft CHANGELOG — not tagged). Parked: `feat/packet-decryption`,
`ux/isolate-to-quick-fill` (verified via `git branch --list`).

**Next:**

- Manual verification in dev: upload a PCAP → ask "what is <ip>
  doing?" → nodes/edges highlight + InsightsCard appears → Apply
  patches the filter state in one click; confirm the highlight
  re-applies after element swaps and clears with ×.
- Squash-merge `feat/ai-insights` → main → rename to
  `archive/feat/ai-insights`.
- Release rides the usual `/release` flow when the user decides
  (v1.2.5 draft CHANGELOG already on main from earlier).

---

## 2026-11-15 — v1.2.4 SHIPPED — deploy guard relaxed for Docker single-origin (git-reconstructed close)

> **Provenance note:** closing conversation carried no work content —
> reconstructed from git evidence (f17ba07, tag v1.2.4, run 43701605205
> green). Full release/ops story in the backend log.

**Done:**

- **One FE file changed in v1.2.4** (f17ba07):
  `netvisor-frontend/src/main.tsx` (+12/−4) — the prod deploy guard now
  trips only when `VITE_API_URL` is UNSET; an EXPLICIT `VITE_API_URL=/api`
  build is legitimate because the new Docker image serves `/` and `/api`
  from one origin (backend + tshark + frontend dist in a single
  container). Semantics change to the 2026-10-28 guard: "wrong build" now
  means "accidental fallback", not "any /api target outside localhost".
- Release shipped 2026-11-15: first pipeline run failed on the new pytest
  gate (backend log has the story), fix d9dfaea, re-pointed run all 6
  jobs green — including the NEW 6th job `Docker (build + smoke + push)`.

**Branch state:** `main` = origin/main (d9dfaea) + tag v1.2.4, tree clean.
No FE branches touched; parked: `feat/packet-decryption`,
`ux/isolate-to-quick-fill`; `feat/ai-insights` prepared (empty).

**Next:**
- `feat/ai-insights` — brainstorm gate first (filter-intent contract →
  graph visibility + auto filter actions).
- Manual key-mode verification checklist (FE TODO) — still open, user
  steps on prod.

---

## 2026-11-13 — AI ASSISTANT SLICE 1 MERGED + RELEASED (v1.2.0) — multi-chat, usage card, settings page rework

**Done:**

- **Slice 1 SHIPPED: squash-merge `feat/ai-chat` → main (f552bd6), v1.2.0
  tagged + released** (CHANGELOG a7c4a00 approved draft). Branch archived
  locally as `archive/feat/ai-chat`.
- **This session's frontend work (15 commits, 11-13 morning, all merged):**
  - **AI Settings page rework** (d9215ea, 58efb3e, 127983e, df698b5):
    dedicated full-page view (`AISettingsPage.tsx`, 838 lines), settings
    never auto-show — sparkle opens chat only, no-key state offers an
    explicit "Open AI Settings" button; full header; tabbed Usage /
    Chat history with 20-per-page pagination.
  - **Usage cost tracking UI** (e1a9e65, 68e52a4, c7c4490): usage card on
    the settings page with export download + per-user delete.
  - **Multi-chat** (e3ffbfe, 4ab9ed5, 5b7b0f6): "New chat" starts fresh
    conversations, old ones archived server-side; panel shows the current
    chat only; chat history card lives on the AI Settings page.
  - **Chat history persistence + export** (8b76519, 15d1712): persisted,
    exportable as .md, deletable from the settings card.
  - Price machinery dropped (8b76519, 15d1712).
  - Files: `src/components/ai/AIAssistantPanel.tsx` (−351 lines slimmed),
    `src/api/ai.api.ts`, `stores/ai.store.ts`, `App.tsx`, `AppHeader.tsx`,
    `MySessions.tsx`, `i18n.ts`, `index.css`.
- **Ship docs:** CHANGELOG v1.2.0 (a7c4a00), README AI Assistant section
  (9b92ba7), future todo (9b9f032): AI graph visibility + auto filter
  actions → `feat/ai-insights` branch prepared (empty, cut from slice-1 code).

**Gotchas:**
- **Export/Clear chat buttons on the history divider** (7ea3665) were
  REVERTED (6e46e83) — the divider approach didn't survive; history moved
  to the settings-page card (5b7b0f6), panel shows only the current chat.

**Branch state:** `main` = origin/main (9b92ba7) + tag v1.2.0.
`feat/ai-chat` merged → renamed locally to `archive/feat/ai-chat`.
`feat/ai-insights` prepared (empty, at df698b5). Parked:
`feat/packet-decryption`, `ux/isolate-to-quick-fill`.

**Next:**
- Manual key-mode verification (enterprise Anthropic + personal OpenRouter
  + allow-personal-keys=false + rate-limit=0) — checklist in FE TODO.
- `feat/ai-insights` — AI graph visibility + auto filter actions (needs
  the filter-intent contract + graph highlight plumbing).
- Later slices: explain-this-packet button, follow-up actions, AI insights
  on demand.

---

## 2026-11-12 — AI CHAT SLICE 1 BUILT (panel + settings + zoom relocation) — awaiting browser verification

**Done:**

- **AI slice 1 frontend on `feat/ai-chat`** (4745da3 + 64eb977; design +
  backend story in the backend log — brainstorm gate honored first, design
  approved + committed a9c696e):
  - `ai.api.ts` + `ai.store` + **AIAssistantPanel**: right slide-in panel
    (design option A), markdown rendering via marked + DOMPurify, context
    chips (shows the user what the AI sees), explicit states
    (idle/connecting/ready/error).
  - Entry points: ✨ button in AppHeader + "AI Settings" in the profile
    dropdown.
  - **GraphControls repositioned bottom-left** — user rule: zoom controls
    must NEVER be covered by right panels.
  - tsc + vite build clean.
- **UX feedback mid-build — all implemented** (each was a cheap rework):
  - NO provider dropdown — provider auto-resolved from the API base URL.
  - Model dropdown fed by the provider's REAL model list after Connect
    (`POST /api/ai/list-models`).
  - AI settings in the profile dropdown (the 2-click gear was unintuitive).
- Dev `.env`: `NETVISOR_ENCRYPTION_KEY` added (Fernet, generated);
  `.env.example` documents all AI vars.
- **FE TODO gained the manual key-mode test checklist** (user-requested):
  enterprise Anthropic path + personal OpenRouter path +
  `ALLOW_PERSONAL_KEYS=false` + `RATE_LIMIT=0`.

**Gotchas:**
- The UX pivots above cost a rework round each — worth asking placement/
  discovery questions up front next time a panel+settings feature is
  designed.

**Branch state:** `main` = origin/main (a9c696e). `feat/ai-chat`: 4 commits
— **pushed this close, NOT merged, awaiting user browser verification.**
Also live: `feat/packet-decryption`, `ux/isolate-to-quick-fill` (parked).

**Next:**
- User browser-verifies AI slice 1 → squash-merge `feat/ai-chat` → run the
  key-mode test checklist (enterprise Anthropic + personal OpenRouter) →
  later slices (AI insights, explain-packet, follow-up actions).

---

## 2026-11-11 (late evening) — ADDENDUM: v1.1.0 RELEASED — quick filters LIVE on prod, one eyeball pending

**Done:**

- **v1.1.0 released** (release details in the backend log — third fully
  green pipeline run today, first through the changelog approval gate):
  the Quick Filters rework (58525d2 — "Web browsing" preset, applied-
  expression display, grey-outs, bottom placement + trashcan, Clear-All
  rstOnly fix) is now **LIVE on prod** via the v1.1.0 deploy.
- **Panel restart acknowledged** (required — backend changed in this
  release); user said "perfect" after the restart flow.

**Gotchas / pending:**
- **PENDING EYEBALL (next session):** the v1.1.0 GitHub Release page body
  should show the approved changelog text — first real test of the
  release-body-from-changelog wiring (91f13ea).

**Branch state:** `main` = origin/main, clean. Live branches:
`feat/ai-chat`, `feat/packet-decryption`, `ux/isolate-to-quick-fill` (parked).

**Next:**
- AI chat slice 1 — unchanged: brainstorm gate BEFORE code.

---

## 2026-11-11 (evening) — QUICK FILTERS REWORK shipped + stale entries swept + AI PROMOTED TO P1

**Done:**

- **Quick filters rework** (58525d2, `archive/refactor/quick-filters-predefined`;
  `src/components/graph/TopologyFilters.tsx` +124/−37, `src/i18n.ts` +12):
  presets show their CONCRETE filter expression when active ("Applied filter:
  `tcp.flags.reset == 1`" in mono); non-matchable presets greyed out with
  "Brak w tym nagraniu"; NEW "Web browsing" preset (DNS+HTTP+TLS/HTTPS,
  engine-aware label — scapy emits HTTPS, tshark TLS); QF section moved to
  panel bottom with its own trashcan clearing preset-applied filters.
  All strings EN/PL.
- **Two real bugs fixed inside the rework**: QFs only rendered in the
  pre-PCAP empty state (invisible with a capture loaded — the reason the
  user "didn't see them"), and Clear All was missing rstOnly.
- **Stale-entry sweep**: `ux/protocol-mode-ui` confirmed merged and closed
  (af97ca8, verified via `git merge-base --is-ancestor`); external-dim +
  protocol All/None placeholders dropped (0b28e57); `feat/ai-assistant`
  placeholder removed — `feat/ai-chat` is the single AI branch (104a8f4);
  PR-triggered CI dropped (19241d3, user decision).
- **Priorities reshuffled** (c42b1b9, user decision): **P1 = AI Traffic
  Assistant (brainstorm gate BEFORE code)**, P2 = UX polish ("Show on Graph"
  packet marker, readability pass, packet-info formatting, sidebar/
  packet-detail appearance, drill-down states), P3 = bigger/deferred.
- (Shared-stack docs work — CHANGELOG.md, README env reference, release-notes
  wiring, Windows pcap 500→400 fix — see backend log.)

**Gotchas:**
- "User can't see quick filters" was a BUG, not a placement preference —
  they were conditioned on the empty state and vanished once a capture was
  loaded.
- `ux/quick-filter-empty-state` was superseded by the rework and archived
  WITHOUT work. Remaining edge: a preset that IS matchable but returns
  0 packets still blanks the graph — revisit only if hit in practice.

**Branch state:** `main`, clean, in sync with origin. No live FE branches —
`feat/ai-chat` (shared with backend) is the next branch, gated on the
brainstorm. Archived: `archive/refactor/quick-filters-predefined`,
`archive/docs/quick-filters-todo-close`, `archive/docs/protocol-mode-ui-already-merged`,
`archive/docs/drop-ext-dim-all-none`, `archive/docs/consolidate-ai-branch`,
`archive/docs/ai-p1-reprioritize`.

**Next:**
- **AI chat panel — slice 1 (BYO provider)**: run the brainstorming skill
  FIRST (open questions in TODO: key storage — browser localStorage vs
  backend-encrypted; who calls the provider — browser fetch vs backend
  proxy; context builder; panel UX).
- P2 UX polish afterwards: "Show on Graph" packet marker, readability pass,
  packet-info formatting, sidebar/packet-detail appearance.

---

## 2026-11-11 (close) — TWO LONG-PENDING VERIFICATIONS LIVE ON PROD (no FE code this session)

**Done:**

- **NO frontend code this session** — release operations only (full story in
  the backend log: v1.0.1 = the FIRST fully green pipeline run, all 5 jobs ✅,
  run 43067027462).
- But two long-pending verifications are now **USER-CONFIRMED LIVE on prod
  (2026-11-11)**:
  - **Octet IP matching**: user typed `192` → hosts ending in `.192` match
    (any-octet semantics). Pending since 2026-10-22 — TODO item marked done.
  - **Dynamic upload-limit badge** shows the real **5 MB** limit on prod
    (fix/upload-limit-config, `bd2e462`) — the "Prod redeploy after merge"
    TODO item is marked done: deploys now ride the release pipeline, no more
    manual build:prod + dist re-upload.

**Branch state:** `main`, clean, in sync with origin. No FE branches touched
this session — v1.0.1 contained only the backend smoke fix (5890a49) + docs
commits.

**Next:**
- Both old FE verification items closed — nothing FE-pending from the
  release work.
- Release remainders live backend-side: CHANGELOG.md + version string via
  /api/config.

---

## 2026-11-11 (later) — v1.0.0 release runs: FTP deploy reached prod, smoke raced panel restart (no FE code)

**Done:**

- **v1.0.0 tag cut + the release pipeline ran 4×** — its first real runs. All
  fixes were pipeline-only (`.github/workflows/release.yml`; full story in
  backend log): action pin v4.4.0 (`81685cb`) → FTPS ECONNRESET
  (`e2cfa97`) → plain FTP (`ba17e2d`) → smoke 10-min poll (`5890a49`).
- **Latest run 4/5 jobs green**: Gates ✅ Build ✅ GitHub Release ✅
  **FTP deploy ✅** — the new frontend dist DID reach public_html (built via
  build:prod, so `/backend/api` API URL guaranteed). Smoke ❌ only: the
  config check raced the manual Passenger restart (health was PASS).
- FE prod redeploy now waits on: manual panel restart + one more green run
  (re-point tag at `5890a49`, which is pushed but untested by any run).

**Gotchas:**
- Smoke `config=FAIL` ≠ broken deploy — it's the OLD backend still serving
  until the manual panel restart; the new smoke polls for the
  `maxUploadBytes` marker instead of racing (fix shipped, not yet exercised).

**Branch state:** `main`, clean, in sync with origin/main. No FE branches
touched this session — the 4 fix branches were pipeline-only, all archived:
`archive/fix/ftp-action-pin`, `archive/fix/ftp-deploy-data-connection`,
`archive/fix/ftp-plain-protocol`, `archive/fix/smoke-restart-tolerant`.

**Next:**
- After the first green run: verify prod UI — dynamic "Up to 5 MB" badge,
  then octet IP matching live (pending since 2026-10-22: type `192` → hosts
  ending in .192 should match too).

---

## 2026-11-11 — build:prod hardening + release-pipeline wiring (light session)

**Done:**

- **build:prod script fixed** (`14d8bd7`, fix/build-prod-script squash-merged):
  `cross-env VITE_API_URL=/backend/api` — portable across cmd.exe/git-bash;
  wrong-API deploy build now impossible. Baked into the release pipeline's
  build job (`.github/workflows/release.yml` — full story in backend log).
- **fix/upload-limit-config is on main** (`bd2e462`: App.tsx +26/-4,
  i18n.ts +2 — exactly the dynamic-limit diff logged 2026-11-10); branch
  archived at close (`archive/fix/upload-limit-config`). Prod redeploy now
  rides the release pipeline (v1.0.0 tag) instead of manual build:prod +
  dist re-upload.

**Gotchas:**
- MSYS path mangling (shared with backend entry) — the reason build:prod
  needed cross-env rather than a plain env assignment.

**Branch state:** `main`, clean tree, **ahead of origin/main by 32 commits**
(closing push publishes all). `fix/build-prod-script` +
`fix/upload-limit-config` → `archive/...` at close.

**Next:**
- v1.0.0 tag via `/release` → pipeline deploys → then verify octet IP
  matching live (pending verification since 2026-10-22: type `192` → hosts
  ending in .192 should match too).

---

## 2026-11-10 — DYNAMIC UPLOAD LIMIT UI (fix/upload-limit-config, UNCOMMITTED)

**Done (delegated to netvisor-frontend; first run returned empty/no-op,
retry succeeded — subagent empty results = verify the diff, don't trust):**

- **"Up to 200 MB" hardcoded badge eliminated** — landing badge now
  `t("upToSize").replace("{size}", formatMb(maxUploadBytes))`; limit flows
  NETVISOR_MAX_UPLOAD_BYTES → /api/config → config.store → UI. Changes the
  moment prod env changes.
- **Graph-view dropzone fixed** — `maxSize` was hardcoded 200 * 1024 * 1024
  (App.tsx GraphView); now `maxSize: maxUploadBytes` from config store.
- **New rejection feedback in GraphView** — with the real maxSize, oversized
  files are rejected client-side; added onDropRejected → fixed rose banner:
  "file.pcap: 6.0 MB — file too large (5 MB)" (copies landing pattern).
- **i18n**: added upToSize EN "Up to {size}" / PL "Do {size}" (was missing
  entirely — the old badge bypassed i18n).

**Files changed (uncommitted on fix/upload-limit-config):**
```
netvisor-frontend/src/App.tsx   — GraphView store sub + maxSize + onDropRejected
                                   + rose banner; App badge t("upToSize")
netvisor-frontend/src/i18n.ts   — upToSize key (EN/PL)
```

**Verified by orchestrator:** tsc --noEmit clean; npm run build OK (chunk
warning pre-existing); diff minimal (2 files, +24/-4). Dev servers running
(:5173 Vite fresh, :8000 backend fresh, scapy mode).

**TODO (added to frontend TODO):**
- Commit the uncommitted fix + squash-merge per conventions; archive branch.
- Prod re-deploy needed after merge: rebuild with build:prod (VITE_API_URL
  guard) — the prod dist predates this dynamic-label change.

---


## 2026-10-28 (later) — PROD DEPLOY INCIDENT: dist built without VITE_API_URL (RESOLVED)

**Symptom:** every prod API call 404'd — `/api/config`, `/api/sessions`, `/api/auth/me`,
`/api/pcap/upload` (user-reported P1 with console dump). Key observation: URLs hit
`/api/...` directly, NOT `/backend/api/...`.

**Diagnosis (2 curls):** backend healthy at `/backend/health`; `/api/config` at domain
root = 404 (LiteSpeed routes only `/backend/*` to the app) → the deployed dist was
built without `VITE_API_URL` and fell back to the dev default `/api`.

**Fix:** rebuilt dist with `MSYS_NO_PATHCONV=1 VITE_API_URL=/backend/api`; verified
the bundle contains the path (3 hits). User re-uploads `dist/` to public_html.

**Prevention shipped:**
- Runtime deploy guard in main.tsx: non-localhost bundle targeting `/api` throws a
  loud console error with the exact rebuild command (first insertion landed inside
  the react-dom import line — syntax breakage caught by tsc, fixed)
- Follow-up: `build:prod` npm script to make the wrong build impossible

---

## 2026-10-23 (evening) — THE STACK MERGED TO MAIN ✅

Five squash-merges, one per logical feature (sequential; conflict resolutions
unioned the animations polish with later feature edits):
1. `bd097e1` UI polish — animations, icons, infinite scroll, debug toggle
2. `12643e1` apply-mode filtering + octet IP matching + protocol exclusion
3. `159e133` node collisions — fcose, drag collision resolution
4. `5e60903` traffic-weighted view + context strip + i18n EN/PL
5. `7eaecd1` smooth zoom — wheel eases at the cursor (user request),
   buttons center-anchored

Branches archived: `archive/ux/animations-icons-polish`,
`archive/ux/filters-apply-mode`, `archive/feat/traffic-weight-view`,
`archive/ux/zoom-smooth-center`. All feature work is now on main; remaining
live branches: `feat/ai-assistant`, `feat/packet-decryption` + the P2/P3
feedback branches. TODO statuses updated (zoom, traffic view = merged).


## 2026-10-24 — PROTOCOL MODE UI + CLICK-TO-FILTER EVERYWHERE (ux/protocol-mode-ui, UNMERGED)

**Done:**

- **Octet IP matching verified live** (backend restarted): user confirmed working
- **Protocol filter redesigned** to match the IP/Port UI pattern: segmented
  All | Include | Exclude (user rejected 'Only these/Hide these' naming) —
  chips are plain on/off toggles, one click one meaning; recipes drive the
  mode; Clear All resets it; protoMode lifted to ui.store
- **Click-to-filter everywhere** (user: 'once i click on node i have the IP,
  make it clickable'):
  - NodeDetails: IP address button -> Any IP field; protocol chips -> Include
    mode with that protocol (click active = clear); 2s hover hints (EN/PL)
  - PacketDetails dissection fields: Source/Destination Address + Ports
    clickable -> matching Specify-side field (clears the conflicting
    either-side field); works for tshark -V AND scapy key labels
  - ARP: Sender IP / Target IP clickable (scapy + tshark label variants);
    scapy ARP layer gained missing Target MAC
  - TopologyFilters: applied values mirror into text drafts + mode segmented
    follows external applies (typing stays draft-safe)
- **Panel ergonomics**: per-section trashcan (Scope/IP/Port/Protocols) visible
  only when that section has an APPLIED filter; Quick Filters moved to top;
  Apply button hidden when clean (user: 'why constantly greyed out?')
- **'use node' button removed** from Any IP (redundant — node IPs clickable)

**Bug fixes:** Include-mode chips couldn't be unclicked (add-only guard);
hintKey TS typing; hint wording (Show.../Pokaż..., user corrections)

**Branch state:** ux/protocol-mode-ui — pushed, NOT merged; cut from post-merge
main so it's a clean single squash when the user approves

**Next:** user verification -> squash-merge; then P2 (predefined-filters
honesty, empty-state feedback, external dim); release flow v0.1.0

---

## 2026-10-23 (later) — TRAFFIC-WEIGHTED VIEW + CONTEXT STRIP + I18N (built on feat/traffic-weight-view — merged the same evening, see above)

**Done:**

- **Traffic-weighted view** ("Weights" toggle in GraphControls, amber when active):
  - Edge labels = packet counts (autorotated, dark-backed; threshold >=12% of the
    busiest edge so quiet edges don't clutter)
  - Edge heat colors: gray -> blue -> amber, scaled vs the busiest edge in the
    current filtered set (maxWeight useMemo)
  - Node labels gain total packet counts (compact 1.2k format)
  - Stylesheet re-applies on toggle / filter / weight changes
- **Context strip** at the top of the graph:
  - Always shows the selected layout's name + one-line description
    (Force = physics/clustering, Dagre = hierarchical flow)
  - When Weights is on: second segment explains the legend
  - Fixed a self-inflicted 0-height graph bug: the strip wrapper was added
    inside a non-flex <main> — flex-1 computed to 0 -> invisible canvas.
    main is now flex-col; graph + floating overlays live in a flex-1 wrapper
- **i18n — English/Polish** (src/i18n.ts, zustand):
  - EN | PL switch top-right in the header, instant switch
  - Default = system language (navigator.language pl* -> Polish); choice
    persisted in localStorage (netvisor-lang), survives login/logout
  - Translated: header menu, upload hero/dropzone/footer, ENTIRE filter panel
    (sections, presets + full descriptions, Apply/Clear), context strip,
    GraphControls, MySessions, placeholders ("In packet info..." capital I,
    IP/port inputs, "use node")
  - User-driven renames: "Plaintext passwords" -> "Unencrypted passwords" /
    "Hasła bez szyfrowania"; Force description no longer claims traffic
    behavior (reworded both languages)
  - i18n bug hunt with user: hardcoded strings found in segmented labels
    (Any IP/Specify/Any port), Legend button, Past Sessions heading, strip
    Weights label, dropzone texts — all converted to t()
- **NOT translated yet** (dictionary-only follow-ups): packet table column
  headers, NodeDetails/EdgeDetails/PacketDetails, LoginModal
- **Server-side per-account language preference**: follow-up (users-table
  column + endpoint); localStorage covers the browser today

**User status:** traffic view + context strip + i18n are FUNCTIONAL but NOT
marked done in TODO — user will come back to verify/finish them.

**Branch state:** feat/traffic-weight-view — 21+ commits ahead of main, all
pushed, NOT merged (user decision). Stack now:
animations-polish -> filters-apply-mode -> node-collision -> traffic-weight(+i18n)

**Next session entry points:**
- Verify traffic view + i18n -> mark TODO done -> merge the stack to main
- Octet IP matching live verification (backend restart needed)
- Zoom smooth/center (last P1), predefined-filters honesty, empty-state,
  protocol All/None, external dim

---

## 2026-10-23 — NODE COLLISIONS + LAYOUTS REWORK (ux/node-collision-spacing, unmerged)

**Done:**

- **Layout menu rework**: Force (fcose) | Dagre — stock cose and grid REMOVED
  (user: nodes still overlapped; cose's overlap resolution is fundamentally weak)
- **fcose added** (`cytoscape-fcose` + ambient .d.ts): quality "proof",
  nodeSeparation 110, nodeRepulsion 8000, idealEdgeLength 150 — a real
  minimum-distance constraint between nodes, unlike cose's soft forces
- **Layout-switch dead bug fixed**: the filter ID-set guard swallowed
  layout-ALGORITHM switches too (same element set) — graph appeared stuck.
  Split into two effects: elements rebuild (debounced, id-guarded) vs
  layout switch (lastLayoutRef-tracked, runs on existing elements)
- **Drag collision resolution**: cy.on('free') after node drag — the dropped
  node KEEPS its position, overlapped nodes are pushed out along the axis of
  least penetration, cascading (guarded queue). Animated escape: 250ms
  ease-out glide; cascade math tracks accumulated target shifts so chain
  pushes (A→B→C) resolve correctly despite the animation
- **Circle layout removed** (user decision). Demo page (temp) built for
  Force-vs-Cola comparison with CDN dependency chains figured out
  (layout-base → cose-base → fcose; webcola→cola global bridge) — cola is
  the "hard no-overlap guarantee" fallback if fcose ever disappoints

**Gotchas:**
- tshark 4.x rejects `matches` on address-typed fields → octet IP matching
  solved via byte indexing (ip.dst[3]==n) — see ux/filters-apply-mode entry
- fcose ships no TS types → src/types/cytoscape-fcose.d.ts

**Branch state:** ux/node-collision-spacing — committed + pushed (stacked on
ux/filters-apply-mode → ux/animations-icons-polish, all unmerged per user);
archived as archive/ux/node-collision-spacing

**Next:** merge decision for the 3-branch stack; then zoom smooth/center
(P1), filter-honesty trio (P2), traffic-weight view (P3)

---


## 2026-10-22 (later) — ANIMATIONS/ICONS POLISH + APPLY-MODE FILTERING (ux/animations-icons-polish → ux/filters-apply-mode)

**Done:**

- **Animations & transitions polish** (ux/animations-icons-polish, stacked commits):
  - fade-slide-in / fade-in keyframes via Tailwind v4 @theme tokens (no plugins)
  - Detail panels slide-fade in on selection; keyed by node/edge id + packet index
    so the entrance re-triggers on every selection change
  - active:scale press feedback on all action buttons (context-sized: chips 0.95,
    full-width 0.97-0.98, icon buttons 0.9); transitions added where hover existed
    without them; packet rows deliberately excluded (row-scale looks wrong)
- **Node icons redesigned + clipped**: 32x32 viewBox, glyphs inside a 24x24 safe
  area; background-clip: node (icons no longer poke outside the circle); Cisco-
  style router, pass-through switch, rack server, brick-wall firewall, workstation
  client, question badge unknown. Icon preview page generated (temp)
- **Infinite scroll** on both packet lists (right panel + main table): pages APPEND
  on scroll-to-bottom, Prev/Next removed; race-guarded merges by packet index;
  'x of y loaded' / 'End of list' status footer
- **Debug tab hidden**: opt-in only — header checkbox (Debug, next to theme toggle,
  store-driven so it toggles instantly), ?debug URL param, or localStorage
- **Left sidebar scrollbar hidden entirely** (.no-scrollbar utility; wheel still
  scrolls; global slim-scrollbar experiment reverted — user rejected it)
- **Graph re-layout guards**: elements-update effect diffs node/edge ID sets —
  mode toggles / empty commits no longer tear down the graph; real changes
  debounced 400ms so typing settles into ONE re-layout
- **ux/filters-apply-mode (stacked branch):**
  - Apply-mode filtering: typed inputs are drafts; graph + packets update ONLY on
    "Apply Filters" (or Enter); dirty-aware button (blue when pending). Chips/
    scope/presets stay one-click-live. User: "button is very good"
  - IP octet matching: bare number = ANY octet equals it ('117' → x.x.x.117 AND
    117.x.x.x; '192' → x.192 + 192.*); dotted input stays CIDR prefix.
    Shared parse_ip_filter classifier; tshark 4.x REJECTED `matches` on
    address-typed fields → solved with byte-indexing (ip.dst[3]==n, works on
    arp.*.proto_ipv4 too); scapy octet-split. FULL parity verified across all
    forms (dst/src/ip × octet/cidr/exact/garbage) — but NOT yet verified live in
    the UI (running backend predates the change; verify after restart/deploy)
  - Isolate REMOVED entirely (user: "i don't need it") — button (panel +
    NodeDetails), store field, graph filtering, packet-table wiring; TODO updated
    (ux/isolate-to-quick-fill branch parked for a possible quick-fill follow-up)

**Branch state:** ux/filters-apply-mode — committed + pushed, NOT merged (user said
"don't merge"); ux/animations-icons-polish underneath it, also unmerged

**Next:**
- Restart backend + verify octet matching live (type 192 → .192 hosts appear)
- Then merge stack: ux/animations-icons-polish → ux/filters-apply-mode → main
- Remaining P1 feedback: zoom smooth/center, node collision spacing


## 2026-10-22 — LOOPBACK SELF-EDGE FIX + user feedback triage

**Done:**

- **First user feedback received (Polish) — translated, prioritized P1-P3, 10 branches
  created** (`fix/loopback-self-edge`, `ux/zoom-smooth-center`, `ux/node-collision-spacing`,
  `refactor/quick-filters-predefined`, `ux/quick-filter-empty-state`,
  `ux/protocol-select-all-none`, `ux/isolate-to-quick-fill`, `ux/external-nodes-dim`,
  `feat/traffic-weight-view`, `ux/animations-icons-polish`)
- **Branch conventions finalized (AGENTS.md + core.md):** categorized prefixes
  (fix/ux/feat/refactor/docs); finished work renamed local → `archive/<category>/<name>`;
  never delete merged branches local or remote. Existing branches renamed to match
  (archive/feat/*; ai-assistant + packet-decryption restored to feat/ — still in flight)
- **Loopback self-edge fix (merged to main c294f89, archived as
  archive/fix/loopback-self-edge):**
  - Backend `build_topology`: skip edge aggregation when src == dst — node packet
    counts keep the self-traffic, only the arrow is dropped
  - Backend `load_topology`: strip self-edges from cached topologies at load —
    pre-fix sessions (dedup-served JSON) render clean, no re-upload needed
  - Frontend: removed the first attempt at self-edge loop styling (user: "looks
    terrible") — dead code after the backend fix
  - Fixture: `test_self_traffic.pcapng` (loopback HTTP+DNS, LAN self-mDNS, host↔router
    context) next to test_drop.pcapng, gitignored

**Gotchas hit:**
- Session dedup (SHA256) serves stale cached topology JSON — a code fix doesn't
  retro-apply to already-uploaded sessions until re-upload; the load-time strip
  solves it properly
- Generated fixture initially used raw-IP loopback framing (no Ethernet) → parser
  mangled it (garbage IPs like 0.40.0.1); Npcap-style zero-MAC Ether framing fixed it.
  ⚠️ Multi-interface/mixed-linktype PCAPs may corrupt the topology — candidate TODO
- Core agent config updated by user mid-session: branch rules synced; commit bodies
  policy to confirm (subject-only vs body-when-valuable)

**Next:**
- `ux/zoom-smooth-center` + `ux/node-collision-spacing` (P1 quick wins)
- Then the P2 filter-honesty trio (quick-filters-predefined, empty-state,
  protocol-select-all-none, isolate-to-quick-fill)

---


## 2026-10-19 — LEFT PANEL OVERHAUL (feature/left-panel-filters merged to main)

**Done:**

- **Filter concept rework (multiple iterations with the user):**
  - Final shape: Search → Scope (All/Local/External, own section) → IP/Device → Port →
    Protocols → Quick Filters → Isolate/Reset (order per user spec)
  - **Any/Specify modes**: "Any IP" = single field matching src OR dst (octet prefix
    match: `192.` = 192.0.0.0/8 — no wildcard chars needed); "Specify" = Src/Dst pair,
    either can stay empty. Ports identical, strict equality (`443` ≠ `8443`)
  - Mode switches clear the inactive side; active-filter badge counts all variants
- **Protocol exclusion**: tri-state chips (off → include → exclude → off); excluded =
  struck-through rose chip; graph rule: node hidden only if ALL its protocols are
  excluded (Wireshark semantics). Chip list stays derived from the loaded capture
- **Quick Filters** (only non-redundant presets — rule: must combine different filter
  kinds): Plaintext passwords, Hide noise (excl ARP/DHCP/mDNS/SSDP), Port scans (SYN),
  Rejected (RST, new backend param) — renamed to plain language + purpose description
  shown below on click
- **Node isolation** now matches traffic TO/FROM node (either-side `ip=`), wins over
  manual IP filters — ARP ghost nodes stay visible
- **ARP visibility fixes**: IP filters match ARP protocol addresses (backend side);
  protocol exclusion uses `protocol_exclude` param; scapy default locally (.env) so
  dev == prod engine
- **Panel UX**: resizable sidebar (drag handle, 220–460px, persisted, dbl-click reset);
  removed Session Statistics panel; removed 'node' quick-fill from Src IP input
- **Local run**: backend uvicorn :8000 + vite :5173, NETVISOR_PACKET_SOURCE=scapy

**Files changed (key):**
```
src/components/graph/TopologyFilters.tsx  — full rework (modes, tri-state chips, recipes)
src/stores/ui.store.ts                    — filters shape (ip/srcIp/dstIp/srcPort/dstPort,
                                            excludedProtocols, rstOnly, sidebarWidth)
src/App.tsx                               — pruning wiring, resizable aside
src/hooks/use-graph-state.ts              — include/exclude graph rules, counts
src/api/sessions.api.ts                   — src_port/dst_port/protocol_exclude/rst_only params
src/components/stats/StatsPanel.tsx       — DELETED
```

**Next:**
- Retransmissions quick filter (backend capability first — see backend TODO P12)
- Verify filters against a larger real-world PCAP (this test capture is 36 packets)
- ✅ **DEPLOYED TO PROD (2026-10-19, user-verified)**: fresh dist built with
  `MSYS_NO_PATHCONV=1 VITE_API_URL=/backend/api`, whole dist/ copied to public_html;
  user confirmed working on netvisor.tomaszbyczek.pl
- ✅ Squash-merged to main (b87179b); branch kept as archive

---

## 2026-10-12 — Deployed to Production: netvisor.tomaszbyczek.pl 🚀

**Done:**

- **NetVisor deployed LIVE on SEOHost.pl shared hosting:**
  - Architecture: LiteSpeed serves built frontend from `public_html` at domain root;
    Passenger (Python 3.13.15) runs FastAPI under `/backend` sub-URI via custom WSGI bridge
  - Frontend built with `VITE_API_URL=/backend/api` — API calls hit the Passenger app
  - User verified in browser: **graph renders, PCAP upload works**
  - Packet table/dissection/stream endpoints → 503 (no tshark on shared hosting — by design;
    Scapy fallback P11.5 will restore them)

- **Build gotcha (recorded for eternity):**
  - Git-bash MSYS silently converts `VITE_API_URL=/backend/api` to
    `C:\Program Files\Git\backend\api` — the bundle then requested
    `file:///C:/Program%20Files/Git/backend/api/...` in the browser
  - Fix: build with `MSYS_NO_PATHCONV=1`

- **Manual deploy flow (to be automated as CI/CD):**
  1. `MSYS_NO_PATHCONV=1 VITE_API_URL=/backend/api npm run build`
  2. tar backend src + passenger_wsgi.py + requirements.txt + frontend dist
  3. scp/FTP → extract → backend files to app root, dist/* to public_html
  4. Panel: restart app
  - Full guide: `docs/DEPLOY_SHARED_HOSTING.md`

**Pending:**
- Google OAuth: origins added in Google Console ✅ (user). Remaining:
  - `GET /api/config` endpoint implemented (2026-10-12) — serves `googleClientId` at runtime;
    `main.tsx` boots async, mounts `GoogleOAuthProvider` only when ID present
  - **Same config for local + prod:** values live backend-side only —
    `NETVISOR_GOOGLE_CLIENT_ID` + `NETVISOR_JWT_SECRET` in panel env vars (prod) /
    `netvisor-backend/.env` (local). Frontend needs NO build-time IDs anymore.
  - User: pasted client ID into `.env` ✅ + panel env var ✅ (2026-10-12)
  - Verified locally: `/api/config` serves the real client ID after backend restart ✅
  - [ ] NEXT: deploy config-endpoint changes to prod (upload config.py + main.py, restart,
        verify `/backend/api/config`) + re-upload rebuilt dist to public_html → browser test
- Backend API base is build-time only (`VITE_API_URL`) — consider runtime config if
  the same bundle must serve multiple hosts.

**Next:**
- P11.5 Scapy fallback → restores packet features on the live site
- P11 CD pipeline → automate deploys (GitHub Actions: test → build → FTP)

---

## 2026-10-07 — Light Mode + Follow TCP Stream + Filter Panel Overhaul

**Done:**

- **Branch management:**
  - Created `feature/graph-ux-tcp-stream`, `feature/packet-decryption`, `feature/left-panel-filters`, `feature/ai-assistant`, `feature/light-mode`
  - Squash-merged: Follow TCP Stream (`ad27f0e`), light mode (`97e9bfa`), filter overhaul (`8211a88`)
  - AGENTS.md rule added: **never delete merged feature branches** (archive only)
  - Rescued a git mess: filter work was sitting uncommitted on main (forgot to switch branches) — stashed, synced `feature/left-panel-filters` with main, clean pop, proper commit

- **Follow TCP Stream (Wireshark-style):**
  - Packet rows carry `tcp.stream`; `?stream=N` filter on `/packets`
  - New `/streams/{n}/endpoints` endpoint (stream endpoint IPs + packet count)
  - Follow/Stop button in PacketDetails (TCP packets only); pulsing banners in graph + packets views
  - Graph narrows to stream endpoints; packet table + node/edge lists filtered
  - Clear All Filters + reset stop following

- **Light mode:**
  - Palette remap trick: `html.light` remaps Tailwind vars in index.css (zinc scale inverted, `*-950` tints → `*-50`, protocol chips `*-900/40` → light tints with dark `*-800` text, `*-300/*-400` text accents darkened) — zero class refactoring
  - Theme in ui.store (localStorage persisted, applied at module load — no flash); Sun/Moon toggle in AppHeader
  - NetworkGraph theme-aware labels/selection/edges + live restyle on toggle
  - User feedback round: protocol filter chips unreadable in light mode → contrast fixed

- **Left panel filter overhaul (Wireshark-grade, newbie UI):**
  - 🔍 Search (case-insensitive Info column), 🌐 IP/Device with direction (Either/Source/Dest) + "use node" button + Local/External subnet scope (dominant /24 computed client-side)
  - 🔌 Free-text multi-port input — spinner removed, OR semantics (`443, 8443` / `443 or 8443` / `443||8443`), hint shown
  - ⚡ Quick Filters: Local only, External only, DNS, Plaintext auth, Scans (SYN no ACK) — all toggleable
  - **Min-packets slider removed entirely** (user decision — "what the hell is that anyway")
  - Graph prunes to nodes with matching packets via new `/packets/endpoints` endpoint (user spotted ghost nodes with port=443; fixed)
  - Wireshark 4.x quirk: display filters need lowercase `_ws.col.info`

**Files changed (main highlights):**
```
src/index.css                                  — light palette remap
src/stores/ui.store.ts                         — theme, followedStream, filters shape (no minPackets)
src/components/graph/TopologyFilters.tsx       — full rebuild (search/IP/protocols/port/recipes)
src/components/packets/PacketDetails.tsx       — Follow TCP Stream button
src/components/packets/PacketTable.tsx         — all filter params
src/components/auth/AppHeader.tsx              — theme toggle
src/components/graph/NetworkGraph.tsx          — theme-aware styles
src/App.tsx                                    — stream + filter endpoint pruning, localSubnet
src/api/sessions.api.ts                        — stream/endpoints APIs, multi-port
```

**Current state:**
- ✅ All merged to main; feature branches archived (kept per AGENTS.md rule)
- ✅ Browser-verified by user: filters, Follow TCP Stream, light mode, dissection flow
- ⚠️ P1 queued: phantom topology nodes investigation (ARP probe targets becoming nodes)

**Next:**
- FIRST: investigate why topology has many nodes/edges with no real packets (P1 in TODO)
- Then: `feature/graph-ux-tcp-stream` leftovers (readability, icons, formatting, Show-on-Graph marker)
- Flagship: `feature/ai-assistant` (chat, analyze, explain-packet), `feature/packet-decryption`

---

## 2026-10-01 — Packet Table View + Unified Detail Pane + Bug Fixes

**Done:**

- **Full manual test pass (backend 7.1–7.6, frontend 2.1–2.6):**
  - All 14 tests passed (upload, retrieval, tshark filtering, payload, deletion, cleanup)
  - Vite proxy forwarding verified end-to-end
  - Test data cleaned up afterwards

- **Bug fixes:**
  - "My Sessions" from graph view — `App.tsx` render order bug (`activeTopology` checked before `showMySessions`); fixed via `handleMySessions` clearing topology
  - Logout blank page — already handled by `MySessions` `!user` state
  - UTF-8 mojibake — tshark output decoded as cp1252 on Windows (`·` → `Â·` in TCP flags, mangled arrows); fixed with `encoding="utf-8"` on all tshark calls
  - Removed stale shadcn/ui references from agent docs; fixed pnpm→npm; deleted unused duplicate `FileDropzone`

- **Packet table view (squash-merged to main as `6fc366e`):**
  - Graph | Packets main view toggle in header (`mainView` in ui.store)
  - `PacketTable` — full-width Wireshark-style table (#, Time, Src, Dst, Proto, Len, Info), 50/page, protocol colors, respects node isolation + protocol filters
  - `PacketDetails` — collapsible protocol dissection tree, Wireshark-style hex dump (offset|hex|ascii), copy hex, "Show on Graph"
  - Resizable right sidebar (drag handle, 240–640px)
  - Protocol filter toggles now apply to the packet table (backend accepts comma-separated protocols → `(tcp||udp)`)
  - Legend moved to toggleable floating panel

- **Unified right pane:**
  - `NodeDetails`/`EdgeDetails` rewritten with compact `PacketList` (Wireshark rows)
  - `PacketFilterBar` deleted (dead code); protocol colors extracted to `lib/protocol-colors.ts`
  - Clicking a packet in node/edge context opens full `PacketDetails`
  - Back button returns to node/edge; X closes the whole panel; selection kept as back-context

**Files changed:**
```
src/App.tsx                                     — view toggle, resize handle, pane wiring, handleMySessions
src/api/sessions.api.ts                         — fetchPacketDetail, PacketLayer/PacketDetail types
src/components/packets/PacketTable.tsx          — NEW
src/components/packets/PacketDetails.tsx        — NEW
src/components/details/PacketList.tsx           — NEW
src/components/details/NodeDetails.tsx          — rewritten (PacketList)
src/components/details/EdgeDetails.tsx          — rewritten (PacketList)
src/components/details/PacketFilterBar.tsx      — DELETED
src/components/graph/GraphControls.tsx          — Graph|Packets toggle, Legend button
src/components/upload/FileDropzone.tsx          — DELETED
src/lib/protocol-colors.ts                      — NEW (shared protocol colors)
src/stores/ui.store.ts                          — mainView, selectedPacketIndex, showLegend, selection semantics
```

**Current state:**
- ✅ Packet table + dissection flow fully working (backend + frontend)
- ✅ Resizable sidebars, working protocol filters in both views
- ⚠️ Manual browser test of full packet-table flow still pending
- ⚠️ UI polish needed: readability, graph icons, formatting (TODO Priority 5)

**Next:**
- Feature branches created: `feature/packet-decryption`, `feature/graph-ux-tcp-stream`
- See TODO Priority 5 (UX) + backend TODO Priority 9 (deployment)

---

## 2026-09-16 — SVG Device Icons + New Node Types

**Done:**

- **Updated `src/types/network.types.ts`:**
  - Expanded `NodeType` union: `"router" | "switch" | "server" | "firewall" | "client" | "unknown"`

- **Updated `src/components/graph/NetworkGraph.tsx`:**
  - Added `NODE_ICONS` — SVG data URIs for each device type:
    - Router: arrows (in/out)
    - Switch: box with 4 port dots
    - Server: rack monitor with status LEDs
    - Firewall: shield with exclamation
    - Client: person silhouette
    - Unknown: question mark circle
  - Updated `NODE_COLORS` — added `switch` (violet) and `firewall` (red)
  - Updated node stylesheet:
    - `background-image`: renders SVG icon per node type
    - `background-fit: cover`, `background-clip: none`
    - `border-width: 2` with type-matching border color
    - Node size increased (min 32, max 70) to fit icons
  - Icons render as colored circle background with white SVG icon overlaid

- **Updated `src/components/graph/GraphLegend.tsx`:**
  - Shows all 6 device types: Router, Switch, Server, Firewall, Client, Unknown
  - Each with color dot + emoji icon

- **Updated `src/components/details/NodeDetails.tsx`:**
  - Color dot uses `TYPE_COLORS` mapping object instead of nested ternaries
  - Handles all 6 device types correctly

**Files changed:**
```
src/types/network.types.ts              — Expanded NodeType union
src/components/graph/NetworkGraph.tsx    — SVG icons + new colors + updated stylesheet
src/components/graph/GraphLegend.tsx     — All 6 device types
src/components/details/NodeDetails.tsx   — Type color mapping object
```

**Current state:**
- ✅ TypeScript compiles clean
- ✅ SVG icons render on graph nodes
- ✅ All 6 device types supported
- ✅ Google OAuth verified working

**Next:**
- **FIX:** Packets 500 error — tshark output parser offset/slicing bug
- **FIX:** AllSessions "Load" button — verify topology loads into graph
- **TEST:** Device type detection + SVG icons with real PCAP files
- **TEST:** Topology filters in browser

---

## 2026-09-15 — Smart Hybrid Architecture: Frontend (API + Filters + Packet Drill-Down)

**Done:**

**Phase 1-3b: API Layer Updates:**
- **Updated `sessions.api.ts`:**
  - Replaced `PacketHeader` interface with `FilteredPacket` (new fields: `timestampFormatted`, no `id`, no `headers`)
  - Replaced `PaginatedPackets` with `FilteredPacketsResponse` (adds `filterApplied` field)
  - Updated `fetchPackets()` function: now accepts `protocol`, `port`, `srcIp`, `dstIp`, `search` params (tshark-based filtering)
  - Added `checkTsharkStatus()` function for tshark availability check
- **Updated `NodeDetails.tsx`:**
  - Uses `FilteredPacket` instead of `PacketHeader`
  - Uses `pkt.timestampFormatted` instead of `formatTime(pkt.timestamp)`
  - Uses `pkt.packetIndex` as key instead of `pkt.id`
  - Removed unused `formatTime` function
- **Updated `EdgeDetails.tsx`:**
  - Same changes as NodeDetails

**Phase 4: Topology Filters UI:**
- **Updated `stores/ui.store.ts`:**
  - Added `isolatedNodeId: string | null` to `filters` — isolates traffic to/from a node
  - Added `maxPackets: number` to `filters` — slider range from topology data
  - Added `toggleProtocol(proto)` action — toggles a protocol in the filter array
  - Added `setIsolatedNode(nodeId)` action — toggles isolation on/off for a node
  - Updated `reset()` to clear new fields
- **Updated `hooks/use-graph-state.ts`:**
  - Added `availableProtocols` — computed from topology: extracts all unique protocols from nodes + edges
  - Added `maxPacketCount` — computed from topology: max `totalPackets` across all nodes
  - Added `activeFilterCount` — counts how many filter categories are active
  - Enhanced `filteredElements` logic:
    - Protocol filter: shows nodes that use at least one selected protocol
    - Min packets filter: shows nodes with enough traffic
    - Node isolation: shows only the isolated node + its direct connections
    - Edge protocol filter: also filters edges by selected protocols
    - Re-prunes nodes that lose all edges after edge filtering (keeps isolated node always)
- **Created `components/graph/TopologyFilters.tsx`:**
  - Protocol toggle buttons with color coding per protocol (TCP=blue, UDP=purple, HTTP=green, TLS=emerald, DNS=yellow, ICMP=orange, ARP=pink, SSH=cyan, FTP=rose, SMTP=indigo, DHCP=teal)
  - Selected buttons show checkmark + solid color, unselected show outline
  - Min packets range slider (0 to maxPacketCount, auto-step based on range)
  - "Isolate Selected Node" button — only enabled when a node is selected
  - "Clear All Filters" button — resets protocols + slider + isolation
  - All reads/writes via Zustand `useUiStore`
- **Updated `App.tsx`:**
  - Imported and rendered `TopologyFilters` in the left sidebar (between GraphLegend and StatsPanel)
  - Passed `availableProtocols` and `maxPacketCount` from `useGraphState`
  - Widened sidebar from `w-56` to `w-64` for better filter button layout

**Phase 5: Packet Drill-Down Filter Bar:**
- **Created `components/details/PacketFilterBar.tsx`:**
  - Protocol dropdown: All, TCP, UDP, HTTP, HTTPS/TLS, DNS, ICMP, SSH, ARP, FTP, SMTP, DHCP
  - Port dropdown: All, 80 (HTTP), 443 (HTTPS), 53 (DNS), 22 (SSH), 25 (SMTP), 21 (FTP), 3389 (RDP), 8080
  - Search input with debouncing (300ms) + clear button
  - Status line: "Showing X of Y packets" + "Clear filters" link
  - Error handling: amber warning bar for tshark not installed or other errors
  - Color-coded packet rows by protocol:
    - Each protocol has a unique dot color + row hover background
    - Colored dot + protocol text inline (not a badge)
  - Packet display: srcIp:srcPort → dstIp:dstPort, timestamp, info
  - Hex payload click-to-expand (lazy-loaded from backend)
  - Pagination (30 per page, auto-reset page on filter change)
  - Calls `fetchPackets()` with `protocol`, `port`, `srcIp`, `dstIp`, `search` params
- **Rewrote `NodeDetails.tsx`:**
  - Replaced inline packet list with `<PacketFilterBar sessionId={sessionId} srcIp={node.id} />`
  - Added "Isolate This Node" button (uses `setIsolatedNode(node.id)`)
  - Shows "Stop Isolating" when node is already isolated
  - Removed all packet state management (moved to PacketFilterBar)
  - Much simpler: stats + isolate button + expand toggle + PacketFilterBar
- **Rewrote `EdgeDetails.tsx`:**
  - Replaced inline packet list with `<PacketFilterBar sessionId={sessionId} srcIp={edge.source} dstIp={edge.target} />`
  - Removed all packet state management (moved to PacketFilterBar)
  - Much simpler: stats + expand toggle + PacketFilterBar

**Verification:**
- ✅ TypeScript compiles clean (`tsc --noEmit` passes)
- ✅ All imports resolve
- ✅ Zustand store actions integrate with filter components

**Current state:**
- ✅ Frontend API layer updated for new backend schema
- ✅ Both detail panels use PacketFilterBar with full filtering
- ✅ Topology filters panel implemented in left sidebar
- ✅ Protocol-colored packet rows
- ✅ TypeScript compiles clean
- ✅ Dagre layout works (`cytoscape-dagre` installed + registered)
- ✅ AllSessions page — accessible from upload screen footer ("Sessions (N)" button)
- ✅ Session counter updates on upload/session list load
- ✅ Google OAuth works (verified 2026-09-16)

**Testing results (2026-09-15 evening session):**

| Feature | Status | Notes |
|---------|--------|-------|
| Upload PCAP (anonymous) | ✅ OK | Graph renders with nodes and edges |
| Upload PCAP (logged in) | ⚠️ Not tested | Google OAuth not tested this session |
| Graph visualization | ✅ OK | Nodes, edges, selection all work |
| Dagre layout | ✅ OK | cytoscape-dagre registered, no crash |
| Session history ("Sessions" button) | ⚠️ Bug | "All Sessions" page loads (GET /sessions returns 200), but users report they can't see previously loaded PCAP sessions. Possible issue: AllSessions component loads OK but the "Load" button may not correctly wire the topology data into the query cache before calling `onBack()`. Or sessions uploaded before DB reset are lost (the DB was nuked and rebuilt today). |
| Packet drill-down (click node) | ❌ **Broken** | Expanding packet list shows "Failed to load packets". Backend returns **500** error, not tshark 503. tshark is installed and works when called directly with the same arguments from Python CLI. The bug is in the backend tshark output parser or offset/slicing logic. |
| Topology filters | ⚠️ Not tested | Implemented but not verified in browser today |
| Log/debug panel | ✅ OK | No cp1252 crash, logs show properly |

**Bugs found during testing:**
1. **CRITICAL: Packets 500 error** — `GET /api/sessions/{id}/packets` returns 500 Internal Server Error. tshark works when called directly from Python. The bug is in `filter_packets()` — the count command and fetch command return different `frame.number` sequences, causing the offset logic to skip all packet results. The fix is to not rely on frame numbers for pagination — read all packets up to `page * pageSize`, then slice from the correct offset.
2. **Session list not showing past sessions** — Users report they can't see previously loaded PCAP sessions. This is partly because the DB was nuked today (old `netvisor.db` was stale — missing `user_id` column from migration `7a9ed7812213`). All previous session data was lost. Need to verify fresh uploads show up correctly in the All Sessions page going forward.
3. **AllSessions `useEffect` data loading** — Was initially written with `useState()` (wrong hook!) instead of `useEffect()` for the initial fetch. Fixed, but needs re-test.
4. **Duplicate imports in App.tsx** — Had duplicate import blocks (lines 131-136) from incremental edits. Fixed in the cleanup rewrite.

**Files changed:**
```
src/api/sessions.api.ts          — FilteredPacket, new params, checkTsharkStatus()
src/stores/ui.store.ts           — isolatedNodeId, maxPackets, toggleProtocol, setIsolatedNode
src/hooks/use-graph-state.ts     — availableProtocols, maxPacketCount, activeFilterCount, isolate logic
src/components/graph/TopologyFilters.tsx   — NEW: filter panel (protocol toggles, slider, isolate)
src/components/graph/GraphControls.tsx     — Unchanged
src/components/graph/GraphLegend.tsx       — Unchanged
src/components/graph/NetworkGraph.tsx      — Added cytoscape-dagre import + registration
src/components/details/PacketFilterBar.tsx — NEW: Wireshark-style filter bar with dropdowns
src/components/details/NodeDetails.tsx     — Rewritten: uses PacketFilterBar + isolate button
src/components/details/EdgeDetails.tsx     — Rewritten: uses PacketFilterBar
src/components/sessions/AllSessions.tsx    — NEW: all-sessions page for anonymous users
src/App.tsx                       — Wired TopologyFilters, AllSessions, session counter in footer
```

**Next:**
- **FIX: Packets 500 error** — The tshark output parser has an offset slicing bug. Frame numbers from count vs fetch may differ. Fix: use `-c` to limit directly instead of counting + offset slicing, or fix the offset logic to correctly map frame indices.
- **FIX: AllSessions Load button** — Verify topology is correctly loaded into graph view when clicking "Load" on the All Sessions page. May need to verify the `queryClient.setQueryData` call + `onBack()` flow.
- **TEST: Topology filters** — Toggle protocols, drag slider, isolate node — verify graph re-renders
- **TEST: Google OAuth** — Still broken? Need to debug
- Add favicon.svg
- Remove duplicate FileDropzone (standalone vs inline in App.tsx)
- Add test framework (vitest + testing-library)

---

**Done:**
- Changed auth to **username-based** login (removed display_name concept entirely)
- Registration form: username + email + password
- Login form: "Username or email" + password
- `UserResponse` type: `username` replaces `displayName`
- Auth API: `register(username, email, password)`, `login(usernameOrEmail, password)`
- Auth store: updated signatures to match new API
- `AppHeader`: shows `username` instead of `displayName`
- Added structured logging:
  - `src/utils/logger.ts` — logs to console AND in-app store
  - `src/stores/log.store.ts` — zustand store holding last 200 log entries
  - `src/components/DebugLogPanel.tsx` — floating collapsible panel at bottom of screen
  - Auth API calls logged with URL, params, status, errors
  - Auth store operations logged (register/login/logout attempts + results)
- Fixed `VITE_API_URL` in `.env` — was pointing to wrong port `8080`, now uses Vite proxy `/api`

**Current state:**
- Frontend compiles clean, logging infrastructure in place
- **UNRESOLVED:** Browser requests never reach backend — Vite proxy not forwarding `/api` to `localhost:8000`
- DebugLogPanel is mounted on all screens (upload, graph, my sessions)

**Files changed/created:**
```
src/api/auth.api.ts              — register/login signatures, UserResponse updated
src/stores/auth.store.ts         — updated register/login signatures
src/stores/log.store.ts          — NEW: log entry store (zustand)
src/utils/logger.ts              — NEW: logger (console + store)
src/components/DebugLogPanel.tsx  — NEW: floating debug log panel
src/components/auth/LoginModal.tsx — username field, removed displayName
src/components/auth/AppHeader.tsx  — shows username
src/App.tsx                       — mounts DebugLogPanel
```

**Next:**
- **FIX:** Vite proxy not forwarding requests to backend
- [x] Fix zombie node/uvicorn processes on Windows — use PowerShell `Stop-Process -Force` to kill all node/python processes
- Add auth tests

---

## 2026-09-13 — Frontend-Backend Integration + Google OAuth + Architecture Brainstorming

**Done:**
- **Fixed Vite Proxy Configuration:**
  - Enhanced `vite.config.ts` with proper proxy settings
  - Added `secure: false` and proper `rewrite` function
  - Added request/response logging middleware for debugging
  - Added error handling for proxy failures

- **Enabled Google OAuth Integration:**
  - Added `<meta http-equiv="Cross-Origin-Opener-Policy" content="same-origin-allow-popups" />` to index.html
  - Google OAuth sign-in creates user accounts automatically
  - User configured Google Cloud Console with authorized origins

- **UI Improvements:**
  - Updated `.env.example` with correct API URL
  - Enhanced README with features list and configuration details

- **Session Persistence Architecture Brainstorming:**
  - Identified requirements: investigation mode workflow, anonymous cookie sessions, stateless processes
  - Analyzed 4 comprehensive architectural approaches for session persistence
  - Created `TEMP_SESSION_PERSISTENCE_APPROACHES.md` with detailed analysis
  - Recommended Approach 2 ("Smart Hybrid"): DB + S3 only, minimal complexity
  - Designed cookie-based anonymous session management (single session limit)
  - Planned PCAP storage optimization for self-hosted deployment

**Current state:**
- ✅ Vite proxy successfully forwards requests to backend
- ✅ Google OAuth sign-in creates user accounts
- ✅ Debug logs show proper request/response flow
- ✅ Branch `feature/session-persistence-storage-architecture` created and pushed
- ✅ Architecture documentation created for next session

**Files changed/created:**
```
vite.config.ts             — Enhanced proxy configuration
index.html                 — Added COOP meta tag
.env.example               — Updated with correct API URL
TEMP_SESSION_PERSISTENCE_APPROACHES.md — Architecture analysis
SESSION_LOG_2026-09-13.md — Session documentation
README.md                  — Updated with features
```

**Next:**
- Review session persistence approaches (TEMP_SESSION_PERSISTENCE_APPROACHES.md) and make architecture decision
- Design cookie-based anonymous session management (single session limit, expires with cookie)
- Implement PCAP upload flow with external storage (MinIO/S3) and topology JSON generation
- Add protocol filter UI and wire it into graph view
- Add min-packets filter UI and wire it into graph view
- Remove duplicate FileDropzone component (standalone vs inline in App.tsx)
- Fix TopologyResponse.elements typing - currently typed as dict, causes as unknown casts
- Fix _classify_host function to return 'router' type (currently only server/client)
- Ensure graph resizes correctly on window resize
- Implement responsive layout for mobile/tablet

**Notes:**
- User had port typo in Google Cloud Console (5137 vs 5173) - needs verification
- Cleanup script (`cleanup-processes.sh`) works well for Windows process management
- Session persistence work will continue on branch: `feature/session-persistence-storage-architecture`

---

## 2026-07-01 — GitHub Tools + Session Hooks

**Done:**
- Installed `gh-axi` globally (`npm install -g gh-axi` v0.1.24) — token-efficient GitHub CLI for agents
- Installed `gh` CLI via winget (v2.95.0)
- Authenticated `gh` as `Byku98`
- Updated global agent (`~/.config/opencode/agent/core.md`) with Git & GitHub security rules and `gh-axi` as primary tool
- Created feature branch `feature/cytoscape-integration`
- Created `docs/TODO.md` with prioritized task list

**Next:**
- Cytoscape.js integration (install deps, implement `NetworkGraph`, `GraphControls`, `GraphLegend`)
- Wire `StatsPanel` into the app
- Implement post-upload navigation (currently no state transition after successful upload)
- Implement `NodeDetails` and `EdgeDetails` panels (currently stubs)
- Fix remaining Polish strings in `GraphControls.tsx` and `GraphLegend.tsx`
- Fix GitHub link in `App.tsx` (points to wrong URL)
- Consider adding routing if multiple views are needed

**Notes:**
- `gh` API access is limited — token doesn't have `repo` scope for private repos via API, but git push/fetch works
- `gh-axi` can't find the repo via API — fall back to raw `gh` or git for this repo until token scope is updated

---

## 2026-06-30 — Documentation Setup

**Done:**
- Rewrote `README.md` in English (was Polish), fixed TypeScript badge (5->6), removed `react-cytoscapejs` from tech stack
- Created `LICENSE` (MIT) — was referenced but missing
- Created `.env.example` with `VITE_API_URL`
- Created `CONTRIBUTING.md` — dev setup, branch naming, commit conventions, code style, PR process
- Created `docs/architecture.md` — data flow, state management, component hierarchy with Mermaid diagrams
- Added JSDoc/TSDoc to all source files (types, API, hooks, store, components)
- Translated all Polish UI strings to English in components
- Deleted `src/components/upload/index.ts` barrel export (violated project rules)
- Verified build passes (`tsc --noEmit` + `vite build`)

**Next:**
- Cytoscape.js integration (install deps, implement `NetworkGraph`, `GraphControls`, `GraphLegend`)
- Wire `StatsPanel` into the app (rendered but not connected)
- Implement post-upload navigation (currently no state transition after successful upload)
- Implement `NodeDetails` and `EdgeDetails` panels (currently stubs)
- Consider adding routing if multiple views are needed

**Notes:**
- Project uses `npm` (has `package-lock.json`), not `pnpm` — AGENTS.md and agent configs reference `pnpm` but the actual toolchain is npm
- `shadcn/ui` is mentioned in AGENTS.md but `src/components/ui/` directory does not exist and no shadcn packages are installed

---

## 2026-07-21 — MCP Deployment Server Fix

**Done:**
- Tested MCP deployment server at `192.168.1.125:30000` — health OK, all 11 tools registered, but MCP SSE transport broken
- Root cause: `express.json()` middleware consumed request body stream before `SSEServerTransport.handlePostMessage()` could read it ("stream is not readable")
- SSH'd into `192.168.1.125`, found MCP server as K8s deployment in `mcp-system` namespace (NodePort 3000→30000)
- Fixed `dist/index.js` — added path check to skip JSON body parsing for `/messages` route
- Rebuilt Docker image, pushed to `localhost:30500` registry, rolled out K8s deployment
- Verified end-to-end: `initialize`, `tools/list`, `create_project`, `list_files`, `delete_project` all working
- Updated `docs/TODO.md` — marked MCP fix as complete

**Next:**
- Cytoscape.js integration (install deps, implement NetworkGraph, GraphControls, GraphLegend)
- Wire StatsPanel into the app
- Implement post-upload navigation
- Implement NodeDetails and EdgeDetails panels

**Notes:**
- Server at `/opt/cicd/` only has `mcp-deployment` and `local-registry` — old projects cleaned up
- Backup of original `dist/index.js` saved as `dist/index.js.bak` on the server
- opencode deploy subagent should now work with MCP tools

---

## 2026-07-21 — Agent Deployment Rules Update

**Done:**
- Updated global agent config (`~/.config/opencode/agents/core.md`) with deployment workflow section
- Defined 3 deployment types: Quick Run (local verify, no MCP/git), Deploy Locally (MCP + git via deploy subagent), Push (git only)
- Changed MCP rule from blanket "do not use" to "use ONLY for local deployment tasks"

**Next:**
- Cytoscape.js integration (install deps, implement NetworkGraph, GraphControls, GraphLegend)
- Wire StatsPanel into the app
- Implement post-upload navigation
- Implement NodeDetails and EdgeDetails panels

---

## 2026-07-21 22:00 — MCP Server Docker Access Fix

**Done:**
- Fixed MCP server Docker access — pod had no Docker CLI or host Docker socket access
- Updated MCP Dockerfile to install `docker-cli`
- Mounted host Docker socket (`/var/run/docker.sock`) in MCP K8s deployment
- Result: MCP server can now build Docker images on the host server
- Updated `docs/deploy.md` to document this behavior

**Next:**
- Cytoscape.js integration (install deps, implement NetworkGraph, GraphControls, GraphLegend)
- Wire StatsPanel into the app
- Implement post-upload navigation
- Implement NodeDetails and EdgeDetails panels

**Notes:**
- MCP pod uses host Docker daemon directly via socket mount — builds happen on the host, not inside the pod

---

## 2026-07-21 22:45 — NetVisor Agent Created

**Done:**
- Created `~/.config/opencode/agents/netvisor.md` as primary agent for NetVisor frontend work
- Can invoke `core` subagent for general coding tasks
- Can invoke `deploy` subagent for deployment tasks
- Always shows deployment URL after every deployment
- Includes all NetVisor-specific tech stack and coding rules

**Next:**
- Cytoscape.js integration (install deps, implement NetworkGraph, GraphControls, GraphLegend)
- Wire StatsPanel into the app
- Implement post-upload navigation
- Implement NodeDetails and EdgeDetails panels

---

## 2026-07-29 — Backend Architecture Design

**Done:**
- Audited current state: frontend scaffolded (upload works, graph/details are stubs), backend is empty
- Resolved tech stack: confirmed **Python + FastAPI** (was contradicted by backend's Java spec)
- Brainstormed DB vs stateless → decided on **SQLite + local file storage**
- Designed full backend architecture — see `netvisor-backend/docs/` for full design

**Decisions:**
- Backend uses FastAPI + SQLAlchemy + Alembic + SQLite + scapy
- 4 tables: sessions, nodes, edges, packets (headers only, lazy-load payload)
- 6 API endpoints (upload, sessions CRUD, packet drill-down)
- Full design doc + session log + TODO now live in `netvisor-backend/docs/`

**Next:**
- Implement backend (FastAPI + SQLAlchemy + Alembic + scapy PCAP parser)
- Wire frontend to real backend endpoints
- Cytoscape.js integration
- Post-upload navigation + detail panels with lazy-loaded packet drill-down

---

## 2026-07-29 — Full Implementation (Backend + Frontend Graph)

**Done:**
- Built complete backend: FastAPI + SQLAlchemy + Alembic + scapy + SQLite
- Backend: 4 ORM models, 6 API endpoints, PCAP parser, topology builder
- Backend: Alembic initial migration (4 tables + 3 indexes)
- Backend verified running on `localhost:8000`
- Installed Cytoscape.js + @types/cytoscape in frontend
- Fixed Vite proxy: 8080 → 8000
- Implemented `NetworkGraph` with Cytoscape.js (4 layouts: COSE, Dagre, Circle, Grid)
- Implemented `GraphControls` layout switcher
- Implemented `GraphLegend` with node type colors
- Implemented post-upload flow: upload screen → graph view transition, back button
- Implemented `NodeDetails` with full stats + paginated packet list + lazy-load hex payload
- Implemented `EdgeDetails` with full stats + paginated packet list + lazy-load hex payload
- Created `sessions.api.ts` with all session/packet API functions
- TypeScript clean, Vite build passes

**Next:**
- Session history UI (list past sessions from backend)
- Wire filtering UI (protocol/packet filters exist in store, not wired to graph)
- Responsive layout polish
- Test end-to-end with real PCAP files

---

## 2026-09-20 — Inline Sessions + Navigation Overhaul

**Done:**

- **Inline past sessions on upload screen:**
  - Anonymous users see "Past Sessions" section below the dropzone
  - Each session shows filename, packets, bytes, hosts, date
  - Load button fetches topology and switches to graph view
  - Delete button with confirmation, removes from list immediately
  - Sessions scoped by cookie — only shows current user's sessions

- **My Sessions page (logged-in users):**
  - Accessible from profile dropdown → "My Sessions"
  - Shows all user's sessions with Load + Delete buttons
  - "New Session" button in header to go back to upload
  - Empty state with "Upload PCAP" call-to-action

- **Navigation overhaul:**
  - Removed back button (←) from header
  - NetVisor logo is now clickable — navigates home from anywhere
  - Profile dropdown: New Session, My Sessions, Logout
  - `activeTopology` is now a state variable (not derived from mutation cache)
  - `handleHome()` clears topology, resets UI, removes query cache

- **Vite config:**
  - Added `strictPort: true` — always runs on 5173, crashes if occupied
  - Kills zombie processes properly before starting

- **Bug fixes:**
  - Fixed graph not clearing when clicking logo (mutation cache persisted)
  - Fixed duplicate `handleLoadSession` in upload screen section
  - Removed unused `AllSessions` component import and state

**Files changed:**
```
src/App.tsx                              — Inline sessions, navigation, state management
src/components/auth/AppHeader.tsx        — Logo as home link, New Session + My Sessions in dropdown
src/components/sessions/MySessions.tsx   — Load + Delete buttons, New Session header button
vite.config.ts                           — strictPort: true
```

**Current state:**
- ✅ Anonymous users see past sessions on upload screen
- ✅ Logged-in users access sessions via dropdown → My Sessions
- ✅ Logo navigates home from anywhere
- ✅ Session dedup works (backend checksum)
- ⚠️ "My Sessions" not accessible from graph view (dropdown doesn't show it)
- ⚠️ Logout from My Sessions shows blank page

**Next:**
- Fix "My Sessions" not accessible from graph view
- Fix logout redirect to upload screen
- UI appearance polish for packet drill-down and sidebar
