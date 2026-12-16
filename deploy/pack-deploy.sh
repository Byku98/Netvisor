#!/usr/bin/env bash
# Pack k8s manifests + the NetVisor image (+ the capture agent) into a zip
# and scp it to the minipc's transfer dir, ready to hop to a k8s cluster in
# ANOTHER environment. This is deployment stage 3 - the stage map lives in
# .opencode/knowledge/workflows/deployment-stages.md.
#
# NOT the stage-2 flow: push-dev-image.sh builds + local-imports the image
# into OUR lab k3s. This script only SNAPSHOTS whatever tbyczek/netvisor:latest
# currently sits on the dev box (no rebuild) plus the manifests and agent bits.
#
# Run from anywhere on the dev box (git-bash on Windows or any POSIX shell;
# the script cds to the repo root itself). The pack always carries a
# README.md written for the receiving side.
#
# Secrets: 10-secret.yaml is rendered with the LIVE values of the lab
# cluster's netvisor-secrets (pulled over ssh). Values are never printed;
# the pack lives in deploy/_pack/ (git-ignored). Lab values are POC-only.
set -euo pipefail

IMAGE="tbyczek/netvisor:latest"
IMAGE_TARBALL="netvisor-image-latest.tar.gz"
PACK_ROOT="deploy/_pack"
PACK_DIR="${PACK_ROOT}/pack"
K8S_DIR="deploy/kubernetes"
SECRET_NS="netvisor"
SECRET_NAME="netvisor-secrets"

MINIPC_HOST="${MINIPC_HOST:-192.168.1.125}"
MINIPC_USER="${MINIPC_USER:-}"
# The minipc is the transfer HOP; its per-user transfer dir is where the zip
# waits before moving on to the foreign cluster. History there is KEPT -
# never delete remote zips.
MINIPC_TRANSFER_DIR="${MINIPC_TRANSFER_DIR:-/home/${MINIPC_USER}/transfer}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

STEP=0
step() { STEP=$((STEP + 1)); printf '\n[%d] %s\n' "${STEP}" "$1"; }
fail() { echo "ERROR: $*" >&2; exit 1; }

usage() {
  cat >&2 <<'EOF'
Usage: MINIPC_USER=<user> [MINIPC_HOST=<host>] ./deploy/pack-deploy.sh <scope> [--no-send]

  scope:
    yamls     deploy/kubernetes/*.yaml - 10-secret.yaml rendered with the
              lab's LIVE values (DEV-FLOW.md intentionally NOT included)
    image     docker save of tbyczek/netvisor:latest (snapshot, no rebuild)
    netvisor  yamls + image
    agent     ansible agent role + freshly built linux-amd64 agent binary
    all       everything above

  --no-send   build the pack but skip the scp transfer (testing)

  MINIPC_HOST defaults to 192.168.1.125.
EOF
}

SCOPE=""
NO_SEND=0
for arg in "$@"; do
  case "${arg}" in
    --no-send) NO_SEND=1 ;;
    -*) usage; echo; fail "unknown option: ${arg}" ;;
    *)
      if [ -n "${SCOPE}" ]; then usage; echo; fail "scope given twice: '${SCOPE}' and '${arg}'"; fi
      SCOPE="${arg}"
      ;;
  esac
done
[ -n "${SCOPE}" ] || { usage; echo; fail "missing <scope> argument"; }

WANT_YAMLS=0; WANT_IMAGE=0; WANT_AGENT=0
case "${SCOPE}" in
  yamls)    WANT_YAMLS=1 ;;
  image)    WANT_IMAGE=1 ;;
  netvisor) WANT_YAMLS=1; WANT_IMAGE=1 ;;
  agent)    WANT_AGENT=1 ;;
  all)      WANT_YAMLS=1; WANT_IMAGE=1; WANT_AGENT=1 ;;
  *) usage; echo; fail "unknown scope: '${SCOPE}' (see usage above)" ;;
esac

if [ -z "${MINIPC_USER}" ]; then
  echo "ERROR: MINIPC_USER is not set (ssh user on the minipc - the pack" >&2
  echo "       pulls the lab secrets from there and ships the zip onward)." >&2
  echo "Usage: MINIPC_USER=<user> [MINIPC_HOST=<host>] $0 <scope> [--no-send]" >&2
  exit 2
fi

# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------

# Pull one key of the lab Secret over ssh and base64-decode it. The value is
# captured into the caller's variable and NEVER printed - summaries only
# report set/empty.
fetch_secret_value() {
  local key="$1" raw decoded
  # stderr is NOT suppressed: ssh/kubectl failures should be visible. The
  # value itself arrives on stdout and is captured here.
  raw="$(ssh "${MINIPC_USER}@${MINIPC_HOST}" \
    "sudo k3s kubectl -n ${SECRET_NS} get secret ${SECRET_NAME} -o jsonpath='{.data.${key}}'" \
  )" || fail "could not read ${SECRET_NAME}/${key} from ${MINIPC_USER}@${MINIPC_HOST} (ssh or kubectl failed)."
  raw="$(printf '%s' "${raw}" | tr -d '[:space:]')"
  [ -n "${raw}" ] || return 0
  decoded="$(printf '%s' "${raw}" | base64 -d 2>/dev/null)" \
    || fail "secret ${SECRET_NAME}/${key} is not valid base64 - aborting rather than packing garbage."
  printf '%s' "${decoded}"
}

require_secret() { # $1 = value, $2 = key name
  [ -n "$1" ] || fail "secret ${SECRET_NAME}/${2} is missing or EMPTY on the lab cluster - it is required for the pack. Fix the lab Secret and re-run."
}

# Single-quoted YAML scalar: the only character needing escaping is the quote.
# (Line breaks are rejected earlier by assert_single_line, where fail() can
# still abort the whole script - a failure inside a $() here could not.)
yaml_sq() {
  local s="$1"
  s=${s//\'/\'\'}
  printf '%s' "${s}"
}

# Secrets are single-line tokens; refuse anything else before rendering.
assert_single_line() { # $1 = value, $2 = key name
  case "$1" in
    *$'\n'*|*$'\r'*) fail "secret ${SECRET_NAME}/${2} contains a line break - refusing to render it into YAML." ;;
  esac
}

# Render the pack's 10-secret.yaml: same shape as the repo placeholder, but
# with the lab's LIVE values. Header marks them as POC-lab values.
render_secret_manifest() {
  local out="$1"
  {
    cat <<EOF
# NetVisor - application secrets (RENDERED by deploy/pack-deploy.sh).
#
# SOURCE OF THESE VALUES: the live POC lab cluster (Secret ${SECRET_NAME},
# pulled over ssh at pack time). They are the POC lab's live values - fine
# for an INTERNAL POC deployment, NEVER for a real customer. Replace every
# value at will; if one ever leaks, rotate it. This file lives in
# ${PACK_ROOT}/ (git-ignored) - never commit the rendered values into git.
apiVersion: v1
kind: Secret
metadata:
  name: ${SECRET_NAME}
  namespace: ${SECRET_NS}
# stringData -> plain-text keys, base64-encoded on apply.
type: Opaque
stringData:
  # Required - signs auth cookies/JWTs.
  NETVISOR_JWT_SECRET: '$(yaml_sq "${JWT_SECRET}")'
  # Required for live capture - agents send it as the Bearer token on
  # POST /api/agents/csr (the endpoint is disabled when it is unset).
  NETVISOR_CAPTURE_DEPLOY_TOKEN: '$(yaml_sq "${DEPLOY_TOKEN}")'
EOF
    if [ -n "${ENCRYPTION_KEY}" ]; then
      printf '\n  # Optional - Fernet KEK (personal AI keys + capture PKI at rest).\n  NETVISOR_ENCRYPTION_KEY: %s\n' "'$(yaml_sq "${ENCRYPTION_KEY}")'"
    fi
    if [ -n "${GOOGLE_CLIENT_ID}" ]; then
      printf '\n  # Optional - enables the Google sign-in button.\n  NETVISOR_GOOGLE_CLIENT_ID: %s\n' "'$(yaml_sq "${GOOGLE_CLIENT_ID}")'"
    fi
    if [ -z "${ENCRYPTION_KEY}" ] || [ -z "${GOOGLE_CLIENT_ID}" ]; then
      printf '\n'
      if [ -z "${ENCRYPTION_KEY}" ]; then
        printf '  # NETVISOR_ENCRYPTION_KEY was EMPTY on the source cluster - not rendered.\n'
      fi
      if [ -z "${GOOGLE_CLIENT_ID}" ]; then
        printf '  # NETVISOR_GOOGLE_CLIENT_ID was EMPTY on the source cluster - not rendered.\n'
      fi
      printf '  # The Deployment references these optional keys via secretKeyRef - if you\n'
      printf '  # leave one out of the Secret, also comment the matching env entry out of\n'
      printf '  # 30-deployment.yaml, or the pod will not start.\n'
    fi
  } > "${out}"
}

# ---------------------------------------------------------------------------
# Staging helpers
# ---------------------------------------------------------------------------

stage_yamls() {
  mkdir -p "${PACK_DIR}/kubernetes"
  # The *.yaml glob keeps DEV-FLOW.md out by construction: it documents THIS
  # lab's local-import flow, meaningless on a foreign cluster.
  for f in "${K8S_DIR}"/*.yaml; do
    cp "${f}" "${PACK_DIR}/kubernetes/"
  done
  # The placeholder Secret is REPLACED by the rendered one (real values).
  render_secret_manifest "${PACK_DIR}/kubernetes/10-secret.yaml"
}

stage_image() {
  if ! docker image inspect "${IMAGE}" >/dev/null 2>&1; then
    echo "ERROR: image ${IMAGE} not found on this dev box." >&2
    echo "       The pack snapshots the image under test - it is NOT rebuilt here." >&2
    echo "       Run the stage-2 flow first: MINIPC_USER=<user> ./deploy/push-dev-image.sh" >&2
    exit 1
  fi
  echo "    docker save ${IMAGE} | gzip -> ${IMAGE_TARBALL}"
  docker save "${IMAGE}" | gzip > "${PACK_DIR}/${IMAGE_TARBALL}"
  # Config digest - the stable identity of the packed image (the tag is
  # always 'latest', the digest is what actually identifies the bytes).
  IMAGE_DIGEST="$(docker image inspect -f '{{.Id}}' "${IMAGE}")"
}

stage_agent() {
  if ! command -v go >/dev/null 2>&1; then
    fail "go is not on PATH - needed to build the linux-amd64 agent binary."
  fi
  if command -v make >/dev/null 2>&1; then
    make -C netvisor-agent build-linux-amd64
  else
    # make is not part of git-bash on Windows: fall back to the exact go
    # build line of the Makefile's build-linux-amd64 target.
    echo "    make not found - running the build-linux-amd64 target's go build line directly"
    (
      cd netvisor-agent
      VERSION="$(git describe --tags --always --dirty 2>/dev/null || echo dev)"
      CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath \
        -ldflags "-s -w -X main.version=${VERSION}" \
        -o bin/netvisor-agent-linux-amd64 ./cmd/agent
    )
  fi
  [ -f netvisor-agent/bin/netvisor-agent-linux-amd64 ] \
    || fail "agent binary netvisor-agent/bin/netvisor-agent-linux-amd64 was not produced by the build."
  mkdir -p "${PACK_DIR}/agent"
  cp netvisor-agent/bin/netvisor-agent-linux-amd64 "${PACK_DIR}/agent/"
  cp -r netvisor-agent/deploy/ansible "${PACK_DIR}/agent/ansible"
}

# ---------------------------------------------------------------------------
# Pack README (for the AI/engineer on the receiving side - compact, factual)
# ---------------------------------------------------------------------------

write_pack_readme() {
  local out="${PACK_DIR}/README.md"
  {
    cat <<EOF
# NetVisor deploy pack - ${SCOPE}

For the engineer or AI unpacking this on the receiving side. NetVisor is a
network topology visualization app (PCAP upload + live capture via agents).
This pack was produced by deploy/pack-deploy.sh (stage 3 of the deployment
pipeline) on the NetVisor dev box.

## Pack metadata

- pack id:        ${PACK_ID}
- generated:      ${STAMP_UTC_HUMAN}
- scope:          ${SCOPE}
- source git SHA: ${GIT_SHA} (dev box HEAD at pack time - may be ahead of any release tag)
EOF
    if [ -n "${IMAGE_DIGEST:-}" ]; then
      printf -- '- image digest:   %s (config digest of %s)\n' "${IMAGE_DIGEST}" "${IMAGE}"
    fi
    cat <<'EOF'

## What is inside
EOF
    if [ "${WANT_YAMLS}" -eq 1 ]; then
      cat <<'EOF'
- kubernetes/ - the install manifests. Apply in filename order 00 -> 50
  (00-namespace, 10-secret, 20-pvc, 30-deployment, 40-service, 50-ingress).
  10-secret.yaml is NOT a placeholder: it is rendered with the source
  cluster's live values (see Secrets). 50-ingress.yaml is optional.
- The Deployment is a single all-in-one pod: FastAPI backend + built React
  dist (UI and API same-origin on container port 8000) + tshark for packet
  dissection (pure-Python scapy fallback). SQLite lives on the PVC.
  replicas: 1 is a HARD CAP (SQLite single writer, Recreate strategy) -
  do not scale it.
- DEV-FLOW.md is deliberately NOT in this pack: it documents the SOURCE
  cluster's local image-import flow, which does not apply here.
EOF
    fi
    if [ "${WANT_IMAGE}" -eq 1 ]; then
      cat <<'EOF'
- netvisor-image-latest.tar.gz - `docker load` artifact of the all-in-one
  image (backend + built frontend + tshark). The tag is always `latest`;
  the pack metadata above carries the digest that identifies the bytes.
EOF
    fi
    if [ "${WANT_AGENT}" -eq 1 ]; then
      cat <<'EOF'
- agent/netvisor-agent-linux-amd64 - static Go capture-agent binary
  (linux, amd64 ONLY; zero third-party deps, needs nothing installed).
- agent/ansible/ - a REFERENCE ansible role that installs/configures/
  enrolls the agent. Your environment has its OWN ansible + helm
  conventions - treat the role as a reference to ADAPT (inventory, vars,
  paths), not a copy to run. The role expects the binary in its files/
  dir (netvisor_agent_binary_src: files/netvisor-agent-linux-amd64).
EOF
    fi
    cat <<'EOF'

## Adapt to your environment (before applying anything)
EOF
    if [ "${WANT_YAMLS}" -eq 1 ] && [ "${WANT_IMAGE}" -eq 0 ]; then
      cat <<EOF
- Image availability: the manifests pin ${IMAGE} — this pack carries NO
  image tarball, so make that image available yourself (your registry or
  your own build) and update the image reference in 30-deployment.yaml
  to match.
EOF
    elif [ "${WANT_YAMLS}" -eq 1 ] || [ "${WANT_IMAGE}" -eq 1 ]; then
      cat <<EOF
- Image availability: after \`docker load\`, retag the image to YOUR registry
  and push from there (or import the tarball onto the target nodes), and
  update the image reference in 30-deployment.yaml to match - the manifests
  pin ${IMAGE}.
EOF
    fi
    if [ "${WANT_YAMLS}" -eq 1 ]; then
      cat <<'EOF'
- 20-pvc.yaml: set storageClassName to your cluster's class (commented
  out = cluster default).
- 40-service.yaml: NodePort 30081 is the SOURCE cluster's choice - change
  it or drop the nodePort line to let the cluster auto-allocate.
- 50-ingress.yaml: replace netvisor.example.com and the nginx
  ingressClassName; optional - skip if you expose the NodePort instead.
EOF
    fi
    if [ "${WANT_AGENT}" -eq 1 ]; then
      cat <<'EOF'
- Agent role vars: set netvisor_agent_nv_ip to YOUR NV node IP (it feeds
  the agent firewall allowlist) and netvisor_agent_nv_csr_url to the NV
  URL the agents can actually reach. Keep the deploy token out of git -
  pass it via ansible-vault or --extra-vars.
EOF
    fi
    if [ "${WANT_YAMLS}" -eq 1 ]; then
      cat <<'EOF'

## Secrets (kubernetes/10-secret.yaml)
- Values rendered from the SOURCE cluster's live netvisor-secrets at pack
  time: fine for an INTERNAL POC, NEVER for a real customer. Replace at
  will; rotate anything that leaks; never commit rendered values.
- Required: NETVISOR_JWT_SECRET (JWT/cookie signing),
  NETVISOR_CAPTURE_DEPLOY_TOKEN (agent CSR enrollment Bearer).
- Optional (rendered only when non-empty at pack time):
  NETVISOR_ENCRYPTION_KEY (Fernet KEK for stored personal AI keys and the
  capture PKI at rest), NETVISOR_GOOGLE_CLIENT_ID (Google sign-in button).
  The Deployment references these keys via secretKeyRef - a key you drop
  from the Secret must ALSO be commented out of 30-deployment.yaml env,
  or the pod will not start (CreateContainerConfigError).
EOF
    fi
    if [ "${WANT_AGENT}" -eq 1 ]; then
      cat <<'EOF'

## Capture agent: PKI, enrollment, connection direction
- NetVisor AUTO-GENERATES the capture CA + mission-signing key on first
  boot, under data/capture-ca/ on the netvisor-capture-ca PVC. Nothing to
  pre-create.
- AFTER the NV pod has booted once, take capture-ca.crt and nv_signing.pub
  from that directory and feed them to the agent role
  (netvisor_agent_ca_cert_content / netvisor_agent_nv_signing_pub_content).
  The role installs the CA as /etc/netvisor-agent/ca.crt and pins the
  signing public key; the agent's own private key is generated ON the
  agent host and never leaves it.
- Enrollment: the agent POSTs its CSR to /api/agents/csr with
  `Authorization: Bearer <NETVISOR_CAPTURE_DEPLOY_TOKEN>`; the CSR CN must
  equal inventory_hostname. The endpoint is disabled when the token is
  unset on the NV side.
- Connection direction: NetVisor DIALS the agent on the agent's listen
  port (default 7600). Open inbound on agent hosts for the NV node IP
  ONLY - agents never dial out to NetVisor.
EOF
    fi
    if [ "${WANT_YAMLS}" -eq 1 ] || [ "${WANT_AGENT}" -eq 1 ]; then
      cat <<'EOF'

## Approve an agent for capture (required before any mission)

`CaptureAgent.approved_manifest` is what mission validation checks - a
fresh agent without it fails every mission with "agent ... has no
approved manifest". Approve via the API (UI affordance pending):

    curl -X PUT https://<your-nv>/api/capture/agents/<AGENT_CN>/manifest \
      -H "Cookie: access_token=<JWT from an authenticated session>" \
      -H "Content-Type: application/json" \
      -d '{"approved_ports": [443, 9090], "approved_interfaces": ["eth0"]}'

- `approved_ports` are JSON integers (1-65535, sorted/deduped on store);
  membership is checked against the mission filter's ports.
- `allow_unfiltered_capture` is NEVER grantable via the API - the key is
  rejected; unfiltered missions require a hand-edited manifest.
- Full-upsert semantics: a re-approval replaces the whole manifest.
- Every approval writes a `manifest_approved` audit row with the
  approver's identity.
EOF
    fi
    if [ "${WANT_IMAGE}" -eq 1 ]; then
      cat <<'EOF'

## v1.16.3 release notes (check the packed image version below)

This pack snapshots the locally available `latest` image without rebuilding
it. These notes apply only if `/api/config` reports version `1.16.3` after
deployment. Check the image before using it as a v1.16.3 release pack.

**VERSION COUPLING - READ FIRST: this NV build does NOT change the
agent binary (identical to v1.16.2 agents). Agents from a v1.16.2 or
newer pack pair fine with this build. Agents older than v1.16.2 must
still be upgraded together with NV - the arm -> release mission flow
requires matching versions; an old agent paired with new NV (or the
reverse) will NOT complete missions.**

Patch fixes since v1.16.0:
- Session deletion requires ownership; session API requests send credentials.
- Heartbeat ticks no longer interrupt frames still being received by NetVisor.
- Agent default and Ansible buffers now hold a full 5 MiB capture chunk;
  an explicitly smaller buffer must be raised before upgrading the agent.
- v1.16.3: test/CI infrastructure only (packet-engine parity gate, test
  runtime audit) - no application or agent behavior changes.

New since v1.15.0 (your deployment reported the underlying failures on
2026-12-10; all validated and fixed through the two-axis review gate):
- Two-phase synchronized start: a multi-host mission ARMS first (every
  selected agent accepts and prepares), then NetVisor releases all of
  them at once - hosts start capturing together instead of staggered
  by dial/backoff. Partial arm: the armed hosts release and stragglers
  fail with a distinct "did not arm within {N}s" detail.
- Pre-flight at mission create: every task's agent must be online,
  else the API returns a per-host reason list (the UI renders it).
- N-host caps: max 10 hosts per mission (configurable); per-host byte
  budget is now mission-aware (min(100 MB, 300 MB / hosts)).
- Streaming finalize: mission finalize no longer loads the merged pcap
  + full packet list into RAM (the 11-host OOM root cause) - large
  missions finalize in flat memory.
- Agent self-traffic exclusion: the agent never captures its own NV
  transport (this killed the chunk-volume feedback loop you observed).
- Agents in status "unknown" join the probe sweep: a freshly installed
  agent flips online within one sweep automatically.
- Manifest approval API (see the Approve section above) - your agents
  must be approved before missions.

Cluster acceptance tests: see the "Cluster acceptance tests" section
below (in yamls/netvisor/all packs).
EOF
    fi
    if [ "${WANT_YAMLS}" -eq 1 ]; then
      cat <<'EOF'

## Cluster acceptance tests (run after deploy)
1. Version identity: `GET /api/config` must report the intended image version
   (`1.16.3` for this patch). The image tag is mutable; do not trust `latest`.
2. Health: `GET /health` -> {"status":"ok"}; pod Running, no restarts
   after 5 minutes.
3. Logs reach the platform: `kubectl logs` (or `docker logs`) shows
   netvisor.* application lines, not just uvicorn.
4. Auth: register/login; `GET /api/users/me/sessions` -> 200.
5. Upload + graph: upload a small pcap -> topology renders.
6. Agent enrollment: run the adapted role for ONE canary host; the agent
   appears in `GET /api/capture/agents` (status online after its first
   connection or probe sweep).
7. Manifest approval: PUT the manifest for the canary (see above);
   verify `approved_manifest` appears in the agents list.
8. THE regression test - multi-host synchronized mission: create ONE
   mission selecting 3+ hosts with a port filter; the mission should
   ARM (tasks "starting") and then RELEASE, with hosts starting capture
   within ~1 second of each other. Within ~45s ALL tasks must be
   `running` (the pre-v1.16.0 failure was: 1 of 11, the rest stranded).
   Stop it; the mission must finalize into a browsable session.
9. Re-deploy the AGENT binaries from this pack together with the NV
   upgrade (version coupling - old agents cannot complete missions
   against the new NV flow).
EOF
    fi
    if [ "${WANT_AGENT}" -eq 1 ]; then
      cat <<'EOF'

## Worked example: deploying 3 agents with the reference role

The reference role is self-contained — you write only the glue files.
Example: three hosts `web01` (10.0.0.11), `db01` (10.0.0.12), `app01`
(10.0.0.13), NV reachable at 10.0.0.5:30081.

### Directory layout

    netvisor-agents-deploy/
    ├── inventory.ini
    ├── site.yml
    ├── group_vars/
    │   └── netvisor_agents.yml
    ├── files/
    │   ├── netvisor-agent-linux-amd64      <- from this pack (agent/)
    │   ├── ca.crt                          <- from NV after first boot (see below)
    │   └── nv-signing.pub                  <- from NV after first boot (see below)
    └── roles/
        └── netvisor_agent/                 <- copy of agent/ansible/ from this pack

### inventory.ini

    [netvisor_agents]
    web01 ansible_host=10.0.0.11
    db01  ansible_host=10.0.0.12
    app01 ansible_host=10.0.0.13

    [netvisor_agents:vars]
    ansible_user=root
    ansible_ssh_private_key_file=~/.ssh/id_ed25519

`ansible_host` matters beyond SSH: the role registers it with NetVisor as
the agent's `listen_addr` (how NV knows where to dial). The inventory
hostname (`web01`...) becomes the agent's cert CN - the name shown in the
NetVisor UI.

### group_vars/netvisor_agents.yml

    ---
    netvisor_agent_nv_addr: "10.0.0.5:30081"
    netvisor_agent_nv_ip: "10.0.0.5"
    netvisor_agent_nv_csr_url: "http://10.0.0.5:30081/api/agents/csr"
    # ONLY if the CSR URL is https: netvisor_agent_nv_csr_ca_path: files/ca.crt

    netvisor_agent_deploy_token: "CHANGE_ME"   # vault / --extra-vars, never git

    netvisor_agent_binary_src: files/netvisor-agent-linux-amd64
    netvisor_agent_ca_cert_content: "{{ lookup('file', playbook_dir + '/files/ca.crt') }}"
    netvisor_agent_nv_signing_pub_content: "{{ lookup('file', playbook_dir + '/files/nv-signing.pub') }}"

    netvisor_agent_listen_port: 7600
    netvisor_agent_approved_ports: [443, 9090, 3000]
    netvisor_agent_approved_interfaces: ["eth0"]
    netvisor_agent_allow_unfiltered_capture: false
    netvisor_agent_capture_chunk_seconds: 5

### site.yml

    ---
    - name: Deploy NetVisor capture agents
      hosts: netvisor_agents
      become: true
      roles:
        - role: netvisor_agent

### Run

    ansible-playbook -i inventory.ini site.yml \
      --extra-vars "netvisor_agent_deploy_token=<the real token>"

### Where ca.crt and nv-signing.pub come from

NetVisor auto-generates its capture CA on first use (first enrollment or
first dial) - NOT at boot. After the NV pod has booted and at least one
agent enrolled (or one probe/dial ran):

    kubectl -n netvisor exec deploy/netvisor -- \
      cat /app/data/capture-ca/capture-ca.crt > files/ca.crt
    kubectl -n netvisor exec deploy/netvisor -- \
      cat /app/data/capture-ca/nv_signing.pub > files/nv-signing.pub

(Adapt to your NV deployment; the files live on the capture-ca PVC at
/app/data/capture-ca/.)

### What the role does on each host (no edits needed)

- creates the `netvisor-agent` system user + /etc/netvisor-agent +
  /var/lib/netvisor-agent;
- installs the binary from files/;
- installs the CA + NV signing pubkey you provided;
- generates the host's TLS private key LOCALLY (it never leaves the
  machine), builds a CSR with CN = inventory_hostname (+ SAN), reads it
  back on the host (slurp + become) and POSTs it to /api/agents/csr with
  the Bearer deploy token - also registering listen_addr (the
  ansible_host IP) + listen_port so NV can dial the agent;
- renders agent.json (listen_addr ":7600", chunk_seconds 5,
  max_mission_seconds 900, max_mission_bytes 100 MB, max_concurrent
  2) and allowlist.json from your approved ports/interfaces;
- installs the hardened systemd unit and starts the service;
- opens inbound on the listen port for the NV IP ONLY (nftables), drops
  everything else.

### Per-host differences

Give a host extra vars in the inventory (e.g. a database host with its
own ports):

    db01  ansible_host=10.0.0.12 approved_ports_extra="[5432]"

and in group_vars:

    netvisor_agent_approved_ports: "{{ [443, 9090, 3000] + (approved_ports_extra | default([])) }}"

### After enrollment: approve the agents for capture

Missions fail with "agent ... has no approved manifest" until each agent
is approved (see the Approve section above) - UI affordance pending, use
the API.
EOF
    fi
    cat <<'EOF'

## Generated by
deploy/pack-deploy.sh on the NetVisor dev box. Stage map:
.opencode/knowledge/workflows/deployment-stages.md (in the source repo).
EOF
  } > "${out}"
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

STAMP_UTC="$(date -u +%Y-%m-%d-%H%M)"
STAMP_UTC_HUMAN="$(date -u '+%Y-%m-%d %H:%M UTC')"
GIT_SHA="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
ZIP_NAME="netvisor-deploy-pack-${SCOPE}-${STAMP_UTC}.zip"
PACK_ID="${ZIP_NAME%.zip}"
ZIP_PATH="${PACK_ROOT}/${ZIP_NAME}"

step "Preparing ${PACK_ROOT} (wiped fresh on every run; a previous pack zip is removed with it - only the newest is ever kept locally)"
rm -rf "${PACK_ROOT}"
mkdir -p "${PACK_DIR}"

JWT_SECRET=""; DEPLOY_TOKEN=""; ENCRYPTION_KEY=""; GOOGLE_CLIENT_ID=""
if [ "${WANT_YAMLS}" -eq 1 ]; then
  step "Pulling live secret values from ${MINIPC_USER}@${MINIPC_HOST} (values masked - names only in all output)"
  JWT_SECRET="$(fetch_secret_value NETVISOR_JWT_SECRET)"
  require_secret "${JWT_SECRET}" NETVISOR_JWT_SECRET
  assert_single_line "${JWT_SECRET}" NETVISOR_JWT_SECRET
  DEPLOY_TOKEN="$(fetch_secret_value NETVISOR_CAPTURE_DEPLOY_TOKEN)"
  require_secret "${DEPLOY_TOKEN}" NETVISOR_CAPTURE_DEPLOY_TOKEN
  assert_single_line "${DEPLOY_TOKEN}" NETVISOR_CAPTURE_DEPLOY_TOKEN
  ENCRYPTION_KEY="$(fetch_secret_value NETVISOR_ENCRYPTION_KEY)"
  GOOGLE_CLIENT_ID="$(fetch_secret_value NETVISOR_GOOGLE_CLIENT_ID)"
  assert_single_line "${ENCRYPTION_KEY}" NETVISOR_ENCRYPTION_KEY
  assert_single_line "${GOOGLE_CLIENT_ID}" NETVISOR_GOOGLE_CLIENT_ID
  echo "    NETVISOR_JWT_SECRET:            set"
  echo "    NETVISOR_CAPTURE_DEPLOY_TOKEN:  set"
  if [ -n "${ENCRYPTION_KEY}" ]; then
    echo "    NETVISOR_ENCRYPTION_KEY:        set"
  else
    echo "    NETVISOR_ENCRYPTION_KEY:        empty (omitted from the pack)"
  fi
  if [ -n "${GOOGLE_CLIENT_ID}" ]; then
    echo "    NETVISOR_GOOGLE_CLIENT_ID:      set"
  else
    echo "    NETVISOR_GOOGLE_CLIENT_ID:      empty (omitted from the pack)"
  fi
fi

if [ "${WANT_YAMLS}" -eq 1 ]; then
  step "Staging kubernetes manifests (+ rendering 10-secret.yaml with the lab values)"
  stage_yamls
fi

IMAGE_DIGEST=""
if [ "${WANT_IMAGE}" -eq 1 ]; then
  step "Snapshotting the image (${IMAGE} - no rebuild)"
  stage_image
fi

if [ "${WANT_AGENT}" -eq 1 ]; then
  step "Building the linux-amd64 agent + staging the ansible role"
  stage_agent
fi

step "Writing the pack README.md"
write_pack_readme

step "Zipping (zip is not part of git-bash on Windows - python's zipfile is the fallback; both store forward-slash entries, so the zip opens cleanly on Linux)"
(
  cd "${PACK_DIR}"
  if command -v zip >/dev/null 2>&1; then
    zip -qr "../${ZIP_NAME}" -- *
  elif command -v python >/dev/null 2>&1; then
    # NOTE: the zipfile CLI (3.13) does not accept a '--' separator - fine,
    # no staged file name starts with '-'.
    python -m zipfile -c "../${ZIP_NAME}" *
  else
    echo "ERROR: need 'zip' or 'python' on PATH to create the archive." >&2
    exit 1
  fi
) || fail "zip creation failed."
[ -f "${ZIP_PATH}" ] || fail "zip was not created: ${ZIP_PATH}"

if [ "${NO_SEND}" -eq 1 ]; then
  SENT_TO="--no-send: zip left in ${PACK_ROOT}/"
else
  step "Transferring to ${MINIPC_USER}@${MINIPC_HOST}:${MINIPC_TRANSFER_DIR}/ (remote history is KEPT - never delete remote zips)"
  ssh "${MINIPC_USER}@${MINIPC_HOST}" "mkdir -p '${MINIPC_TRANSFER_DIR}'"
  scp "${ZIP_PATH}" "${MINIPC_USER}@${MINIPC_HOST}:${MINIPC_TRANSFER_DIR}/"
  SENT_TO="${MINIPC_USER}@${MINIPC_HOST}:${MINIPC_TRANSFER_DIR}/${ZIP_NAME}"
fi

echo
echo "Pack complete:"
echo "  scope:        ${SCOPE}"
echo "  zip:          ${ZIP_PATH} ($(du -h "${ZIP_PATH}" 2>/dev/null | cut -f1))"
echo "  sent to:      ${SENT_TO}"
if [ -n "${IMAGE_DIGEST}" ]; then
  echo "  image digest: ${IMAGE_DIGEST}"
fi
echo "  git SHA:      ${GIT_SHA}"
if [ "${WANT_YAMLS}" -eq 1 ]; then
  echo "  secrets:      rendered into kubernetes/10-secret.yaml (values hidden - POC lab values, replace before any real use)"
fi
