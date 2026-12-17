# NetVisor capture agent — reference Ansible role

**Reference-quality starting point**, not a production role. Adapt to the
platform repo's conventions (see open item in the design spec: where the
role ultimately lives).

## What it does

1. Creates the dedicated `netvisor-agent` system user.
2. Copies the static binary (built by `make build-linux-amd64` / `arm64`).
3. Renders the config, allowlist manifest and panic-file path (templates).
4. Generates the host's TLS private key **on the host** (it NEVER leaves)
   and a CSR, submits the CSR to NetVisor, installs the returned cert.
5. Installs the systemd unit (full hardening set) and starts the service.
6. Opens the agent's inbound port in the host firewall **for the NV IP
   only** (one line in the customer's approved-ports document).

## Structure

- `requirements.yml` — pinned Ansible collection requirements
  (`community.crypto >= 2.0.0`; install with
  `ansible-galaxy collection install -r requirements.yml`)
- `tasks/main.yml` — the role body
- `files/netvisor-agent.service` — hardened systemd unit (copied to
  `/etc/systemd/system/netvisor-agent.service`)
- `templates/agent.json.j2` — agent config
- `templates/allowlist.json.j2` — approved ports/interfaces manifest
- `templates/agent-cert-req.cnf.j2` — OpenSSL CSR config (reference only;
  the `openssl_csr` module task does not consume it)

## Required variables (set per project/host group)

```yaml
netvisor_agent_version: "1.0.0"          # or point at a built artifact path
netvisor_agent_binary_src: files/netvisor-agent-linux-amd64
netvisor_agent_nv_addr: "netvisor.example.com:30081"   # informational
netvisor_agent_nv_ip: "192.0.2.10"        # firewall allowlist for inbound
netvisor_agent_nv_csr_url: "http://netvisor.example.com:30081/api/agents/csr"
netvisor_agent_approved_ports: [443, 9090, 3000]
netvisor_agent_approved_interfaces: ["eth0", "ens3"]
netvisor_agent_listen_port: 7600         # from the approved-ports document
netvisor_agent_capture_chunk_seconds: 5
netvisor_agent_allow_unfiltered_capture: false
netvisor_agent_deploy_token: "CHANGE_ME" # Bearer token for CSR enrollment —
                                         # must equal the NV's
                                         # NETVISOR_CAPTURE_DEPLOY_TOKEN
# netvisor_agent_nv_csr_ca_path: /etc/netvisor-agent/ca.crt  # set ONLY when
                                         # nv_csr_url is https (TLS validation)
```

The platform CA cert (`netvisor_agent_ca_cert_content`) and NV's
mission-signing public key (`netvisor_agent_nv_signing_pub_content`) are
provided by the NV deployment (decision #10: CA external via config,
auto-generated if absent).

### Capture CA material is created on FIRST USE — not at NV boot

NV auto-generates the capture CA lazily, on first use: the first CSR
enrollment (`POST /api/agents/csr`) or the first dial/probe to an agent
creates it (`capture_ca.py`, `get_capture_ca()`); nothing at NV boot
creates it. On a fresh NV install with zero agents, `data/capture-ca/`
is empty. What lands there, and when:

- `capture-ca.crt` + `capture-ca.key` — created on the first CSR
  enrollment or the first dial/probe. The CA key stays on NV; the role
  needs `capture-ca.crt` only, passed as `netvisor_agent_ca_cert_content`
  (installed as `/etc/netvisor-agent/ca.crt`).
- `nv_signing.pub` — written next to them on the first mission dispatch
  (first use of NV's Ed25519 mission-signing key). Passed as
  `netvisor_agent_nv_signing_pub_content` (installed as
  `/etc/netvisor-agent/nv-signing.pub`).

So fetch BOTH files from the NV deployment only AFTER the first
enrollment/dial has happened — e.g. enroll one agent first, then run
this role for the rest of the fleet. If NV is configured with an
external CA (`NETVISOR_CAPTURE_CA_CERT` / `NETVISOR_CAPTURE_CA_KEY`),
use that cert instead of the auto-generated one; `nv_signing.pub` is
still written under `data/capture-ca/`.

### External-CA mode pauses enrollment mid-play (issue #36)

When NV runs with `NETVISOR_CAPTURE_CA_MODE=external`, the CSR endpoint
NEVER issues: the "Submit CSR to NetVisor and fetch signed host cert"
task answers **202** (`{"pending": true, ...}`), which is NOT in
`status_code: [200, 201]`, so the play fails loudly at exactly that
step — the operator intervention point. The operator signs the queued
CSR with their own PKI (retrieved via
`GET /api/capture/agents/pending-csrs`) and submits it back via
`PUT /api/capture/agents/{cn}/certificate`; **re-run the play
afterwards** — the CSR file (`/etc/netvisor-agent/agent.csr`) is only
generated when absent, so the re-run submits the identical CSR and this
time receives the operator-signed certificate (200). Full operator
flow + rotation/revocation: `docs/CAPTURE_PKI.md` in the NetVisor repo.

⚠️ **Enrollment auth + URL (fix 2026-12-09):** the CSR endpoint is
`POST /api/agents/csr` on the NV service port (k8s NodePort in the
reference deployment, e.g. `http://<node>:30081/api/agents/csr`) and
REQUIRES a Bearer token equal to NV's `NETVISOR_CAPTURE_DEPLOY_TOKEN`
(403 without it; the endpoint is disabled entirely when that token is
unset on the NV side). `tasks/main.yml` sends the header from
`netvisor_agent_deploy_token` (task is `no_log` — the token never
reaches ansible output on failure); keep the token out of git — pass it
via ansible-vault or `--extra-vars`. The request body also registers the
agent's listen endpoint (`listen_addr` = the host's `ansible_host` IP,
`listen_port` = `netvisor_agent_listen_port`) — NV needs it to dial the
agent for missions and the liveness probe.
