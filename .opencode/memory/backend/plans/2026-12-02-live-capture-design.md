# Live Capture agents — design spec (2026-12-02)

> Approved via grilling session 2026-12-02 (5 rounds, 22 questions, user answered all).
> Target: military/defense platform deployments — pcaps must never leave the enclave,
> active probing is forbidden. NetVisor deploys INSIDE the target cluster (see
> 2026-12-02 INFRA SESSION: live at http://192.168.1.125:30081, k3s single-node).
> Planned branches: `feat/capture-agent` → `feat/capture-mission-service` → `feat/capture-live-ui`.

## User story

Operator logs into NetVisor → opens the Capture page → sees every host with a
connected capture agent → per host, clicks the agent-reported interfaces and
listening ports (optionally adds src/dst IP constraints, or selects
"capture everything") → types a mandatory reason → starts the mission →
the topology graph assembles itself LIVE while chunks stream in from all
selected hosts → big STOP (own missions) or per-host stop → at completion the
mission becomes a standard NetVisor session, per-host chunks attributable for
audit. Everything clickable, nothing typed except the reason.

## Settled decisions (the 22)

| # | Decision |
|---|----------|
| 1 | Feature is **remote capture (B)** — trigger tcpdump-like capture on remote hosts from the UI. NOT active probing (A) and not metadata pull (C) |
| 2 | NetVisor runs **inside the same k8s cluster**, own namespace; agents run on VMs/bare-metal hosts (which may host the k8s/docker platform) |
| 3 | Only **pre-approved ports** are capturable; platform ships with deployment/monitoring ports already opened (Prometheus, Loki); the customer approves the port list per project before deployment |
| 4 | Permission = NetVisor UI login (JWT); every capture trigger is audited |
| 5 | **Pre-installed agents**, deployed by Ansible during platform deployment; agent↔NV traffic must be secured (mTLS) |
| 6 | A capture **becomes a normal pcap session** in the existing pipeline |
| 7 | Async job model; **live preview**: the graph refreshes while new pcap chunks arrive |
| 8 | No arbitrary targets — **only pre-registered agents**; multiple agents per mission, per-host filtering |
| 9 | Agents report **interfaces and open (listening) ports** so the UI is click-driven; "less typing, more clicking" |
| 10 | Trust: mTLS, per-host client certs issued by the platform CA at deploy time; **CA external via config variable, auto-generated if absent**; agent private keys never leave the host (CSR flow) |
| 11 | **NV dials agents** (NV is the only initiator). Agents are dumb listeners: no self-start, no autonomous behavior |
| 12 | Killswitch everywhere: NV triggers start/stop; **keepalive watchdog** during capture — 3 missed pings → agent stops capture, retains buffer, mission marked orphaned |
| 13 | Security package (all 7): (1) mTLS both directions, (2) **signed missions** — agent verifies NV's signature over claim+filters+window before executing, (3) keepalive watchdog, (4) agent-side hard caps (duration/bytes/concurrency), (5) allowlist enforcement in the agent (refuses filters touching non-approved ports/interfaces), (6) local killswitch (systemctl stop / panic file / UI stop), (7) append-only audit log on the agent + write to target host **syslog/journald** |
| 14 | No pre-booking/claim entity: the **mission record IS the claim** — mandatory reason, user auto-filled from JWT (never typed), hosts, filters, timestamps; dual audit (NV log + target host syslog) |
| 15 | Streaming: agent cuts the continuous capture into **chunks — default 5 s, per-deployment config variable**, 5 MB size cap (whichever first) — and **streams chunks to NV as they close**; NO pcaps stored on the hosts |
| 16 | Agent rolling buffer: default **2 MB**, **4 retries** per chunk, ack-then-delete; overflow drops oldest + audit event; covers only the reconnect window (watchdog stops capture after ~15 s lost NV anyway) |
| 17 | Capture level: **host interfaces only** (no pod-netns capture in v1); targets are VMs/bare-metal hosts |
| 18 | Missions: one mission spans **N hosts**; per-host BPF **auto-composed from clicked interfaces + approved ports (+ optional src/dst IP)**; per-host filters composed only from that agent's own capability sheet; "capture everything" = empty BPF |
| 19 | Live graph: every host's chunk deltas feed **one merged, growing graph** (SSE push); at completion → one standard session, per-host chunks attributable |
| 20 | Concurrency: up to **N parallel captures per agent** (default 2, configurable) — option (a) from grill; each has own filter, stream, buffer share |
| 21 | **Strict per-user ownership, no admin role**: users see/control only their own missions; STOP ALL = own missions; per-host stop available; accepted consequence: user going offline leaves the duration cap as the only backstop |
| 22 | Limits (per-deployment config): **max mission duration 15 min, max mission size 100 MB bundled pcap, retention infinite** (all configurable); chunks compressed on the wire (pcapng.gz) |

## Architecture

```
┌────────────────────────── k8s cluster (enclave) ──────────────────────────┐
│  ns: netvisor                          ns: <platform>                     │
│  ┌─────────────────────┐                                                 │
│  │ NetVisor pod        │  outbound mTLS (NV client cert)                 │
│  │  - mission service  │──────────────────────────┐                      │
│  │  - chunk ingest     │                          │                      │
│  │  - SSE live graph   │                          │                      │
│  └─────────────────────┘                          │                      │
└───────────────────────────────────────────────────│──────────────────────┘
                                                    │ (customer-approved
┌───────────────────── VM / bare-metal hosts ───────│─────────────────────┐
│  ┌──────────────────┐   inbound port, mgmt iface  ▼                      │
│  │ capture agent    │◄───────── mTLS ──────────── NV                     │
│  │ (static binary,  │   signed missions in,                              │
│  │ systemd,         │   pcapng.gz chunks +                               │
│  │ CAP_NET_RAW)     │   heartbeats out, ack-then-delete                  │
│  └──────────────────┘                                                    │
└───────────────────────────────────────────────────────────────────────────┘
```

### Agent (static binary, Go — no tcpdump dependency)
- Capture via AF_PACKET/libpcap; chunk rotation: `capture_chunk_seconds` (default 5) / 5 MB cap, whichever first; on-the-fly gzip
- Capability sheet (passive-only): interfaces, IPs, MTU (`/sys/class/net`); listening ports (`ss`/`/proc/net`) — **no code path generates traffic other than capture + its NV connection** (design invariant, the answer to "does this tool scan my network?" is literally *no*)
- Config (Ansible-templated): listen addr/port, NV addr, approved ports/interfaces manifest path, buffer size, retries, caps, CA path
- Runs as dedicated system user with `CAP_NET_RAW` + `CAP_NET_ADMIN` only; listening port bound to management interface; host firewall allows NV IP only; the inbound port is one line in the customer's approved-ports document

### Mission service (NetVisor backend)
- Agent registry: connected agents (cert CN = host identity), capability sheets, live/offline status
- Mission model: owner, reason, per-host tasks (filter BPF, interfaces), chunk-cadence override, state machine (running → completed / stopped / orphaned / failed)
- Signed missions: NV signs (mission id, agent, filter, window, limits) with its key; agents verify before executing
- Chunk ingest: ack-then-delete protocol; parse each chunk through the existing tshark/scapy engine; **incremental topology deltas**; final merge into a standard session (pcapstore, same schema, extra metadata: mission, reason, owner, hosts)
- Live push: SSE stream per mission → UI graph updates
- Limits: `capture_max_mission_duration` (15m), `capture_max_mission_bytes` (100 MB), `capture_retention_days` (0 = infinite), `capture_max_concurrent_per_agent` (2), `capture_chunk_seconds` (5)
- CA config: `capture_ca_cert` (+ key) external if provided, else generate at first boot; CSR endpoint issues per-host client certs to Ansible-deployed agents
- Audit: append-only table (who/when/hosts/filters/reason/mission id) + NV forwards nothing — agent writes its own syslog entry

## Branch plan

### Branch 1 — `feat/capture-agent`
New top-level `netvisor-agent/` (Go module): single static binary; capture, chunking, buffer/retry, mTLS client+server, mission signature verification, allowlist, watchdog, killswitch (panic file), capability sheet, audit→syslog; systemd unit + example Ansible role/task snippets; protocol contract doc (wire format) shared with the backend.
**Definition of done**: agent runs on a Linux VM, registers with NV over mTLS, executes a signed mission, streams gzipped chunks, dies cleanly on watchdog loss, refuses non-allowlisted filters. No NV-side changes required to demo against a test harness.

### Branch 2 — `feat/capture-mission-service`
Backend: agent registry + CSR endpoint, mission API (create/list/stop, per-deployment limits), signed mission issuance, chunk ingest + ack protocol, incremental parsing → topology deltas, SSE live stream, session finalization into existing pipeline, audit table, all `capture_*` config variables + CA auto-generate logic. API contract updated (`api-contract` knowledge file + schemas).

### Branch 3 — `feat/capture-live-ui`
Frontend: Capture page (hosts → interfaces/ports click-path, src/dst IP optional, "capture everything" toggle, mandatory reason, duration dropdown), missions list (own only), big STOP ALL + per-host stop, live mission view with merged growing graph over SSE, orphaned/failed states surfaced.

## Out of scope (v1)
Active probing of any kind; pod-netns capture; four-eyes claim approval (design allows a config flag later); arbitrary network targets; agent auto-update (Ansible re-deploys).

## Open items (not blocking phase 1)
- Wire-format details (message schemas, framing) — defined in Branch 1's protocol contract doc
- Where the Ansible role ultimately lives (platform repo vs. shipped from here as a reference role)
- Retention/pruning mechanics when `capture_retention_days > 0`
