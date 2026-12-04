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
netvisor_agent_nv_addr: "netvisor.k8s.local:30443"   # informational
netvisor_agent_nv_ip: "192.168.1.125"    # firewall allowlist for inbound
netvisor_agent_nv_csr_url: "https://netvisor.k8s.local:30443/api/capture/csr"
netvisor_agent_approved_ports: [443, 9090, 3000]
netvisor_agent_approved_interfaces: ["eth0", "ens3"]
netvisor_agent_listen_port: 7600         # from the approved-ports document
netvisor_agent_capture_chunk_seconds: 5
netvisor_agent_allow_unfiltered_capture: false
```

The platform CA cert (`netvisor_agent_ca_cert_content`) and NV's
mission-signing public key (`netvisor_agent_nv_signing_pub_content`) are
provided by the NV deployment (decision #10: CA external via config,
auto-generated if absent).
