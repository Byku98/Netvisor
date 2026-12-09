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

- `tasks/main.yml` — the role body
- `templates/agent.json.j2` — agent config
- `templates/allowlist.json.j2` — approved ports/interfaces manifest
- `templates/agent-cert-req.cnf.j2` — OpenSSL CSR config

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
