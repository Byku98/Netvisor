# NetVisor Capture Agent

Branch 1 of the NetVisor live-capture feature (design spec:
`.opencode/memory/backend/plans/2026-12-02-live-capture-design.md`). A
single static Go binary that runs on target hosts (VMs/bare-metal inside
the enclave), listens for NetVisor (NV) connections and executes **signed,
allowlist-constrained packet captures**, streaming gzip pcap chunks back to
NV.

> **The answer to "does this tool scan my network?" is literally NO.**
>
> **No-active-probing invariant:** no code path in this agent generates
> network traffic other than (a) the capture itself — which only READS
> packets — and (b) the agent's own mTLS connection to NetVisor. The
> capability sheet is built by reading `/sys/class/net`,
> `/proc/net/{tcp,tcp6,udp,udp6}` and the kernel interface table. The agent
> never dials out (NV always initiates, decision #11), never scans, never
> probes, and never writes pcap data to disk.

## Trust model (short version; details in `docs/PROTOCOL.md`)

- **mTLS both directions** over TLS 1.3 only. NV dials the agent; the
  agent requires and verifies NV's client certificate issued by the
  platform CA. The agent's own cert (CN = host identity) is issued at
  deploy time via a CSR flow — **the host private key never leaves the
  host**.
- **Signed missions**: every mission is ed25519-signed by NV over the
  canonical mission payload (id, host, filter, window, limits). The agent
  pins NV's public key at deploy time and verifies BEFORE executing
  anything. Canonicalization is pinned byte-for-byte by a test
  (`internal/signature/signature_test.go`) so the NV side cannot drift.
- **Allowlist enforcement in the agent**: the agent refuses any mission
  touching non-approved ports or interfaces (manifest rendered by Ansible
  from the customer-approved port list, decision #3). Refusals are always
  explicit (error to NV + audit event).
- **Killswitches everywhere**: NV stop command, systemd stop (SIGTERM),
  keepalive watchdog (3 missed pings → agent stops itself, marks the
  mission orphaned, retains buffered chunks), and a local **panic file** —
  while `CAPTURE_DISABLED` exists at the configured path, the agent refuses
  to start any capture.
- **Dual audit**: append-only local JSONL audit log + write-through to the
  host syslog/journald for every mission accept/refuse/start/stop/drop/
  orphan.
- **Stdlib-only**: zero third-party dependencies (auditable by conservative
  administrators; this was an explicit project decision). Built with
  `CGO_ENABLED=0` — a fully static binary.

## Layout

```
netvisor-agent/
├── cmd/agent/            main; wiring + signal handling
├── internal/
│   ├── agent/            TLS listener, connection loop, mission runner
│   ├── allowlist/        approved ports/interfaces enforcement
│   ├── audit/            append-only JSONL + syslog write-through (Linux)
│   ├── buffer/           rolling delivery buffer (ack-then-delete, 4 retries)
│   ├── capability/       passive interface/port discovery (sysfs + /proc)
│   ├── capture/          structured filter + userspace matcher + cBPF
│   │                     compiler (pure) / AF_PACKET socket (linux-only)
│   ├── chunker/          gzip pcap chunking (time/size rotation)
│   ├── config/           flat JSON config + NV_AGENT_* env overrides
│   ├── protocol/         wire frames + message schemas (v1)
│   ├── signature/        ed25519 mission signatures over canonical JSON
│   └── watchdog/         keepalive watchdog (3 missed pings → orphan)
├── deploy/
│   ├── netvisor-agent.service   hardened systemd unit
│   └── ansible/                 reference Ansible role (CSR flow, etc.)
└── docs/PROTOCOL.md             THE wire-format contract (Branch 2 reads this)
```

## Build

The module is stdlib-only; any Go ≥ 1.21 works. Development happens on
Windows (pure-logic packages are cross-platform and fully tested there);
production targets are Linux.

```sh
# tests / vet (works on Windows)
go test ./...
go vet ./...

# native build
CGO_ENABLED=0 go build -o bin/netvisor-agent ./cmd/agent

# production targets (static binaries)
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -o bin/netvisor-agent-linux-amd64 ./cmd/agent
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -trimpath -o bin/netvisor-agent-linux-arm64 ./cmd/agent
```

Or `make build-linux-amd64 build-linux-arm64 test vet` from this directory.

### SBOM story

There are **no third-party modules**, so the SBOM is trivially small — it
is the Go standard library plus this module. The authoritative build
manifest comes from the binary itself:

```sh
go version -m bin/netvisor-agent-linux-amd64
```

This prints the module path, Go version and every module recorded at build
time (which is exactly one: this module). A reviewer can diff that output
against `go.mod` to confirm no dependencies were introduced.

## Configuration

Flat JSON file (Ansible-templatable; no YAML), `NV_AGENT_<FIELD>` env
overrides on top. Reference template: `deploy/ansible/templates/agent.json.j2`.

| Field | Default | Meaning |
|-------|---------|---------|
| `listen_addr` | `:7600` | TLS listener for NV (bind to the mgmt interface) |
| `ca_cert` | `/etc/netvisor-agent/ca.crt` | platform CA (verifies NV client certs) |
| `agent_cert` / `agent_key` | `/etc/netvisor-agent/agent.{crt,key}` | own identity, CN = host |
| `nv_client_cn` | `netvisor-mission-service` | required CN of NV's client cert |
| `nv_signing_pubkey` | `/etc/netvisor-agent/nv-signing.pub` | pinned NV ed25519 key (base64 or hex) |
| `allowlist_path` | `/etc/netvisor-agent/allowlist.json` | approved ports/interfaces manifest |
| `audit_log` | `/var/lib/netvisor-agent/audit.jsonl` | append-only audit log |
| `panic_file` | `/etc/netvisor-agent/CAPTURE_DISABLED` | operator emergency brake |
| `chunk_seconds` | `5` | chunk rotation by time |
| `chunk_max_bytes` | `5242880` | chunk rotation by compressed size |
| `snaplen` | `65535` | capture snap length |
| `buffer_bytes` | `5242880` | per-mission rolling buffer (5 MiB) |
| `max_retries` | `4` | delivery attempts per chunk before parking |
| `ack_timeout_ms` | `3000` | per-chunk ack wait |
| `orphan_buffer_seconds` | `300` | retention of orphaned buffers |
| `max_mission_seconds` | `900` | hard duration cap (15 min) |
| `max_mission_bytes` | `104857600` | hard size cap (100 MiB uncompressed pcap) |
| `max_concurrent_missions` | `2` | parallel missions per agent |
| `arm_timeout_seconds` | `60` | release-timeout base (two-phase start; mirror NV's `capture_arm_timeout_sec`) |
| `release_grace_seconds` | `30` | added to the base: a mission accepted but never released aborts after base + grace |
| `heartbeat_interval_seconds` | `5` | expected NV ping cadence |
| `missed_pings` | `3` | watchdog trip threshold (~15 s) |

Validation is strict (see `internal/config/config.go`) — invalid values are
rejected at startup, never silently clamped.

The agent requires `buffer_bytes >= chunk_max_bytes` so the rolling buffer
can hold a full-size chunk if delivery fails. Before upgrading a deployment
that still explicitly sets `buffer_bytes` to 2 MiB with the 5 MiB chunk cap,
update its JSON or environment configuration.

### Allowlist manifest

```json
{
  "approved_ports": [443, 9090],
  "approved_interfaces": ["eth0", "ens3"],
  "allow_unfiltered_capture": false
}
```

`allow_unfiltered_capture` (default **false**) is the only way a
`capture_all` mission may run. Keep it false wherever the approved-port
guarantee matters.

## Runtime behavior (what NV sees)

See `docs/PROTOCOL.md` for the complete v1 wire contract — message
schemas, canonical signature coverage, chunk framing, ack/retry semantics,
watchdog timing and refusal codes. Summary:

1. NV dials the agent (mTLS); the agent sends `hello` (identity, version,
   capability sheet: interfaces + listening ports, all collected passively).
2. NV offers a signed mission; the agent verifies signature, host identity,
   panic file, window/caps, concurrency slot, allowlist, then accepts or
   refuses (refusal = explicit error + audit).
3. During a mission the agent captures on the requested interfaces (AF_PACKET,
   optional compiled BPF attached + userspace matcher always applied; the
   agent's own mTLS listen port is always excluded), cuts gzipped pcap chunks
   (5 s / 5 MiB, whichever first) and streams them to NV;
   chunks are freed **only after NV acks** (ack-then-delete, 4 retries,
   5 MiB rolling buffer, overflow drops oldest + audit).
4. NV must ping at least every 5 s; 3 missed pings → the agent stops the
   capture itself, keeps buffered chunks, marks the mission orphaned.
5. Every transition is audited locally (JSONL) and to syslog/journald.

## Deviations from the design spec (both approved-and-documented)

1. **Classic pcap instead of pcapng** for chunks (`(.pcap.gz)`): the ingest
   engine reads both; a minimal pcapng writer is ~3x the code for unused
   features (per-interface records are pointless while all mission
   interfaces merge into one stream). Details: `docs/PROTOCOL.md` §7.
2. **Structured filter instead of BPF text**: missions carry a structured
   filter object (proto/ports/hosts) that the agent compiles to classic BPF
   and (always) applies in userspace. This makes allowlist enforcement
   sound by construction — parsing arbitrary BPF text for port constraints
   is unsound (negations, or-trees). Every capture additionally carries the
   agent's own self-traffic exclusion (`not (src port <listen_port> or dst
   port <listen_port>)`, keyed on the `listen_addr` port — default `:7600`),
   under explicit filters and `capture_all` alike, so the applied packet
   filter is never exactly what was typed: the agent never captures its own
   NetVisor transport (issues #18, #78). Details: `docs/PROTOCOL.md` §8.
3. **AF_PACKET direct instead of "libpcap"**: the spec says
   "AF_PACKET/libpcap"; linking libpcap would violate the stdlib-only
   decision, so the agent speaks AF_PACKET directly via `syscall`
   (SOCK_RAW, SO_ATTACH_FILTER, PACKET_MR_PROMISC). No third-party module
   (not even `golang.org/x/sys`) was needed.

## Testing

`go test ./...` covers, cross-platform (green on the Windows dev box):

- chunker: time/size rotation, gzip validity, pcap header correctness;
- allowlist: approved/refused ports, interfaces, any-port and capture_all;
- signature: happy path, tampered payload, wrong key, canonical determinism
  (byte-for-byte pinned canonical form);
- buffer: overflow drop-oldest + audit event, 4-retry park, ack-then-delete;
- watchdog: 3 missed pings trip;
- capability parsers: `/proc/net/tcp` and `/sys/class/net` text fixtures;
- config: defaults, file + env overrides, invalid values rejected;
- protocol framing: roundtrip of every message type; chunk payload layout;
- agent: mission refusal paths (bad signature, wrong host, panic file,
  non-approved filter/interface, limits, expired window).

Linux-specific code (AF_PACKET socket, syslog) compiles via
`GOOS=linux go build ./...` (cross-compiles from Windows; verified in CI
or by hand before release) and runs on the target hosts.
