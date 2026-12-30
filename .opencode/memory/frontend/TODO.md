# TODO — Frontend (INDEX of GitHub issues)

> Since 2026-12-14 this file is an INDEX, not a tracker: every actionable item
> lives as a GitHub issue in `Byku98/Netvisor` and on the "NetVisor roadmap"
> project (users/Byku98/projects/1) with Area/Wave/Status. New work: create
> the issue FIRST, then reference it here. Historical narrative lives in the
> session logs (`.opencode/memory/frontend/SESSION_LOG.md`) and in the issues.

Work on `fix/`, `ux/`, `feat/` or `refactor/` branches — one logical change per branch.

## Operational rules (stay here — binding)

- **SESSION CONSTRAINT (2026-12-21, user):** user is on another network
  (not at home) — **DO NOT deploy to the local k3s lab cluster**. Session
  scope is limited to **local PC tests + demo updates** only.
- **WARN + WAIT rule (BINDING, user 2026-12-05):** before every tag/push
  touching prod/demo, the orchestrator WARNS the user and WAITS for OK
  (applies to the v1.16.0 push/release carrying the rebuilt agent binary).
- Branch naming prefixes (`fix/`, `ux/`, `feat/`, `refactor/`, `docs/`),
  one logical change per branch, squash-merge to `main`, push work branches
  at creation, delete local AND remote branch after squash-merge
  (`git push origin --delete <name>`); parked unmerged work lives under
  `parked/<name>` on origin (AGENTS.md, 2026-12-22).
- **DEMO-ONLY analytics (user decision 2026-11-27):** GA4 tracking runs ONLY
  on the public demo (netvisor.tomaszbyczek.pl); self-hosted/Docker
  deployments get NO tracking — no ID or variable mention in the repo,
  compose, .env.example or README. Panel env is PROVEN broken on the prod
  host — do not retry it; CI secret → `/backend/.env.ga4` AND static
  `/public_html/ga4.json` (frontend fetches the static file independently of
  /config, so analytics survives backend throttling) is the mechanism (#102).
- Do NOT design the post-completion mission flow until the user brings
  their thinking (#53).

## Open items (indexed by issue)

- [x] #102 — GA4 never reports data: gtag Array queue bug + analytics dependent on throttled /config boot (Done 2026-12-30 — merged `8271d58` + review fixes `ca89cbc`; `analytics.ts` queues `arguments` (16 tests), static `/ga4.json` first + `/config` fallback, boot-config timeout/bounded retry (10 tests), LoginModal owns GoogleOAuthProvider (no remount); FE 131 passed, tsc/build clean; shipped in v1.19.2; board Done)
- [x] #45 FE — AI analyze/Explain UI (Done — merged cbea7fe, 2026-12-17; AIAnalysisPanel + panelShared extraction + four triggers + EN/PL)
- [x] #49 FE — Host classification '?' tooltips (Done — merged 6b2b88c, 2026-12-17; hover overlay + NodeDetails evidence section + host-evidence lib + EN/PL)
- [x] #52 — Manifest-approval UI affordance (Done — merged 5a04318, 2026-12-16)
- [x] #53 — Post-completion mission flow (Done 2026-12-21 — merged `8be3cab` after gate PASS: terminal MissionDetail shows capture summary (session, hosts, duration, packets, bytes, dropped) + Show captured traffic / Export (session export anchor) / Start new capture (resets composer); EN/PL copy + 5 tests; post-v1.18.0, unreleased; board Done)
- [ ] #54 — Manual QA pass: enterprise / personal AI key modes (🔮 2027 — Ask Again Next Year milestone — moved)
- [x] #55 — Manual QA: upload flows + legacy checklist remainder (cookie header, logged-in upload, invalid file, anonymous cleanup) (Done 2026-12-22 — all four checklist items executed and evidenced on the issue; anonymous cookie HttpOnly + DB match, logged-in upload `QA Logged-in Upload`, invalid-file HTTP, startup anonymous cleanup; finding fixed as #101; closed Done)
- [x] #40 — Agent status UX: show idle / last-seen hint instead of flat offline badge (Done 2026-12-21 — merged `1dceb3a` after gate PASS: FE-only; `relativeTimeParts` buckets + EN/PL i18n templates incl. singular day, localized datetime tooltip, AgentCard + format vitest; post-v1.18.0, unreleased; board Done)
- [x] #56 — FE UX polish cluster: readability pass, packet-info formatting, sidebar/packet-detail appearance, drill-down UX, graph resize, tshark dump sections (Done 2026-12-21 — split into #93 #94 #95 #96 (merged `948b240`) + #97 visual pass; user accepted the visual pass, closed Done; shipped in v1.19.0)
- [x] #93 — Graph resize: ResizeObserver-driven cy.resize on container changes (Done 2026-12-21 — merged `948b240`: rAF-debounced hook + window fallback + guards, 4 tests; post-v1.18.0, unreleased; board Done)
- [x] #94 — Packet/detail formatting fixes (Done 2026-12-21 — merged `948b240`: raw frame bytes in Len, PacketList timestamp width, port-less endpoints, compact-count carry, hex offset width; tests; post-v1.18.0, unreleased; board Done)
- [x] #95 — Packet drill-down UX (Done 2026-12-21 — merged `948b240`: PacketTable Load more + stale-response guards + localized states; PacketList/PacketDetails localized + Retry; 17 EN/PL keys; tests; post-v1.18.0, unreleased; board Done)
- [x] #96 — Packet detail field cap (Done 2026-12-21 — merged `948b240`: LayerSection caps 16 fields with EN/PL Show all / Show fewer; PacketDetails tests; post-v1.18.0, unreleased; board Done)
- [x] #97 — Visual polish / readability pass — user visual triage (Done 2026-12-21 — closed per user after local dev-stack visual pass; shipped in v1.19.0)
- [x] #100 — AI highlights: truncated/unfenced insights JSON leaks into the answer, highlight not applied (Done 2026-12-21 — merged `9387376` after gate PASS/PASS-WITH-NOTES: FE `DroppedIntent.intent` typed unknown + `droppedIntentLabel` JSON.stringify rendering + InsightsCard tests; FE 105 tests at gate; shipped in v1.19.0; board Done)
- [x] #98 — AI analyze/explain triggers: Sparkles icon + disabled until AI key configured (Done 2026-12-21 — merged `da023cc` after re-review PASS: selectAiReady gate + aiActionNeedsKey hint EN/PL + eager config load/identity-change reload/logout reset + store guards; tests 88 passed; post-v1.18.0, unreleased; board Done)
- [x] #99 — AI analyze actions append into the current chat (Done 2026-12-21 — merged `90d8f4b` after gate PASS: analyze node/capture/stream route into chat (optional chat_id body, backend lazy chat + persisted messages/usage + chat_id response), runAnalysisTurn bubbles/loading/error continuation; AIAnalysisPanel retired; explain packet stays inline; FE 100 tests; post-v1.18.0, unreleased; board Done)
- [x] #92 — Large capture: node click shows "N of 1300 visible" but only ~5 packets render, no show-more works (Done 2026-12-21 — merged `7d674ea` after re-review PASS: NodeDetails ip + ip_direction=any; PacketList owns flex scroll container + localized Load more button/counts + explicit page state/guards; EdgeDetails wrapper fix; contract ip_direction documented; locale-safe vitest assertions; post-v1.18.0, unreleased; board Done)
- [x] #57 — Graph export to PNG / SVG (Closed as NOT PLANNED 2026-12-17 — dropped from The Attic by user)
- [ ] #58 — Packet decryption: TLS keylog file only (RSA/WPA/IPsec/SNMP methods dropped per user 2026-12-22) (🔮 2027 — Ask Again Next Year milestone — parked to the 2027 topic)
- [ ] #103 — Enterprise LDAP / Active Directory authentication integration (🔮 2027 — Ask Again Next Year milestone, enhancement P3 — filed 2026-12-30 per user request; login UI calls directory credentials via backend)
- [x] #59 — FE test framework: vitest + testing-library (+ decide optional eslint) (Done 2026-12-17 — merged `770142f` after gate: vitest 4.0.18 jsdom + RTL + jest-dom, 17 starter tests in 5 files, Gates job now runs `npx vitest run`; ESLint skipped — optional; post-v1.17.1, unreleased)
- [x] #90 — Time filter: `resolveAnchorEpoch` adds seconds-of-day to Date.UTC() ms (Done 2026-12-17 — merged `80a0cb8` after gate: returns midnight/1000 + clockSec epoch seconds; tests updated incl. 12:00 + fractional; post-v1.17.1, unreleased)
- [x] #60 — Cleanup: stray gitignored `docs/viz/diagrams.html` + stale bb worktrees `thr_ajmmnr2qb9-1` / `thr_dp3hwb58ua-1` (Done — cleaned & closed 2026-12-15)
- [x] #61 — FE deferred: responsive layout + routing (Closed as NOT PLANNED 2026-12-17 — desktop/enterprise tool, no mobile needed)
- [ ] #63 — `ux/capture-host-selection` implemented but unmerged — review gate + squash-merge + cluster image state (needs-triage)
- [x] #64 — Cytoscape bundle size warning (772 KB) — code splitting (Done 2026-12-17 — merged `d490d77` after gate: React.lazy + Suspense around NetworkGraph in both importers + EN/PL loadingGraph fallback; Vite 8/rolldown codeSplitting groups vendor-react + cytoscape-core; initial JS 1.26 MB → ~645 kB; lazy 617 kB; warning gone; post-v1.17.1, unreleased)
- [ ] #62 — User actions pending on prod/demo (umbrella; refreshed 2026-12-22 with the demo triage comment — GA4/config 200/adblock/Realtime verification, prod checks) (needs-triage)

Cross-references tracked in the backend index:
#41 (formatBytes consolidation + CapturePage split), #45 (analyze/explain-packet
endpoints + FE counterparts). #43 (retransmissions) and #91 (New hosts quick
filter, merged 3152a12) are done.

## Done (shipped — full stories in session logs + CHANGELOG)

- [x] v1.19.1 SHIPPED 2026-12-22 (`2cc908a`, tag `v1.19.1`) — backend-only bugfix release for #101 (orphaned upload blobs); frontend rebuilt/redeployed with no FE code change; no migrations; demo serves 1.19.1 after manual panel restart. Run 51153164814: Gates/Build/Release/FTP/Docker ✓, Smoke still running at session close.
- [x] #5 FE counterpart — sessions-API calls send credentials (d3f1502, 2026-12-14); style unification deferred until packet endpoints get authz
- [x] Live Capture UI (capture page, missions list, stop controls, live SSE graph, i18n EN/PL) — v1.14.1 (46de066) + dropdown rework 102b873; Wave-2 UI (#28/#29) shipped with 6fc19fb (v1.16.0 content, push pending user OK)
- [x] GA4 analytics — v1.13.0 implementation + v1.13.1 CI-secret delivery; only the Realtime verification remains (→ #62)
- [x] Packet search v1.5.0 · TCP flag chips v1.7.0 · stream focus v1.6.0 · constant edge width v1.6.0 · AI insights v1.2.6 (#1) · timeline filtering v1.2.7 · starfield + filename header v1.3.0 · ARP-phantom icon v1.4.0 · multi-PCAP upload v1.8.0 · upload-limit badge + deploy-incident prevention v1.0.1/v1.1.x
- [x] GitHub-native diagram docs — merged cc189f7 (only the stray-artifact cleanup remains → #60)
- [x] Left panel overhaul + first-user-feedback filter/UX rework — merged 2026-10-19..2026-11-23
- [x] Smart Hybrid FE layer, light mode, animations/icons, loopback self-edge, zoom UX, node collisions — early releases
