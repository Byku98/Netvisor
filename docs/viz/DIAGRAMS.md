# NetVisor — architecture & flow diagrams

> grounded in `.opencode/knowledge` + memory TODOs · 2026-12-04

Each diagram below is rendered from the Mermaid source in
[`docs/viz/diagrams.json`](diagrams.json) — the single source of truth.
This page is the **static** view (visible directly on GitHub); the
**interactive** version of the same diagrams lives on
[GitHub Pages](https://byku98.github.io/Netvisor/docs/viz/diagrams.html).

**Legend:**

| ● | meaning |
|---|---------|
| <img src="svg/legend-impl.svg" width="14" alt="implemented"> | implemented |
| <img src="svg/legend-planned.svg" width="14" alt="designed / planned"> | designed / planned |
| <img src="svg/legend-future.svg" width="14" alt="deferred / out of scope"> | deferred / out of scope |
| <img src="svg/legend-ext.svg" width="14" alt="external service"> | external service |

---

## Contents

1. [Scope & implementation](#1-scope--implementation)
2. [System architecture](#2-system-architecture)
3. [Process: PCAP upload & dedup](#3-process-pcap-upload--dedup)
4. [Process: session lifecycle & capture storage](#4-process-session-lifecycle--capture-storage)
5. [Process: packet filtering & search](#5-process-packet-filtering--search)
6. [Process: AI assistant round-trip](#6-process-ai-assistant-round-trip)
7. [Process: auth & session ownership](#7-process-auth--session-ownership)
8. [Process: release pipeline](#8-process-release-pipeline)
9. [Process: capture agent mission run (implemented)](#9-process-capture-agent-mission-run-implemented)
10. [Process: live capture end-to-end](#10-process-live-capture-end-to-end)

---

## 1. Scope & implementation

*agent merged 2026-12-04 · mission service slice 1/4*

![Scope & implementation](svg/01-scope-implementation.svg)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef planned fill:#e8f0fc,stroke:#4a7fd4,color:#1e3a8a
  classDef future fill:#fdf5e0,stroke:#c99a35,color:#854d0e,stroke-dasharray:5 4

  subgraph S1["Capture intake"]
    direction LR
    UP["PCAP upload<br/>multi-file · dedup · rename"]
    AGT["Capture agent binary<br/>Go · stdlib-only · signed missions"]
    MS["Mission service<br/>CA · registry · CSR · ingest · SSE"]
    CUI["Capture page UI<br/>missions · live graph"]
  end
  subgraph S2["Analysis"]
    direction LR
    TOP["Topology graph"]
    PKT["Packet table<br/>search · drill-down · streams"]
    FIL["Filter stack<br/>scope · IP · port · protocols · flags · time"]
  end
  subgraph S3["AI layer"]
    direction LR
    AIC["Chat · insights · apply-to-filters"]
    AIA["Analyze node/stream<br/>explain-packet"]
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

  class UP,TOP,PKT,FIL,AIC,AUTH,REL,AGT impl
  class MS,CUI,AIA planned
  class EDB future
```

</details>

## 2. System architecture

*agent merged 873bdff · mission service on branch*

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
    MSR["mission service — CA · registry · CSR<br/>missions · ingest · SSE · slice 1/4"]
  end
  subgraph AGM["netvisor-agent · Go stdlib-only · merged"]
    AGC["mTLS listener · mission runner"]
    AGK["AF_PACKET capture · chunker<br/>buffer · watchdog · allowlist · audit"]
  end
  subgraph STORE["data · runtime"]
    DB[("SQLite<br/>sessions · users · ai_usage")]
    PS[("pcapstore blobs<br/>content-addressed")]
    TJ[("topology JSON<br/>per session")]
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
  API -.-> EXT
  SPA -.-> GA
  API --- HOST
  MSR ==>|"outbound mTLS · NV dials"| AGC
  AGC --- AGK
  AGC -.->|"signed missions · gzipped chunks"| MSR
  AGK --- HST

  class SPA,API,SRC,TSH,SCY,PAR,AGC,AGK impl
  class MSR planned
  class BR,EXT,GA,HOST,HST ext
```

</details>

## 3. Process: PCAP upload & dedup

*validated against api-contract.md*

![PCAP upload & dedup](svg/03-pcap-upload-dedup.svg)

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

## 4. Process: session lifecycle & capture storage

![Session lifecycle & capture storage](svg/04-session-lifecycle-capture-storage.svg)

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

## 5. Process: packet filtering & search

*both engines must stay identical*

![Packet filtering & search](svg/05-packet-filtering-search.svg)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d

  UI(["Left panel filters<br/>or searchbar"]) --> DRAFT["Draft state — applied on Apply<br/>search live-applies 400ms debounce"]
  DRAFT --> API["GET packets or packets/endpoints<br/>query params"]
  API --> SAN["search_terms sanitizer<br/>strip quotes caret whitespace"]
  API --> FLAGS["parse_flag_filter — AND semantics"]
  API --> IPF["parse_ip_filter — octet prefix"]
  API --> DISP{"Engine dispatch<br/>NETVISOR_PACKET_SOURCE"}
  DISP -->|"tshark available"| TS["Build display filter<br/>version-aware WSRE"]
  DISP -->|"fallback"| SC["Python filtering<br/>scapy packets"]
  TS --> PAG["Paginated rows + endpoint IPs"]
  SC --> PAG
  PAG --> GRAPH["Graph prunes to endpoints<br/>packet table updates"]

  class UI,GRAPH ext
  class DRAFT,API,SAN,FLAGS,IPF,DISP,TS,SC,PAG impl
```

</details>

## 6. Process: AI assistant round-trip

*slice 1+2 shipped*

![AI assistant round-trip](svg/06-ai-assistant-round-trip.svg)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef planned fill:#e8f0fc,stroke:#4a7fd4,color:#1e3a8a
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  Q(["User asks in panel"]) --> KEY{"Key source"}
  KEY -->|"personal"| PK["BYO key — encrypted in DB"]
  KEY -->|"enterprise"| EK["Env key + rate limit 20/15min"]
  PK --> ASK["POST sessions/id/ask"]
  EK --> ASK
  ASK --> CTX["Context builder — topology summary<br/>question focus · packet sample ~4k budget"]
  CTX --> LLM["Provider adapter — OpenAI-compat or Anthropic"]
  LLM -->|"429"| BAN["Banner with provider reason"]
  LLM --> RESP["Answer markdown + fenced JSON insights"]
  RESP --> INSP["Parse insights — filter intents + highlight"]
  INSP --> APPLY["One-click APPLY — patch filters · graph highlight layer"]
  RESP --> HIST["Chat history — export md · delete"]
  AIA["Analyze node/stream · explain-packet"]

  class Q,APPLY,HIST,AIA ext
  class KEY,PK,EK,ASK,CTX,LLM,RESP,INSP impl
```

</details>

## 7. Process: auth & session ownership

*cookie/OAuth/JWT*

![Auth & session ownership](svg/07-auth-session-ownership.svg)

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

![Release pipeline](svg/08-release-pipeline.svg)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  T(["Tag push vN.N.N"]) --> GATES["Gates — ruff · pytest xdist · tsc"]
  GATES -->|"fail"| STOP(["Release blocked"])
  GATES --> BUILD["Build — build:prod + backend package"]
  BUILD --> GHREL["GitHub Release — changelog body · artifacts"]
  GHREL --> FTP["FTP deploy to shared host<br/>data and env protected"]
  FTP --> DOCKER["Docker image build · smoke · push<br/>version tag + latest"]
  DOCKER --> SMOKE["Prod smoke — health 200 · config version equals tag<br/>429-aware poll 10min"]
  SMOKE --> DONE(["Release live"])

  class T,GATES,STOP,BUILD,GHREL,FTP,DOCKER,SMOKE,DONE impl
  class T ext
```

</details>

## 9. Process: capture agent mission run (implemented)

*merged 873bdff · wire contract PROTOCOL.md*

![Capture agent mission run](svg/09-capture-agent-mission-run.svg)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  NV(["NV dials agent :7600<br/>TLS 1.3 · client cert CN checked"]) --> HELLO["hello — identity + version<br/>capability sheet: interfaces · IPs · MTU · listening ports<br/>passive sysfs + /proc/net only"]
  HELLO --> OFFER["NV offers signed mission<br/>ed25519 over canonical JSON"]
  OFFER --> VER{"Verify — signature · pinned NV key<br/>host CN · window · caps · slot"}
  VER -->|"fail"| REF["Explicit refusal code<br/>+ audit event"]
  VER -->|"pass"| ALLOW{"Allowlist — approved ports<br/>+ interfaces · panic file"}
  ALLOW -->|"violation"| REF
  ALLOW -->|"pass"| CAP["AF_PACKET capture on interfaces<br/>kernel BPF + userspace matcher"]
  CAP --> CHUNK["Chunk rotate — 5s or 5MB first<br/>gzip classic pcap"]
  CHUNK --> BUF["2MB rolling buffer<br/>4 retries · ack-then-delete<br/>overflow drops oldest + audit"]
  BUF -->|"chunk frames"| ACK{"NV ack by id + seq"}
  ACK -->|"yes"| DEL["Chunk freed"]
  ACK -->|"no · x4"| PARK["Chunk parked<br/>reconnect resets retries"]
  PING["NV pings every 5s"] --> WD{"3 missed?"}
  WD -->|"yes"| ORPH["Agent stops capture itself<br/>buffer retained · mission orphaned"]
  WD -->|"no"| CAP
  STOPC["NV stop · SIGTERM · panic file"] --> END["Graceful stop<br/>terminal status + mission_complete frame"]
  AUD["Every transition → JSONL audit<br/>+ host syslog/journald"]

  class NV,ACK ext
  class HELLO,OFFER,VER,REF,ALLOW,CAP,CHUNK,BUF,DEL,PARK,PING,WD,ORPH,STOPC,END,AUD impl
```

</details>

## 10. Process: live capture end-to-end

*agent side impl · NV side planned (slice 1/4)*

![Live capture end-to-end](svg/10-live-capture-end-to-end.svg)

<details><summary>Mermaid source</summary>

```mermaid
flowchart TB
  classDef impl fill:#e9f7ef,stroke:#2f9e5f,color:#14532d
  classDef planned fill:#e8f0fc,stroke:#4a7fd4,color:#1e3a8a
  classDef future fill:#fdf5e0,stroke:#c99a35,color:#854d0e,stroke-dasharray:5 4
  classDef ext fill:#f1f3f7,stroke:#aab2bf,color:#374151

  OP(["Operator opens Capture page"]) --> REG2["Registry — agents online · capability sheets"]
  REG2 --> SEL["Click interfaces + approved ports<br/>optional IP constraints"]
  SEL --> REASON["Mandatory reason — audited"]
  REASON --> SIGN["NV signs mission — id · filter · window · limits"]
  SIGN --> DIAL["NV dials agent over mTLS"]
  DIAL --> CAPA["Agent mission run — see agent internals diagram"]
  CAPA -->|"gzipped chunks"| ING["Chunk ingest — ack idempotent<br/>re-ack on reconnect"]
  ING --> DELTA["Parse chunk — incremental topology deltas"]
  DELTA --> SSE["SSE push — one merged growing graph"]
  SSE --> STOPU(["Operator STOP ALL or per-host stop"])
  STOPU --> FINISH["Chunks assembled → standard session<br/>pcapstore · per-host attribution"]
  CAPA -->|"NV lost 15s"| ORPH["Mission orphaned<br/>partial data per retention config"]
  PODC["Pod-netns capture"]

  class CAPA,ORPH impl
  class OP,STOPU ext
  class REG2,SEL,REASON,SIGN,DIAL,ING,DELTA,SSE,FINISH planned
  class PODC future
```

</details>

---

*Regenerate: SVGs via `docs/viz/build_svgs.py` (mermaid-cli), interactive HTML via
`docs/viz/build_html.py`. Both read `diagrams.json` — never edit the outputs directly.*
