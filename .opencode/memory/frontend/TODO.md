# TODO

Prioritized task list for NetVisor Frontend. Work on `fix/`, `ux/`, `feat/` or
`refactor/` branches — one logical change per branch.

> Priorities use a 1–3 scale: **1 = now**, **2 = next**, **3 = later/deferred**.
> Items in the unmerged stack are marked "implemented — pending verification".
>
> **Current work order (RESHUFFLED 2026-11-11 — AI promoted to #1 by user;
> UPDATED 2026-11-17 — AI insights contract approved + implemented on
> feat/ai-insights; UPDATED 2026-11-18 (git-reconstructed close) —
> insights MERGED (0ad26db) + RELEASED v1.2.6; timeline filtering
> shipped v1.2.7; starfield + filename header shipped v1.3.0;
> ARP-phantom icon shipped v1.4.0; UPDATED 2026-11-23 — packet search
> shipped v1.5.0, TCP flag filters v1.7.0; UPDATED 2026-11-27 —
> multi-PCAP upload merged v1.8.0; GA4 PROMOTED TO TOP PRIORITY by user):**
> 1. **P1 — GA4 visitor analytics** — ⚠️ **DELIVERY MECHANISM CHANGED
>    2026-11-29: CI secret, NOT the panel env** (v1.13.1 released pending
>    re-run confirmation). Prod debug: /api/config served 1.13.0 + empty
>    ga4MeasurementId even after the user set
>    `NETVISOR_GA4_MEASUREMENT_ID` in the DirectAdmin panel env + restarted
>    TWICE → **panel env vars do NOT reach the Passenger process on this
>    host**. Fix: repo secret `GA4_MEASUREMENT_ID` → release.yml uploads a
>    one-line `/backend/.env.ga4` fragment → backend env_file layering
>    (".env", ".env.ga4") → /api/config serves the ID as before. FE
>    contract UNCHANGED: `src/lib/analytics.ts` loads gtag.js only on a
>    valid `G-[A-Z0-9]+` value, four defensive layers, no consent banner.
>    Remaining user steps: check the v1.13.1 re-run (gh run list) → Deploy
>    green → panel Restart → verify (DevTools Network: gtag/js request with
>    the ID; GA4 Reports → Realtime shows the visit; version field 1.13.1).
>    ⚠️ **DEMO-ONLY: tracking runs ONLY on the user's public demo
>    (netvisor.tomaszbyczek.pl). Self-hosted/Docker deployments get NO
>    tracking** — the ID exists only in the GitHub secret + the server-side
>    .env.ga4 fragment; the repo, compose, .env.example and README contain
>    no ID and no mention of the variable. Implemented (all steps 3–5
>    done): backend serves `ga4MeasurementId` via /api/config ("" when
>    unset). Verification checklist:
>    1. ~~User creates a GA4 property → Measurement ID~~ ✅ (value redacted from repo)
>    2. ~~Set the ID on prod~~ ✅ 2026-11-29 via CI (secret
>       GA4_MEASUREMENT_ID → /backend/.env.ga4; the panel-env approach is
>       PROVEN broken on this host — do not retry it)
>    3. ~~Backend: /api/config surfaces ga4MeasurementId~~ ✅ (live smoke:
>       with env → ID served; without → "")
>    4. ~~FE: gtag.js loads only when non-empty~~ ✅ (tsc + vite build green)
>    5. ~~No consent banner~~ ✅
>    6. ⏳ Verify: demo sends page_view hits (GA4 Realtime); local dev +
>       fresh docker deploy send none — after the v1.13.1 deploy + panel
>       restart
> 2. ~~P1 — AI insights~~ — ✅ DONE 2026-11-17/18: MERGED to main
>    (0ad26db) + RELEASED v1.2.6; issue #1 closed
> 3. **P1 — Packet search** — ✅ DONE 2026-11-23: shipped v1.5.0 (hex +
>    payload search, live-apply, searched-fields hint); placeholder fixed
> 3b. ~~**P1 — AI apply leaves stale search text**~~ — ✅ FIXED
>    2026-11-23 (36f66c1) — shipped v1.7.0: AI apply now REPLACES the
>    search — an intent set without a search term clears the old one
> 3c. ~~**P1 — TCP flag filters**~~ — ✅ DONE 2026-11-23: merged
>    (39c7265 squash) + shipped v1.7.0 — ACK/PSH/RST/FIN/SYN chip
>    toggles in the left filter panel, immediate apply, quick-filter
>    presets migrated onto the chips, click-to-filter flag tokens,
>    both engines + endpoints pruning (see "TCP flag filters" below)
> 3d. **P1 — Multi-PCAP upload** — ✅ DONE 2026-11-27: merged v1.8.0
>    (`feat/multi-pcap-upload` + feedback fixes + shared pcap store +
>    session rename — see the design plan
>    `.opencode/memory/backend/plans/2026-11-27-multi-pcap-upload-design.md`)
> 4. **P2 — UX polish**: design pass
>    (starfield part DONE v1.3.0), stream focus DONE v1.6.0
>    (ex-"Show on Graph"), readability pass, packet-info formatting,
>    sidebar/packet-detail appearance, drill-down states
> 5. **P3 — Bigger/deferred**: packet decryption, graph export, responsive, vitest
> 6b. **NEW 2026-12-13 — Wave-2 UI work from the multi-host campaign
>    (GitHub parent #8) — ✅ DONE 2026-12-13 (LOCAL ONLY, NOT pushed):**
>    #28 per-host armed/ready state + pre-flight readiness surfacing
>    in the mission composer + #29 N-host backpressure create-time
>    surfacing shipped WITH the two-phase synchronized start backend
>    (merge `6fc19fb`: pre-flight panel with per-host reasons,
>    Armed/awaiting-start labeling, caps consumption from
>    `/api/config`). The Wave-1 backend fixes are merged AND RELEASED
>    (v1.15.0). **main @ `6fc19fb` is 3 commits ahead of origin —
>    push + the v1.16.0 release are pending user OK** (the release
>    also carries a rebuilt agent binary). NEW OPEN ITEM from the
>    same campaign: **manifest-approval UI affordance** — the API
>    shipped (#14, `cfcd8c9`, `PUT /api/capture/agents/{cn}/manifest`)
>    but the FE has no surface for viewing/approving an agent's
>    manifest yet.
> 6. ~~NEXT SESSION — MAJOR new feature announced by the user~~ —
>    RESOLVED 2026-12-02: **LIVE CAPTURE AGENTS** (design grilled +
>    specced, APPROVED AND FROZEN — user confirmed "perfect"; canonical
>    spec `.opencode/memory/backend/plans/2026-12-02-live-capture-design.md`,
>    main @ 26ae594). **FE branch planned: `feat/capture-live-ui`
>    (P3)** — Capture page (hosts → interfaces/ports click-path,
>    optional src/dst IP, capture-everything toggle, mandatory reason
>    field with the user auto-filled from JWT, duration dropdown),
>    missions list (own missions only), big STOP ALL + per-host stop,
>    live merged growing graph over SSE, orphaned/failed states.
>    **NOTHING to do until the backend contract lands** — order:
>    P1 `feat/capture-agent` (Go agent; the wire-protocol contract doc
>    lives there) → P2 `feat/capture-mission-service` (mission API +
>    SSE) → then P3 FE. Full checklist in the "Live Capture UI"
>    section below. (2026-12-02 ALSO had the INFRA session, no FE
>    code: NetVisor UI now LIVE on the home k3s cluster at
>    http://192.168.1.125:30081 — BE log has the full story.)

---

## Post-completion mission flow — NEEDS USER THINKING (NEW 2026-12-08)

> User: "once I click on the finished live tracking we have to work on
> what happens next. I have to think what needs to happen." Placeholder
> for the next UX round on the mission detail view AFTER a mission
> completes: today the finished mission just shows the status card + one
> browse CTA + the composer below — what SHOULD happen next (open the
> session inline? show capture summary/stats? suggest next actions?)
> is an open product question. DO NOT design until the user brings
> their thinking.

- [ ] Collect the user's ideas for the post-completion flow, then scope

---

## Docs / tooling — GitHub-native diagram docs — MERGED to main cc189f7, 2026-12-04

> DONE. Squash-merged as `cc189f7` ("docs(viz): GitHub-rendered diagram
> docs - DIAGRAMS.md + themed SVGs (skill v4 format)"); local branch
> renamed to `archive/docs/viz-github-svg-pages` (remote untouched, per
> convention). The project-viz skill (user-level) is v4 STYLE_VERSION
> (GitHub-native SVG + DIAGRAMS.md, no HTML layer). Owner decisions:
> ONLY the GitHub-rendered version is kept; GitHub Pages not used.

- [x] Owner review + squash-merge to main (docs-only — code-review gate exempt)
- [x] Post-merge: local branch renamed to `archive/docs/viz-github-svg-pages`
- [ ] Optional cleanup: a stray gitignored `diagrams.html` (old build
  artifact) may still exist on disk in `docs/viz/` — delete if seen;
  it is NOT tracked

---

## Priority 3 — Live Capture UI (`feat/capture-live-ui`) — ✅ DONE 2026-12-05 (merged 46de066 + release v1.14.1; dropdown selection rework merged 102b873 — na klastrze od najbliższego obrazu v1.14.2)

> The FE slice of LIVE CAPTURE AGENTS (the 2026-12-02 specced "MAJOR
> feature" — design APPROVED AND FROZEN; canonical spec, single source
> of truth: `.opencode/memory/backend/plans/2026-12-02-live-capture-design.md`,
> main @ 26ae594; the full 22-decision story in the BE session log,
> same date). Branch order: P1 `feat/capture-agent` (Go agent; the
> wire-protocol contract doc lives THERE) → P2
> `feat/capture-mission-service` (mission API + SSE live stream +
> api-contract update) → P3 this branch. **Start here ONLY after the
> P2 API contract lands.** User story (from the spec): everything
> click-driven, nothing typed except the mandatory reason.

- [x] **Capture page** — ✅ IMPLEMENTED-ON-BRANCH 2026-12-09:
  per-host include selection + slim agent rows shipped on
  `ux/capture-host-selection` (82f30ed + dd76d90), live-verified on
  the cluster (user approved); review gate + squash-merge PENDING.
  Original scope: every host with a connected capture agent →
  per host, agent-reported interfaces + listening ports as click
  targets; optional src/dst IP constraints; "capture everything"
  toggle (= empty BPF); MANDATORY reason field (typed by the user;
  username auto-filled from JWT, never typed); duration dropdown
  (capped by per-deployment limits — spec default 15 min)
- [ ] **Missions list** — the user's OWN missions only (strict
  per-user ownership, NO admin role); states incl. running / completed
  / stopped / orphaned / failed surfaced explicitly
- [ ] **Stop controls** — big STOP ALL (= own missions) + per-host
  stop
- [ ] **Live mission view** — ONE merged, growing topology graph
  across all selected hosts, fed by chunk-delta topology updates over
  SSE; at completion the mission becomes a standard NetVisor session
  (open it with the normal session UI)
- [ ] i18n EN/PL throughout (project convention)

**UPDATE 2026-12-08 (backend-side, no FE action):** the backend now
runs a 30 s agent liveness probe (main @ 67192f6, image v1.14.7 live
on the k3s cluster) — the agents list status in the UI is refreshed by
the backend probe even when no mission is running, so idle agents show
truthful online/offline. FE consumes it unchanged via the existing
agents endpoint. Optional future UX enhancement (NOT agreed, do not
start): show "idle / last seen Xm ago" instead of a flat "offline"
badge for probe-reachable agents.

**⚠️ UPDATE 2026-12-09:** the k3s cluster currently runs the UNMERGED
`ux/capture-host-selection` branch image (v1.14.7-content, served
asset `index-DDNmwgh6.js`) — after the review gate + squash-merge of
that branch, REDEPLOY the main image to the cluster. Full per-host
include-selection story: FE session log 2026-12-09.

---

## Priority 1 — Packet search (NEW 2026-11-21, user-promoted)

> **STATUS 2026-11-21: IMPLEMENTED on `feat/packet-search` (FE commits
> 2be7e1c + 121c599, backend 1ccdfcb/9632ebd/498b8d3) — pending merge +
> release. UX option (b) chosen: search live-applies with a 400ms
> debounce; other filters keep draft/Apply. Search covers info, IPs,
> ports, protocol, payload text, hex bytes. Gates: tsc ✅, vite build ✅.**
> SESSION CLOSE 2026-11-21 (git-reconstructed): work items below marked
> done where commit evidence exists. Remaining: stale placeholder text,
> merge → release → user verification on prod.
> **UPDATE 2026-11-23: MERGED (0db3c11 squash incl. the placeholder
> fix 6b3cf80) + RELEASED v1.5.0.** Remaining: user verification on
> prod (after panel restart).

> User report: "the normal packet search is not working — you can put any
> string in the searchbar and it doesn't find it in the packets info."
> Also required: a SHORT DESCRIPTION of which fields are actually searched.

### Diagnosis (explorer research 2026-11-21, file:line evidence)

- The searchbar IS wired end-to-end (server-side): input in
  `TopologyFilters.tsx:575-599` → `filters.search` (ui.store:62) →
  `sessions.api.ts` `search` param → backend. Both engines currently
  match ONLY the `info` column text — and on prod (scapy) the info
  strings are impoverished (ports/flags/protocol names only, no
  domains/hostnames/payload), so realistic searches never match.
  Full backend-side brief: BE TODO "Priority 1 — Packet search".
- **UX trap**: apply-mode — typing does nothing until Enter or Apply
  (`TopologyFilters.tsx:163,229,248-250`). Users type, see zero
  reaction, conclude "not working".

### Work items (frontend side)

- [x] **Search UX**: make the search field feel live and honest — e.g.
  show a subtle "pending — press Enter / Apply" hint while dirty (or
  decide debounced live-apply for search specifically, unlike the other
  apply-mode filters — decide during implementation with the user's
  flow in mind; search is a lookup, not a graph-reshaping filter).
  ✅ DONE (2be7e1c) — debounced live-apply (~400ms after typing stops);
  X clear button clears the APPLIED value immediately; all other
  filters keep draft/Apply unchanged.
- [x] **Short "what is searched" description** under/near the input —
  backend serves the effective field list (see BE contract below);
  frontend renders it as a short line, e.g. "Searches: packet info,
  IPs, ports, protocol" (i18n EN/PL; per-engine wording if the two
  engines differ). ✅ DONE (2be7e1c + 121c599) — hint derived from
  `GET /api/config` `searchFields` via config.store (no second fetch,
  no hardcoded list; renders nothing when the field is missing →
  older-backend safe); labels include payload text + hex bytes.
- [x] Placeholder text stays accurate ("In packet info…" may need
  updating once the field list widens). — ✅ DONE 2026-11-23 (6b3cf80,
  pre-merge): "Search packets..." EN/PL — search now covers IPs,
  ports, protocol, payload text and hex bytes, so the old info-only
  wording was stale.
- [x] Empty-result state: when search matches 0 packets, the packet
  table should say so explicitly (no silent blank). ✅ DONE (2be7e1c) —
  localized "No packets match the current filters" when any packet
  filter is active, plain "No packets" otherwise (was hardcoded EN).
- [x] Do NOT reshape the graph from search alone (search lives in the
  packet layer; graph pruning via /packets/endpoints already honors
  search — verify that behavior stays sane with the widened backend
  fields). ✅ DONE — wiring unchanged (only applied values drive the
  packet table + graph pruning); /packets/endpoints parity verified
  with the widened fields in the 498b8d3 tests.

### Contract with the backend side

- Backend is the single source of truth for the searched-field list
  (served via `/api/config` or engine status); FE renders, never
  hardcodes the list.
- Keep `search` as one substring term (no multi-term DSL).


## TCP flag filters — ✅ DONE + SHIPPED v1.7.0 (2026-11-23, merged 39c7265)

> Filter packets by TCP flags — chips in the left filter panel. Design
> decided with the user 2026-11-23. **STATUS 2026-11-23: SHIPPED**
> (39c7265 squash of `feat/tcp-flag-filters`; branch tip af58af7 incl.
> the api-contract.md line; all 6 pipeline jobs green, first try).
> Live gotcha: tshark has NO `tcp.flags.rst` — the field is
> `tcp.flags.reset`. Backend: +327 lines test_tcp_flag_filters.py →
> 258 collected; shared `parse_flag_filter()` helper; /packets AND
> /packets/endpoints honor `flags`. Design record:

- **Flags**: ACK, PSH, RST, FIN, SYN (URG/ECE/CWR omitted — rare; add only
  on request). Plain on/off toggles (include-only, NOT tri-state like
  protocols).
- **Semantics**: AND — selecting ACK + PSH shows packets with BOTH flags
  (`tcp.flags.ack==1 && tcp.flags.push==1` in tshark terms).
- **Quick-filter migration**: "Port scans (SYN)" preset activates the SYN
  chip, "Rejected (RST)" the RST chip — one mechanism; presets stay as
  one-click shortcuts. `synOnly`/`rstOnly` remain in the API for backward
  compat but nothing new uses them.
- **Click-to-filter bonus**: clicking a flag name in the dissection "Flags"
  line applies it to the panel (same pattern as IPs/protocol chips).
- Backend contract: new `flags` filter param (comma-separated
  ack/psh/rst/fin/syn, case-insensitive, 400 on unknown) on the packets +
  endpoints endpoints; tshark `tcp.flags.X == 1` clauses (3.x-safe, no
  WSRE needed), scapy flag-bit checks; `/packets/endpoints` honors it
  (graph pruning consistent with all other filters).
- FE: "TCP flags" chip row in the left filter panel, chips apply
  immediately on click (same as protocol chips — no draft state),
  EN/PL i18n, packetFiltersActive must count flag filters.
- pytest: scapy flag filtering (hit/miss/AND/non-TCP exclusion) + tshark
  filter-build units; fixture-dependent tests MUST use the conftest
  `require_fixture_pcap()` helper from the first commit.


## Shipped 2026-11-23 — v1.5.0–v1.7.0 ✅ (record added at close)

- [x] **Packet search** (placeholder "Search packets...", live-apply, searched-fields hint, explicit empty state) — v1.5.0 (0db3c11, `archive/feat/packet-search`)
- [x] **Stream focus — ex-"Show on Graph"** — v1.6.0 (ad2a56d, `archive/ux/stream-focus-marker`): follow-stream yellow marker (node amber border + edge/arrow color — pulse REJECTED by user) + camera glide; packet panel auto-returns to the stream-filtered list; graph no longer prunes to stream endpoints; ONE cancel path (Filters tab's amber "Stream focus" row); "Show on Graph" button deleted
- [x] **Constant edge width (uniform arrows)** — v1.6.0 (a1e792f, `archive/ux/edge-arrow-size`): edge width constant 4 (selected 5, ai-highlight 5); weights read via heat colors + packet-count labels
- [x] **AI apply clears stale search** — v1.7.0 (36f66c1, `archive/fix/ai-apply-clears-search`)
- [x] **TCP flag chips** — v1.7.0 (39c7265, `archive/feat/tcp-flag-filters`) — see section above


## Shipped 2026-11-17/18 — v1.2.6–v1.4.0 ✅ (record added at close)

- [x] **AI insights** (highlight layer + InsightsCard) — v1.2.6 (0ad26db, `archive/feat/ai-insights`; issue #1 closed)
- [x] **Timeline filtering** — Time section (From/To/Around), timestamp click-to-filter, AI time intent, `lib/time-filter.ts` — v1.2.7 (6be5ac4, `archive/feat/time-filtering`)
- [x] **tshark-status path fix** — FE called `/sessions/status/tshark` (404) → `/sessions/{id}/tshark-status`; Scapy badge works again (7a37255, `archive/fix/tshark-status-path`)
- [x] **AI panel hide chevron** — right-pointing chevron instead of X (3881326, `archive/ux/ai-panel-hide-arrow`)
- [x] **Starfield atmosphere + session filename in header** — v1.3.0 (c024ca8, `archive/ux/visual-atmosphere`)
- [x] **ARP-phantom node type + pink icon** (host-classification FE 5-spot sync) — v1.4.0 (87135a4, `archive/feat/host-classification`)


## Left Panel Overhaul (feature/left-panel-filters) — DONE ✅ 2026-10-19

Merged to main. See session log for the full story.

- [x] Wireshark-grade filter concept: Search → Scope (All/Local/External) → IP/Device → Port → Protocols → Quick Filters → Isolate
- [x] Any/Specify modes: "Any IP" = single either-side field (octet prefix match — `192.` = all 192.x); "Specify" = Src/Dst pair (either can stay empty); same for ports (strict equality — `443` never matches `8443`)
- [x] Protocol chips tri-state: off → include → exclude → off (exclude = struck-through rose chip; graph rule: node hidden only when ALL its protocols are excluded)
- [x] Quick Filters (only non-redundant presets): Plaintext passwords, Hide noise (excl. ARP/DHCP/mDNS/SSDP), Port scans (SYN), Rejected (RST) — each with a purpose description shown on click
- [x] Node isolation = traffic TO/FROM the node (either-side `ip=`), wins over manual IP filters — ghost ARP-only nodes stay visible
- [x] Resizable left panel (drag handle, 220–460px, persisted, double-click reset)
- [x] Removed Session Statistics panel (dead weight)
- [x] IP filters match ARP protocol addresses; tshark packet rows show ARP src/dst (fallback to arp.*.proto_ipv4)


## First User Feedback (2026-10-22) — translated from Polish, prioritized

> Verbatim feedback received after the left-panel overhaul went live. Ordered by
> (impact × effort): quick visual wins first, filter-UX rework middle, bigger features last.

### P1 — AI Traffic Assistant — THE flagship (promoted to #1 2026-11-11) — 🧠 BRAINSTORM FIRST, DO NOT CODE

> **STATUS 2026-11-13:** slice 1 MERGED to main (f552bd6) + **v1.2.0
> RELEASED** (CHANGELOG a7c4a00 approved draft; tag v1.2.0). Branch
> archived as `archive/feat/ai-chat`. Next: `feat/ai-insights` (prepared,
> empty — cut from the slice-1 code).

**Slice 1 — chat with your own API / token — DONE ✅ (merged 2026-11-13):**
- [x] **AI chat panel (BYO provider)** — chat UI in the app where the user connects
  their OWN provider: API base URL, API key/token, model (OpenAI-compatible,
  Anthropic, local Ollama). The user pays with their own key — no backend LLM
  billing, no provider lock-in on the critical path
- [x] Natural-language questions about the loaded capture — context = topology
  summary, stats, protocol breakdown, stream list (token-conscious; NEVER raw
  packet dumps)
- [x] Open questions for the brainstorm — RESOLVED (design approved,
  `plans/2026-11-12-ai-chat-slice1-design.md`, a9c696e): backend proxy,
  backend-encrypted per-user keys, summary + question-aware context builder,
  slide-in panel, non-streaming
- [x] ⚠️ **Process gate: run the brainstorming skill first** — DONE (design
  approved + committed a9c696e before any code)

**Later slices (after slice 1 works):**
- [x] **AI graph visibility + auto filter actions** — ✅ MERGED (0ad26db,
  2026-11-17) + RELEASED in **v1.2.6** (run green; issue #1 closed;
  `feat/ai-insights` → `archive/feat/ai-insights`): contract approved
  via grill-with-docs (12 user decisions; canonical spec
  `.opencode/memory/backend/plans/2026-11-17-ai-insights-contract-design.md`,
  GitHub issue #1 [ready-for-agent], ADR-0001, GLOSSARY.md). Graph
  Highlight = auto-applied styling layer (class-based `ai-highlight`
  selectors in NetworkGraph, theme-aware, never prunes, × clear,
  re-applied after the debounced element swap); Filter Intents =
  propose + one-click APPLY with PATCH semantics (InsightsCard → a
  single setFilters patch + setProtoMode, "N of M applied"
  partial-failure line, Applied ✓ state); 20 new EN/PL i18n keys;
  tsc --noEmit + vite build verified orchestrator-side. Remaining:
  user verification on prod after the panel restart.
- [ ] **Manual verification of key modes (added 2026-11-12, user-requested tests):**
  - [ ] **Enterprise key path** — set `NETVISOR_LLM_API_KEY` + `NETVISOR_LLM_PROVIDER=anthropic` + model in `.env`/panel env, restart → panel shows "Enterprise AI" badge, chat works on the company Anthropic key, rate-limit counter counts down (default 20/15min), limit hit → 429 message with reset
  - [ ] **Personal key path (local/self-host)** — OpenRouter key via profile dropdown → AI Settings → URL+key → Connect → model dropdown from provider → Save → key survives logout/login (encrypted DB storage), chat works, NO rate-limit counter (personal = unlimited)
    - ✅ PARTIALLY VERIFIED ON PROD (2026-11-13 evening): OpenRouter URL+key →
      Connect → model dropdown populated → chat answers. NOTE: first attempts
      hit a provider 429 (free-model cap — fixed by picking a paid model; see
      the BE/FE "surface provider 429 reason" items). Still to verify: save +
      key survives logout/login, no rate-limit counter shown.
  - [ ] `NETVISOR_LLM_ALLOW_PERSONAL_KEYS=false` → personal setup refused with admin message
  - [ ] `NETVISOR_LLM_RATE_LIMIT_15MIN=0` → unlimited, counter hidden
- [ ] **AI insights on demand** — anomaly flagging (odd ports, beaconing, plaintext
  credentials, unusual device behavior), one-click "Analyze this session/stream/node"
- [ ] **Explain-this-packet button** — in PacketDetails: send dissection to AI →
  plain-English explanation of what the packet does
- [ ] **Follow-up actions** — AI answers can offer to filter (e.g. "show me all
  DNS from that host" → applies filters)
- [x] **429 banner shows the provider's reason** — ✅ DONE 2026-11-14,
  resolved backend-side (merged 6e70851, shipped in v1.2.3): the
  provider's message is threaded into the API detail, and the existing
  banner already renders the raw `detail` string when no Retry-After
  (AIAssistantPanel.tsx:315-325) — zero FE changes needed.
- [x] Conversation history per session; token/cost guardrails surfaced in UI — ✅
  2026-11-13 (merged, v1.2.0): multi-chat ("New chat" / archived server-side),
  chat history card on AI Settings (export .md, delete, per-chat stats),
  usage card with export download + per-user delete — tabbed Usage/Chat
  history, 20-per-page pagination

### P1 — DEPLOY INCIDENT (2026-10-28) — RESOLVED, prevention pending

- [x] **Prod 404 on every API call** (`/api/config`, `/api/sessions`, ...) — the deployed
  dist was built WITHOUT `VITE_API_URL=/backend/api` → fell back to `/api`, which only
  exists under the Vite dev proxy. Backend itself was healthy. Fix: rebuilt dist with
  `MSYS_NO_PATHCONV=1 VITE_API_URL=/backend/api` (verified bundle contains the path) —
  user re-uploads dist to public_html
- [x] **Runtime deploy guard** (main.tsx): non-localhost bundle targeting `/api` throws
  a loud console error naming the exact rebuild command. UPDATE v1.2.4
  (2026-11-15, f17ba07): guard relaxed — an EXPLICIT `VITE_API_URL=/api`
  build is legitimate (the Docker image serves `/` and `/api` from one
  origin); only an UNSET value trips the guard now
- [x] **Prevention: add `build:prod` npm script** — DONE 2026-11-11 (`cross-env
  VITE_API_URL=/backend/api`, portable across cmd.exe/git-bash; commit 14d8bd7);
  now also baked into the release pipeline's build job

### P1 — Dynamic upload limit UI (fix/upload-limit-config) — merged ✅

- [x] Commit + squash-merge fix/upload-limit-config — DONE (`bd2e462` on main:
  App.tsx +26/-4, i18n.ts +2; branch → `archive/fix/upload-limit-config`)
- [x] Prod redeploy after merge — DONE 2026-11-11: deploy rides the release
  pipeline (first fully green run: v1.0.1, 43067027462 — all 5 jobs, smoke ✅);
  no manual build:prod rebuild + dist re-upload anymore.
  **User-confirmed live on prod: the dynamic badge shows the real 5 MB limit.**

### P1 — Quick visual wins (small, high visibility)

- [x] **Loopback self-edge** — DONE (self-traffic no longer drawn at all — backend skips
  src==dst edges + strips them from cached topologies at load)
  `archive/fix/loopback-self-edge`, merged to main
- [x] **Zoom UX** — DONE + MERGED to main (2026-10-23, cursor-anchored wheel zoom):
  custom wheel handler (120ms ease per tick, ticks chain fluidly), zoom anchored at
  viewport CENTER (wheel + buttons — buttons previously anchored at the corner),
  cytoscape built-in wheel zoom disabled, "wheel sensitivity" console warning gone
- [x] **Node collisions / overlap** — DONE 2026-10-23 (`archive/ux/node-collision-spacing`):
  fcose layout replaced weak cose (separation constraints, proof quality), drag
  collision resolution with animated escape, layout menu = Force | Dagre (cose/grid/
  circle removed)

### P2 — Filter UX rework (consistency + honesty)

- [x] **Quick filters → pre-defined filters that do what they say** — DONE 2026-11-11
  (`58525d2`, `archive/refactor/quick-filters-predefined`): presets show their
  CONCRETE filter expression when active ("Applied filter: tcp.flags.reset == 1"
  in mono); non-matchable presets greyed out with "Brak w tym nagraniu";
  NEW "Web browsing" preset (include DNS+HTTP+TLS/HTTPS, engine-aware label —
  scapy emits HTTPS, tshark TLS); QF section at panel bottom with its own
  trashcan clearing preset-applied filters; ALSO FIXED: QF were only rendering
  in the pre-PCAP empty state (invisible with a capture loaded — the reason
  the user "didn't see them") and Clear All was missing rstOnly. All strings EN/PL.
- [x] **Empty result feedback** — DONE 2026-11-11, covered by the quick-filters
  rework (`58525d2`): presets that can't match the loaded capture are greyed
  out with an explicit reason instead of blanking the graph. The
  `ux/quick-filter-empty-state` branch is superseded → archived without work.
  (Remaining edge: presets that ARE matchable but return 0 packets still blank
  the graph — revisit only if the user hits it in practice.)
- [x] **Protocol chips consistency** — DONE + MERGED (confirmed via
  `git merge-base --is-ancestor` 2026-11-11; the "unmerged" TODO note was stale —
  the branch rode to main with the 2026-10-23 stack and is live on prod):
  segmented **All | Include | Exclude** mode, chips are plain on/off toggles;
  backend contract unchanged. Click-to-filter also covers chips now.
  Branch archived as `archive/ux/protocol-mode-ui`.
- [x] **Click-to-filter everywhere** (2026-10-23, `ux/protocol-mode-ui`): node IP and
  protocol chips in the details panel; dissection Source/Destination Address + Ports;
  ARP Sender/Target IPs — all clickable, applying to the matching filter field
  (Specify side for src/dst), with ~2s hover hints (EN/PL); clicking the active
  filter clears it
- [x] **Per-section clear (trashcan) + panel ergonomics** (2026-10-23): trashcan icon
  per section (Scope/IP/Port/Protocols), visible only when the section has an applied
  filter; Quick Filters moved to top; Apply button hidden when clean (no greyed state);
  protoMode lifted to ui.store (external applies stay in sync)
- [x] **"Isolate selected node" removed** (2026-10-22) — user decided outright removal;
  IP filtering covers it. The `ux/isolate-to-quick-fill` branch stays as a possible
  follow-up if a node→IP quick-fill is ever wanted
- [x] **Apply-mode filtering** (2026-10-22) — typed inputs are drafts; graph/packets
  update on "Apply Filters" (or Enter); button is dirty-aware (blue when pending). ✅
  User confirmed: "button is very good"
- [x] **Octet IP matching — VERIFIED LIVE on prod (2026-11-11, user-confirmed)**:
  typing `192` matches hosts ending in `.192` too (any-octet semantics;
  implemented 2026-10-22, verification had been pending the next deploy)
- [x] **External (out-of-scope) IPs dim** + **Protocol All/None** — DROPPED 2026-11-11
  (user decision): the empty placeholder branches `ux/external-nodes-dim` and
  `ux/protocol-select-all-none` were deleted. Rationale: the Scope filter
  (All/Local/External) already isolates externals on demand, the per-section
  trashcan covers protocol-chip clearing, and "exclude-all-keep-two" is a rare
  workflow. Revisit only if the visual-quiet gap resurfaces.

### P3 — Bigger features

- [x] **Traffic-weighted view** — DONE + MERGED to main (2026-10-23): "Weights" toggle — edge packet-count labels,
  gray->blue->amber heat colors vs busiest edge, node totals; context strip explains
  layout + weights legend
- [x] **Animations & icons polish** — DONE (in unmerged stack): panel entrance
  animations, button press feedback, redesigned node icons (clipped to node shape),
  infinite-scroll packet lists, debug toggle, i18n EN/PL with system default
- [ ] Retransmissions / errors quick filter (needs `tcp.analysis.flags` backend capability — see backend TODO P12)
- [ ] Right panel packet detail: consider collapsing long tshark -V dumps into sections

---


## Completed — P0–P1 ✅

All infrastructure, MCP fix, auth, Cytoscape, post-upload flow, detail panels, backend integration, and logging are done.
See session log for details: `docs/SESSION_LOG.md`

---


## Completed — Smart Hybrid architecture ✅

- [x] Updated `sessions.api.ts` for new backend schema (FilteredPacket, FilteredPacketsResponse)
- [x] Updated `NodeDetails.tsx` and `EdgeDetails.tsx` to use new types
- [x] Updated `stores/ui.store.ts` with `isolatedNodeId`, `maxPackets`, `toggleProtocol()`, `setIsolatedNode()`
- [x] Updated `hooks/use-graph-state.ts` with `availableProtocols`, `maxPacketCount`, `activeFilterCount`, enhanced filtering logic
- [x] Created `components/graph/TopologyFilters.tsx` — protocol toggles, min-packets slider, isolate node button
- [x] Created `components/details/PacketFilterBar.tsx` — Wireshark-style filter dropdowns, color-coded packet rows
- [x] Rewrote `NodeDetails.tsx` — uses PacketFilterBar + isolate button
- [x] Rewrote `EdgeDetails.tsx` — uses PacketFilterBar
- [x] Wired TopologyFilters into GraphView sidebar in `App.tsx`

---


## Completed — Left panel filters ✅ (was P1, merged 2026-10-07)

- [x] **FIX: Quick filter chips can't be unchecked** — "DNS" and "Plaintext auth" recipes now toggle (click active chip → clears) ✅
- [x] **FIX: Graph shows nodes with no packets when packet-level filters active** — new `GET /packets/endpoints` endpoint runs the filter through tshark and returns matching endpoint IPs; graph prunes to exactly those nodes (also intersects with Follow TCP Stream) ✅
- [x] **RESOLVED (2026-10-22): ghost nodes with no packets** — ARP probe targets ARE
  intentional nodes (created from ARP protocol addresses). They stay: IP filters match
  ARP addresses (arp.src/dst.proto_ipv4), the packet table shows them, and self-traffic
  (src==dst) is no longer drawn. Verified end-to-end with test_self_traffic.pcapng

---


## Priority 2 — Manual testing checklists (legacy)

> **Partially tested — see test results below. Remaining items need verification.**

### 2.1 — Upload Flow (Frontend → Backend)
- [x] **Upload PCAP via UI (anonymous user)**
  - [x] Graph renders with nodes and edges
  - [x] StatsPanel shows correct totals
  - [ ] Verify: `netvisor_session` cookie is set in browser
- [ ] **Upload PCAP via UI (logged-in user)** — not tested

### 2.2 — Graph Visualization
- [x] **Layout switching**
  - [x] COSE, Circle, Grid layouts work
  - [x] Dagre layout works (cytoscape-dagre installed + registered)

- [x] **Node selection**
  - [x] NodeDetails panel appears on right sidebar
  - [x] shows Type, IP, Packets, Bytes, Protocols

- [x] **Edge selection**
  - [x] EdgeDetails panel appears on right sidebar
  - [x] shows Source, Target, Packets, Bytes, Protocols

### 2.3 — Topology Filters
- [x] **Protocol toggles** — verified in browser (2026-10-07) ✅
- [x] **Quick filters (Local/External/DNS/Plaintext/Scans)** — verified in browser (2026-10-07) ✅
- [x] **Min packets slider** — REMOVED entirely (2026-10-07, user decision) ✅
- [x] **Isolate node + Clear All Filters** — implemented (incl. stopping Follow TCP Stream) ✅

### 2.4 — Packet Drill-Down with Filters
> ~~BLOCKED: Backend returns 500 error~~ — FIXED 2026-09-20. Packets are now visible.

- [x] **NodeDetails → Packets** — packets load and display
- [x] **EdgeDetails → Packets** — packets load and display
- [x] **Packet table view + dissection flow** — verified in browser by user (2026-10-07): toggle, dissection, Back/X, resizable panel, Follow TCP Stream all working ✅

### 2.5 — Session Management
- [x] **Inline past sessions on upload screen** — anonymous users see sessions below dropzone with Load + Delete
- [x] **My Sessions page** — logged-in users access via profile dropdown, has Load + Delete + New Session buttons
- [x] **Session dedup** — same PCAP won't create duplicate sessions (backend SHA256 checksum)
- [x] **Session list scoped by owner** — cookie-based for anonymous, user_id for logged-in
- [x] **Logo navigates home** — clicking NetVisor logo returns to upload screen from anywhere
- [x] **Profile dropdown** — New Session, My Sessions, Logout (logged-in users)
- [x] **FIX: "My Sessions" not accessible from graph view** — created `handleMySessions` that clears `activeTopology` before showing My Sessions ✅
- [x] **FIX: Logout from My Sessions shows blank page** — MySessions component handles `!user` with "Please sign in" message ✅

### 2.6 — Responsive Behavior
- [ ] **Graph resize**
  - Resize the browser window while on graph view
  - ✅ Verify: graph resizes to fill available space

---


## Priority 2 — Bugs & tech debt (was P3)

- [x] Fix Dagre layout — `cytoscape-dagre` installed + registered in NetworkGraph.tsx ✅
- [x] Remove duplicate `FileDropzone` — deleted unused standalone component, `App.tsx` inline copy is the real one ✅
- [x] Add `favicon.svg` — already exists in `public/` and tracked; TODO was stale ✅
- [ ] Add test framework — install vitest + testing-library, write tests for hooks/components
- [x] **FIX: Packets 500 error** — FIXED 2026-09-20 ✅
- [x] **FIX: AllSessions "Load" button** — rewrote with inline sessions + MySessions with Load buttons ✅
- [x] **VERIFIED: Google OAuth** — working as of 2026-09-16
- [x] **TEST: Topology filters** — superseded by the full left-panel overhaul + user
  testing sessions (2026-10-19..23); the filter UX was rebuilt from scratch since
- [x] **FIX: "My Sessions" not accessible from graph view** — created `handleMySessions` that clears `activeTopology` before showing My Sessions ✅
- [x] **FIX: Logout from My Sessions shows blank page** — MySessions component handles `!user` with "Please sign in" message ✅

---


## Priority 2 — UI appearance polish (was P3.5)

- [ ] **Fix detailed packets appearance** — packet rows, hex payload, layout in PacketFilterBar
- [ ] **Fix sidebar appearance** — NodeDetails / EdgeDetails panel styling, spacing, readability
- [ ] **Visual overhaul: background & atmosphere** (user-added 2026-11-17) —
  ⭐ STARFIELD PART DONE 2026-11-18 (c024ca8, shipped in v1.3.0,
  `archive/ux/visual-atmosphere`): NEW
  `src/components/atmosphere/Starfield.tsx` (+256; honors
  `prefers-reduced-motion` — static frame, no loop), visible light-mode
  stars. STILL OPEN: the design pass over popular product pages
  (Linear, Vercel, Stripe…) — borrow their look principles: restrained
  palettes, depth via layering not borders, generous spacing, one
  accent color. Coordinate with the "General readability pass" item
  below — one design language, two work items
- [ ] **Visitor analytics: GA4 tracking tag** — ⭐ PROMOTED TO TOP PRIORITY
  2026-11-27 (see the work-order checklist at the top of this file — full
  implementation how-to there). ⚠️ DEMO-ONLY (user decision 2026-11-27):
  tracking runs ONLY on the user's public demo (netvisor.tomaszbyczek.pl);
  self-hosted/Docker deployments get NO tracking and the env var is never
  mentioned in compose/.env.example/README. Shape agreed 2026-11-23:
  `NETVISOR_GA4_MEASUREMENT_ID` env var → surfaced via /api/config →
  gtag.js loads only when present (env-gated, no rebuild). BLOCKED on the
  user's GA4 Measurement ID (G-XXXXXXX from analytics.google.com —
  different from the OAuth client ID). UPDATE 2026-11-29: unblocked +
  shipped (v1.13.0) and the delivery path CHANGED to a CI secret
  (panel env proven broken on the prod host) — v1.13.1 pending re-run
  confirmation; only user verification (Realtime) remains — full status
  in work-order item 1.


---


## Priority 2 — UX improvements (was P5)

### Readability & Visuals
- [ ] **General readability pass** — app is hard to read while browsing; review typography, contrast, spacing, information density across all views
- [x] **Graph node icons** — DONE 2026-10-23: all 6 device icons redesigned
  (Cisco-style router, switch, rack server, brick firewall, workstation, unknown badge),
  clipped to node shape, crisp at 32-70px
- [ ] **Formatting is off** — packet info / dissection values / stats rendering; check monospace alignment, truncation, line wrapping, unit formatting

### Features
- [x] **Left panel filter updates** — DONE: full overhaul merged 2026-10-19 + Apply-mode,
  octet IP matching, tri-state protocol chips (see First User Feedback section)
- [x] **Light mode** — DONE (`archive/feat/light-mode`): theme toggle with palette remap, persisted
- [ ] **Follow TCP Stream** ✅ (moved to main, 2026-10-01)
- [x] **"Show on Graph" doesn't mark the packet** — ✅ RESOLVED 2026-11-23
  via STREAM FOCUS (ad2a56d, shipped v1.6.0, `archive/ux/stream-focus-marker`)
  — a design rework rather than the original marker idea: the "Show on
  Graph" button is DELETED; Follow TCP Stream sets a yellow marker (node
  static amber border + edge/arrow color only — pulse/width overrides
  REJECTED by user) + camera glide to center; packet panel auto-returns
  to the stream-filtered list; graph no longer prunes to stream
  endpoints; ONE cancel path (Filters tab's amber "Stream focus" row)
- [ ] **Improve packet drill-down UX** — loading states, pagination controls, empty states


## Priority 3 — Future features (was P4)

- [ ] Graph export to PNG / SVG
- [ ] Routing (if multiple views are needed)
- [ ] CI/CD pipeline — GitHub Actions for lint, test, build
- [ ] Responsive layout for mobile/tablet

- [ ] **Packet decryption (multi-method)** — MOVED to Priority 3 (in-flight branch
  `feat/packet-decryption`): per-session decryption config supporting multiple methods simultaneously:
  - **TLS keylog file** (SSLKEYLOGFILE) — decrypts TLS 1.2/1.3 + ECDHE (gold standard, self-captured traffic)
  - **RSA private keys** (`.pem`) — multiple keys, optional IP:port mapping; legacy static-RSA TLS only
  - **WPA/WPA2 passwords** — `SSID:password` pairs for 802.11 captures (high value for WiFi pcaps)
  - **IPsec PSK** — IKEv1/IKEv2 pre-shared keys
  - **SNMP community strings**
  - Implementation: `build_decryption_args()` in tshark service → `-o` flag list; files in `data/keys/{session_id}/`; UI upload/attach flow with toggle; "decrypted" badge on packets; HTTP Basic auth inside TLS falls out automatically (Basic headers in plaintext captures are base64 — consider a "decode credentials" helper in packet details)
  - Keys/passwords never logged, never returned via API

---


## Known Issues

- [x] ~~`shadcn/ui` mentioned in AGENTS.md but not installed~~ — RESOLVED: removed from agent docs, project uses Tailwind directly ✅
- Cytoscape bundle size warning (772 KB) — consider code splitting
- [x] ~~Dagre layout crashes~~ — FIXED: installed `cytoscape-dagre` + registered extension
- [x] ~~tshark packet drill-down returns 500~~ — FIXED 2026-09-20
- Session history: old sessions lost when DB was reset (stale schema). Fresh uploads work.

---
