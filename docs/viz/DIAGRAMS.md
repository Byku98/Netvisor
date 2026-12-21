# NetVisor — architecture &amp; flows

> grounded in .opencode/knowledge + memory TODOs · 2026-12-21

Each diagram below is rendered from the Mermaid source in
[`diagrams.json`](diagrams.json) — the single source of truth.
Edit the JSON, then regenerate with this project's `project-viz` renderer.

**Legend:**

| ● | meaning |
|---|---------|
| <img src="svg/legend-impl.svg" width="14" alt="implemented"> | implemented |
| <img src="svg/legend-planned.svg" width="14" alt="designed / planned"> | designed / planned |
| <img src="svg/legend-future.svg" width="14" alt="deferred / out of scope"> | deferred / out of scope |
| <img src="svg/legend-ext.svg" width="14" alt="external service"> | external service |

---

## Contents

1. [Scope &amp; implementation](#1-scope--implementation)
2. [System architecture](#2-system-architecture)
3. [Process: PCAP upload &amp; dedup](#3-process-pcap-upload--dedup)
4. [Process: session lifecycle &amp; capture storage](#4-process-session-lifecycle--capture-storage)
5. [Process: packet filtering &amp; search](#5-process-packet-filtering--search)
6. [Process: AI assistant round-trip](#6-process-ai-assistant-round-trip)
7. [Process: auth &amp; session ownership](#7-process-auth--session-ownership)
8. [Process: release pipeline](#8-process-release-pipeline)
9. [Process: capture agent mission run (implemented)](#9-process-capture-agent-mission-run-implemented)
10. [Process: live capture end-to-end](#10-process-live-capture-end-to-end)
11. [Process: NV mission pipeline (Branch 2 backend)](#11-process-nv-mission-pipeline-branch-2-backend)
12. [Process: mission stop and recovery](#12-process-mission-stop-and-recovery)
13. [Process: multi-host mission dispatch (POC findings)](#13-process-multi-host-mission-dispatch-poc-findings)

---

## 1. Scope &amp; implementation

*v1.18.0: AI analysis (#45) and external database (#2-#4) shipped — all scope items implemented; hardening round (#59 #64 #77 #78 #82 #84) landed; #43 shipped 2026-12-21 (Sanding the Edges): analysis=retransmissions filter + Errors / retransmissions preset; #91 shipped 2026-12-21: new_hosts_window_s computed frame-set filter + New hosts preset (30 s window); #99 shipped 2026-12-21: analyze node/capture/stream append into the current chat (optional chat_id, lazy chat create, persisted messages + usage, returned chat_id continues the chat; separate analysis panel removed); #39 shipped 2026-12-21: agent hello hostname → display_hostname (CN fallback, no-clobber); #53 post-completion mission flow (summary + Show captured traffic / Export / Start new capture); #98 Sparkles AI icons + AI-key gating; #56 + children #93-#98 closed; remaining work parked in the 2027 milestone*

![Scope &amp; implementation](svg/01-scope-implementation.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef planned fill:#e8f0fc,stroke:#4a7fd4,color:#1e3a8a
  classDef future fill:#fdf5e0,stroke:#c99a35,color:#854d0e,stroke-dasharray:5 4

  subgraph S1["Capture intake"]
    direction LR
    UP["PCAP upload<br/>multi-file · dedup · rename"]
    AGT["Capture agent binary<br/>Go · stdlib-only · signed missions<br/>arm → release · self-traffic excluded"]
    MS["Mission service<br/>CA · registry · CSR · manifest approval<br/>arm → release · streaming finalize · SSE"]
    CUI["Capture page UI<br/>missions · live graph"]
  end
  subgraph S2["Analysis"]
    direction LR
    TOP["Topology graph"]
    PKT["Packet table<br/>search · drill-down · streams"]
    EXP["Session export<br/>owner-only pcap download"]
    FIL["Filter stack<br/>scope · IP · port · protocols · flags · time · analysis (retransmissions) · new hosts"]
  end
  subgraph S3["AI layer"]
    direction LR
    AIC["Chat · insights · apply-to-filters"]
    AIA["Analyze node/stream/capture → chat<br/>explain-packet inline"]
  end
  subgraph S4["Platform"]
    direction LR
    AUTH["Auth — cookie · Google OAuth"]
    REL["Release pipeline · Docker · K8s"]
    EDB["External database"]
  end

  UP --> TOP
  UP --> PKT
  PKT --> FIL
  TOP --> AIC

  class UP,TOP,PKT,EXP,FIL,AIC,AUTH,REL,AGT,MS impl
  class CUI,AIA,EDB impl
```
</details>

## 2. System architecture

*agent merged 873bdff · mission service complete + review-gated on branch 7f5b778 · #39: agent hello optional hostname → display_hostname (CN fallback, no-clobber)*

![System architecture](svg/02-system-architecture.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart LR
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151
  classDef planned fill:#e8f0fc,stroke:#4a7fd4,color:#1e3a8a

  BR(["Browser"]) --> SPA
  subgraph FE["netvisor-frontend · React 19 + Vite"]
    SPA["SPA — Cytoscape graph<br/>stores · i18n EN/PL"]
  end
  subgraph BE["netvisor-backend · FastAPI"]
    API["routes/ — pcap · sessions · auth · config"]
    SRC["packet_source dispatcher"]
    TSH["tshark engine"]
    SCY["scapy engine"]
    PAR["parser · topology · device_classifier"]
    MSR["mission service — CA · registry · CSR<br/>missions · dialer · chunk ingest · live graph · SSE · finalize"]
  end
  subgraph AGM["netvisor-agent · Go stdlib-only · merged"]
    AGC["mTLS listener · mission runner"]
    AGK["AF_PACKET capture · chunker<br/>buffer · watchdog · allowlist · audit"]
  end
  subgraph STORE["data · runtime"]
    DB[("SQLite<br/>sessions · users · ai_usage")]
    PS[("pcapstore blobs<br/>content-addressed")]
    TJ[("topology JSON<br/>per session")]
    CH[("capture-chunks<br/>per mission · applied markers")]
  end
  EXT["Google OAuth"]
  GA["GA4 — demo only"]
  HOST["Deployments — shared host · k3s cluster"]
  HST["Target hosts — VMs · bare metal"]

  SPA -->|"REST /api"| API
  API --> SRC
  SRC --> TSH
  SRC --> SCY
  API --> PAR --> TJ
  API --> DB
  API --> PS
  API --> CH
  API -.-> EXT
  SPA -.-> GA
  API --- HOST
  MSR ==>|"outbound mTLS · NV dials"| AGC
  AGC --- AGK
  AGC -.->|"signed missions · gzipped chunks"| MSR
  AGK --- HST

  class SPA,API,SRC,TSH,SCY,PAR,AGC,AGK,MSR,CH impl
  class BR,EXT,GA,HOST,HST ext
```
</details>

## 3. Process: PCAP upload &amp; dedup

*validated against api-contract.md*

![Process: PCAP upload &amp; dedup](svg/03-pcap-upload-dedup.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  U(["User drops 1..N files"]) --> V["Validate — extensions · sizes · bundle cap"]
  V -->|"400/413 naming file"| ERR["Error to user"]
  V --> DED["SHA256 dedup — single file or sorted joined set"]
  DED -->|"existing checksum + owner"| EX["Return existing session<br/>cached topology"]
  DED -->|"new"| PARSE["Deep parse — all-or-nothing"]
  PARSE -->|"400 naming file"| ERR
  PARSE -->|"N >= 2"| MERGE["Merge chronologically — mergecap, scapy fallback"]
  MERGE --> BLOB
  PARSE -->|"single"| BLOB["Store blob in pcapstore<br/>sha256 blobkey"]
  BLOB --> SESS["Create session row<br/>auto-label or user label"]
  SESS --> RESP["TopologyResponse — nodes · edges · stats"]
  RESP --> U2(["Graph renders"])

  class U,U2,ERR ext
  class V,DED,EX,PARSE,MERGE,BLOB,SESS,RESP impl
```
</details>

## 4. Process: session lifecycle &amp; capture storage

![Process: session lifecycle &amp; capture storage](svg/04-session-lifecycle-capture-storage.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d

  SESS["Session created"] --> REF["pcapstore blob refcount +1"]
  REF --> USE["Load topology from JSON<br/>self-edges stripped"]
  USE --> LIVE["Session active — packets · filters · AI"]
  LIVE -->|"user deletes"| GC["Reference-release GC<br/>lock-guarded"]
  LIVE -->|"anonymous 24h expiry"| GC2["Startup cleanup<br/>expired sessions"]
  GC -->|"zero refs remain"| DEL["Unlink blob"]
  GC -->|"other sessions share it"| KEEP["Blob stays"]
  GC2 --> DEL
  DEL --> DONE(["DB row · blob · topology removed"])
  KEEP --> LIVE

  class SESS,REF,USE,LIVE,GC,GC2,DEL,KEEP impl
```
</details>

## 5. Process: packet filtering &amp; search

*both engines must stay identical — protocol= labels are port-table-based on both engines (#82); unknown labels match nothing; #43: analysis= is one shared computed TCP retransmission frame-set detector (tshark frame.number clause, scapy precomputed set); quick-filter preset Errors / retransmissions; #91: shared computed frame-set layer also serves new_hosts_window_s (first-seen window; different computed filters AND/intersect; wired to tshark frame.number set clause and scapy precomputed frame set); quick-filter preset New hosts (30 s window)*

![Process: packet filtering &amp; search](svg/05-packet-filtering-search.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d

  UI(["Left panel filters<br/>or searchbar"]) --> DRAFT["Draft state — applied on Apply<br/>search live-applies 400ms debounce"]
  DRAFT --> API["GET packets or packets/endpoints<br/>query params"]
  API --> SAN["search_terms sanitizer<br/>strip quotes caret whitespace"]
  API --> FLAGS["parse_flag_filter — AND semantics"]
  API --> IPF["parse_ip_filter — octet prefix"]
  API --> ANALYSIS["computed frame-set filters<br/>analysis= TCP retransmission detector · new_hosts_window_s first-seen window (AND/intersect)"]
  API --> DISP{"Engine dispatch<br/>NETVISOR_PACKET_SOURCE"}
  DISP -->|"tshark available"| TS["Build display filter<br/>version-aware WSRE<br/>protocol= labels from shared port table"]
  DISP -->|"fallback"| SC["Python filtering<br/>scapy packets"]
  ANALYSIS -->|"frame.number set clause"| TS
  ANALYSIS -->|"precomputed frame set"| SC
  TS --> PAG["Paginated rows + endpoint IPs"]
  SC --> PAG
  PAG --> GRAPH["Graph prunes to endpoints<br/>packet table updates"]

  class UI,GRAPH ext
  class DRAFT,API,SAN,FLAGS,IPF,ANALYSIS,DISP,TS,SC,PAG impl
```
</details>

## 6. Process: AI assistant round-trip

*slice 1+2 shipped · #99 shipped 2026-12-21: analyze node/capture/stream route into the chat as normal chat turns (optional chat_id, lazy chat create, persisted user + assistant messages + usage, returned chat_id continues chatting); chat panel opens and appends user + assistant bubbles; explain packet stays inline/stateless; separate AIAnalysisPanel removed*

![Process: AI assistant round-trip](svg/06-ai-assistant-round-trip.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef planned fill:#e8f0fc,stroke:#4a7fd4,color:#1e3a8a
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  Q(["User asks in chat<br/>or runs analyze action"]) --> KEY{"Key source"}
  KEY -->|"personal"| PK["BYO key — encrypted in DB"]
  KEY -->|"enterprise"| EK["Env key + rate limit 20/15min"]
  PK --> ASK["POST sessions/id/ask · analyze/*<br/>optional chat_id body"]
  EK --> ASK
  ASK --> CTX["Context builder — topology summary<br/>question focus · packet sample ~4k budget"]
  CTX --> LLM["Provider adapter — OpenAI-compat or Anthropic"]
  LLM -->|"429"| BAN["Banner with provider reason"]
  LLM --> RESP["Answer markdown + fenced JSON insights"]
  RESP --> TURN["Chat turn — optional chat_id · lazy chat create<br/>persist user + assistant messages + usage<br/>returns chat_id"]
  TURN --> PANEL["Chat panel — appends user + assistant bubbles<br/>adopts chat_id · user continues chatting"]
  PANEL --> INSP["Parse insights — filter intents + highlight"]
  INSP --> APPLY["One-click APPLY — patch filters · graph highlight layer"]
  PANEL --> HIST["Chat history — export md · delete"]
  EXPL["Explain packet — inline in PacketDetails<br/>stateless · no chat"]

  class Q,APPLY,HIST,PANEL,EXPL ext
  class KEY,PK,EK,ASK,CTX,LLM,RESP,TURN,INSP impl
```
</details>

## 7. Process: auth &amp; session ownership

*cookie/OAuth/JWT*

![Process: auth &amp; session ownership](svg/07-auth-session-ownership.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  GO(["Visitor"]) -->|"no login"| ANON["Anonymous — netvisor_session cookie<br/>sessions expire 24h"]
  GO -->|"email"| REG["Register / login — JWT"]
  GO -->|"Google"| OAUTH["Google Identity — token verification<br/>client id served via config endpoint"]
  OAUTH --> LOGIN["7-day httpOnly Secure cookie"]
  REG --> LOGIN
  LOGIN --> OWN["Owner-scoped everything —<br/>sessions · dedup · rename · AI keys"]
  ANON --> OWN2["Owner-scoped by cookie"]

  class GO,OAUTH ext
  class ANON,REG,LOGIN,OWN,OWN2 impl
```
</details>

## 8. Process: release pipeline

*v1.18.0: Gates checks tag vs APP_VERSION (#88) and runs vitest (#59); smoke is 429-tolerant (#6); Docker pushes latest only*

![Process: release pipeline](svg/08-release-pipeline.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  T(["Tag push vN.N.N"]) --> GATES["Gates — tag↔APP_VERSION · ruff · pytest xdist · tsc · vitest"]
  GATES -->|"fail"| STOP(["Release blocked"])
  GATES --> BUILD["Build — build:prod + backend package"]
  BUILD --> GHREL["GitHub Release — changelog body · artifacts"]
  GHREL --> FTP["FTP deploy to shared host<br/>data and env protected"]
  FTP --> DOCKER["Docker image build · smoke · push<br/>latest only (fresh installs)"]
  DOCKER --> SMOKE["Prod smoke — health 200 · config version equals tag<br/>429-tolerant: Retry-After + budget · warning exit 0 when blind"]
  SMOKE --> DONE(["Release live"])

  class T,GATES,STOP,BUILD,GHREL,FTP,DOCKER,SMOKE,DONE impl
  class T ext
```
</details>

## 9. Process: capture agent mission run (implemented)

*v1.16.0: two-phase start — agent PREPARES on accept, opens capture only on mission_release (PROTOCOL.md §8: self-traffic exclusion · §10: NV/agent version coupling) · #39: agent hello carries optional hostname → display_hostname (additive protocol v1, CN fallback, no-clobber)*

![Process: capture agent mission run (implemented)](svg/09-capture-agent-mission-run.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  NV(["NV dials agent :7600<br/>TLS 1.3 · client cert CN checked"]) --> HELLO["hello — identity + version · optional hostname → display_hostname<br/>CN fallback · no-clobber on missing/empty<br/>capability sheet: interfaces · IPs · MTU · listening ports<br/>passive sysfs + /proc/net only"]
  HELLO --> OFFER["NV offers signed mission<br/>ed25519 over canonical JSON"]
  OFFER --> VER{"Verify — signature · pinned NV key<br/>host CN · window · caps · slot"}
  VER -->|"fail"| REF["Explicit refusal code<br/>+ audit event"]
  VER -->|"pass"| ALLOW{"Allowlist — approved ports<br/>+ interfaces · panic file"}
  ALLOW -->|"violation"| REF
  ALLOW -->|"pass"| PREP["PREPARE on accept — no capture yet<br/>release-timeout armed: arm+30s grace"] -->|"mission_release (mTLS, unsigned)"| CAP["Open sources — AF_PACKET capture<br/>kernel BPF + userspace matcher<br/>agent's own NV transport excluded"]
  PREP -->|"no release in time"| RTO["Abort · audit mission_release_timeout"]
  CAP -->|"open/read error on one iface"| DEG["Bounded reopen ×2 (~1s)<br/>still dead: iface marked dead<br/>healthy siblings keep capturing<br/>detail gains a degraded note"]
  DEG -->|"all sources dead"| ENDF["Mission failed<br/>detail lists the dead interfaces"]
  DEG -->|"recovered"| CAP
  CAP --> CHUNK["Chunk rotate — 5 s or 5 MiB first<br/>gzip classic pcap"]
  CHUNK --> BUF["5 MiB rolling buffer<br/>4 retries · ack-then-delete<br/>overflow drops oldest + audit<br/>terminal detail notes dropped chunks"]
  BUF -->|"chunk frames"| ACK{"NV ack by id + seq"}
  ACK -->|"yes"| DEL["Chunk freed"]
  ACK -->|"no · x4"| PARK["Chunk parked<br/>reconnect resets retries"]
  PING["NV pings every 5s"] --> WD{"3 missed?"}
  WD -->|"yes"| ORPH["Agent stops capture itself<br/>buffer retained · mission orphaned"]
  WD -->|"no"| CAP
  STOPC["NV stop · SIGTERM · panic file"] --> END["Graceful stop<br/>terminal status + mission_complete frame"]
  AUD["Every transition → JSONL audit<br/>+ host syslog/journald"]

  class NV,ACK ext
  class HELLO,OFFER,VER,REF,ALLOW,PREP,RTO,CAP,CHUNK,BUF,DEL,PARK,PING,WD,ORPH,STOPC,END,AUD,DEG,ENDF impl
```
</details>

## 10. Process: live capture end-to-end

*end-to-end verified at small scale on the live minipc (65-packet SSH mission -&gt; session) · v1.15.0 fixed the offer/settle races · v1.16.0: synchronized start shipped — the mission arms then releases, hosts capture together from the release instant, and streaming finalize (#17) removed the 11-host OOM*

![Process: live capture end-to-end](svg/10-live-capture-end-to-end.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef planned fill:#e8f0fc,stroke:#4a7fd4,color:#1e3a8a
  classDef future fill:#fdf5e0,stroke:#c99a35,color:#854d0e,stroke-dasharray:5 4
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  OP(["Operator opens Capture page"]) --> REG2["Registry — agents online · capability sheets"]
  REG2 --> SEL["Pick hosts + interfaces + approved ports<br/>per-host include · online-only<br/>optional IP constraints"]
  SEL --> REASON["Mandatory reason — audited"]
  REASON --> SIGN["NV signs mission — id · filter · window · limits"]
  SIGN --> PREF["Pre-flight at create — agents online + manifest-approved<br/>per-host failure reasons block the mission"]
  PREF --> DIAL["Dispatch — NV dials agents over mTLS"]
  DIAL --> ARM["Mission ARMS — agents PREPARE, no capture yet<br/>60s arm timeout · ≤10 hosts (config cap)"]
  ARM -->|"all armed"| REL2["RELEASE — hosts start capturing together"]
  ARM -->|"partial"| REL2
  ARM -->|"zero armed · refusals"| FAILM["Mission fails — per-host reasons"]
  REL2 --> CAPA["Agent mission run — see agent internals diagram"]
  CAPA -->|"gzipped chunks"| ING["Chunk ingest — ack idempotent<br/>re-ack on reconnect"]
  ING --> DELTA["Parse chunk — incremental topology deltas"]
  DELTA --> SSE["SSE push — one merged growing graph"]
  SSE --> STOPU(["Operator STOP ALL or per-host stop"])
  STOPU --> FINISH["Finalize — streaming merge → blob store → parse<br/>standard session · per-host attribution"]
  CAPA -->|"NV lost 15s"| ORPH["Mission orphaned<br/>partial data per retention config"]
  PODC["Pod-netns capture"]

  class CAPA,ORPH,REG2,SEL,REASON,SIGN,PREF,DIAL,ARM,REL2,FAILM,ING,DELTA,SSE,FINISH impl
  class OP,STOPU ext
  class PODC future
```
</details>

## 11. Process: NV mission pipeline (Branch 2 backend)

*Branch 2 complete @ 7f5b778 · pytest 488 · both review axes PASS-WITH-NOTES*

![Process: NV mission pipeline (Branch 2 backend)](svg/11-nv-mission-pipeline.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef planned fill:#e8f0fc,stroke:#4a7fd4,color:#1e3a8a
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  U(["Operator — POST /capture/missions"]) --> VAL["Validate — reason · owner · limits"]
  VAL --> STATE["Mission + per-host tasks created<br/>SQLite · 6-state machine"]
  STATE --> SIGN["Sign envelope — ed25519<br/>canonical JSON · sorted filters"]
  SIGN --> LIVE{"Agent connection live?"}
  LIVE -->|"yes"| DIRECT["Direct dispatch on live connection<br/>session-live gate · dispatch lock"]
  LIVE -->|"no"| DIAL["Dialer thread dials agent<br/>TLS 1.3 · CA + peer-CN check"]
  DIAL --> HELLO["hello + capability sheet"]
  HELLO --> OFFERD["Dispatch offers, then stops"]
  DIRECT --> RUN["Receive chunks across heartbeat ticks"]
  OFFERD --> RUN
  RUN --> ING["Persist chunk — fsync, DB row<br/>then ack by (mission, agent, seq)"]
  ING -->|"redelivery"| REACK["Re-ack no-op · conflict audited"]
  ING --> APPLY["Ordered apply by seq<br/>gap stalls · retries fill it"]
  APPLY --> MERGE["ONE merged growing graph<br/>classifier folds incrementally"]
  MERGE --> SSEP["SSE stream — snapshot then deltas<br/>owner-scoped · keepalive · clean close"]
  SSEP --> UI(["FE Capture page — planned"])
  RUN -->|"agent silent 300s"| SWEEP["Orphan sweep — mission orphaned<br/>partial capture finalized"]
  RUN -->|"mission_complete"| CNT["Reconcile counters<br/>chunks_dropped audited"]
  CNT --> FINAL["Finalize — assemble per agent by seq<br/>merge → pcapstore"]
  FINAL --> SESS["Standard session + capture_meta<br/>browsable with all existing tooling"]
  FINAL --> RET["Retention sweep — chunk files<br/>removed once session exists"]
  AUD["Every transition → append-only audit"]

  class U,UI ext
  class VAL,STATE,SIGN,DIRECT,DIAL,HELLO,OFFERD,ING,REACK,APPLY,MERGE,SSEP,SWEEP,CNT,FINAL,SESS,RET,AUD impl
```
</details>

## 12. Process: mission stop and recovery

*Mission stop reliability shipped in v1.14.2 (8e0023a); per-host stop (#32) shipped 2026-12-16: POST /missions/{id}/stop/{agent_cn} flips one task, dispatches to that agent only, mission finalizes when the last task confirms; #33 closed after focused verification.*

![Process: mission stop and recovery](svg/12-mission-stop-and-recovery.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  U(["Operator stops ONE host<br/>(per-task stop button)"]) --> API1["POST /missions/id/stop/agent_cn<br/>flips only that task to stopping"]
  API1 --> DISPATCH["mission_stop to that agent only<br/>re-sent on reconnect via pending stops"]
  ALL(["Operator presses STOP ALL<br/>(whole-mission stop)"]) --> API["POST /missions/id/stop"]
  API --> MARK["All non-terminal tasks enter stopping<br/>audit records request time"]
  MARK --> LIVE{"Agent connected?"}
  DISPATCH --> LIVE2{"Target agent connected?"}
  LIVE2 -->|"yes"| SEND["Send mission_stop"]
  LIVE2 -->|"no"| QUEUE["Retry stop on reconnect"]
  QUEUE --> SEND
  LIVE -->|"yes"| SEND
  LIVE -->|"no"| QUEUE
  SEND --> KN{"Agent knows mission?"}
  KN -->|"yes"| OK["Stop capture and report result"]
  KN -->|"no"| UNKNOWN["Report failed status"]
  MARK -.-> SWEEP["Sweep unconfirmed stops after grace<br/>even when the agent is online"]
  OK --> SET["Settle task and free agent slot<br/>last terminal task finalizes the mission"]
  UNKNOWN --> SET
  SWEEP --> SET

  class U,ALL ext
  class API,API1,MARK,DISPATCH,LIVE,LIVE2,SEND,QUEUE,KN,OK,UNKNOWN,SWEEP,SET impl
```
</details>

## 13. Process: multi-host mission dispatch (POC findings)

*validated against dialer.py + POC evidence 2026-12-10 · fixes merged on main: v1.15.0 (2026-12-13) offer race #9, settle race #19 + sweep heal #20 + stop force-settle #21 · Wave 2 merged 2026-12-14 on main (v1.16.0): two-phase synchronized start (#16), streaming finalize (#17), self-traffic exclusion (#18); remaining planned: none from the POC report — the deployment-stages doc and GitHub project track future work*

![Process: multi-host mission dispatch (POC findings)](svg/13-multi-host-mission-dispatch.svg)
<details><summary>Mermaid source</summary>
```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef planned fill:#e8f0fc,stroke:#4a7fd4,color:#1e3a8a
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  OP(["Operator starts mission"]) --> CMP["Compose tasks —<br/>included + online hosts"]
  CMP --> DIAL["Offers dispatched<br/>per agent connection"]
  DIAL -->|"first agent accepts"| R1{{"RACE 1 — offer race:<br/>first accept flips mission to running"}}
  R1 -->|"later hello"| NOOFF["No offer found —<br/>pending tasks stranded"]
  NOOFF --> FIX1["FIXED: pending_offers accepts<br/>mission state pending + running"]

  ST(["Operator presses STOP"]) --> SET["Stop / settle path"]
  SET --> R2{{"RACE 2 — concurrent stop<br/>confirmations settle on stale reads"}}
  R2 --> FIX2["FIXED: serialize<br/>frame handlers"]
  R2 --> FIX3["FIXED: re-settle<br/>after commit"]
  R2 --> FIX4["FIXED: orphan sweep heals<br/>non-terminal missions with<br/>all-terminal tasks"]

  DIAL -->|"11 hosts · unfiltered"| OOM["N-host start + backend OOM<br/>under unfiltered capture"]
  OOM --> FIX5["FIXED: two-phase synchronized start (#16)<br/>+ streaming finalize (#17)<br/>+ self-traffic exclusion (#18)"]

  class OP,ST ext
  class CMP,DIAL,R1,NOOFF,SET,R2,OOM,FIX1,FIX2,FIX3,FIX4,FIX5 impl
```
</details>

---

*Regenerate the SVGs with the project-viz renderer — it reads `diagrams.json`,
so never edit the SVGs or this file's diagram sections by hand.*
