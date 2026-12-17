# Capture PKI — CA modes, dialer certificate, rotation and revocation

Operational guide for the NetVisor capture PKI (live capture): how agent
certificates are issued, how NV's own dialer client certificate is
provisioned, and how to rotate or revoke material. Ground truth for the
endpoint shapes: `.opencode/knowledge/contract/api-contract.md` (Live
capture section).

## CA modes

`NETVISOR_CAPTURE_CA_MODE` selects how the machine-facing CSR endpoint
(`POST /api/agents/csr`, Bearer-authenticated with the capture deploy
token) issues agent host certificates:

| Mode | Value | Behavior |
|---|---|---|
| AUTO-CA (default) | `auto` (or unset/empty) | NV signs every CSR **immediately** from the capture CA — the external CA files when `NETVISOR_CAPTURE_CA_CERT` + `NETVISOR_CAPTURE_CA_KEY` are configured, an auto-generated self-signed ECDSA P-256 CA under `capture_ca_dir` otherwise. |
| EXTERNAL-CA | `external` | NV **never** signs and **never touches the CA private key**. Each CSR lands in a PENDING queue; the operator signs it with their own PKI/HSM and submits the signed certificate back. |

Unknown mode values fail at startup (pydantic validation) — the setting
must be `auto` or `external`.

### AUTO-CA (default — unchanged legacy behavior)

Everything below is the pre-existing behavior, byte-identical when the
mode is `auto` or unset:

- Agents POST a CSR; NV signs it immediately and returns `{cert_pem}`.
- The CA material comes from `NETVISOR_CAPTURE_CA_CERT`/
  `NETVISOR_CAPTURE_CA_KEY` (a matched pair, configured together) or is
  auto-generated under `NETVISOR_CAPTURE_CA_DIR` on first use and
  persisted (`capture-ca.crt` / `capture-ca.key`).
- NV's own dialer client certificate (presented to agents on every mTLS
  dial) is auto-issued from the same CA on first use and persisted as
  `nv-mission-client.crt` / `nv-mission-client.key` under
  `capture_ca_dir`.

### EXTERNAL-CA (operator-signed flow)

Set `NETVISOR_CAPTURE_CA_MODE=external`. In this mode:

- **NV never configures or touches the CA private key.**
  `NETVISOR_CAPTURE_CA_KEY` must be UNSET — configuring it is a loud
  error, enforced TWICE: a config-level check logs it at **startup**
  (`CAPTURE PKI CONFIG` error, startup continues) and the hard rejection
  fires lazily on the first CSR/dial (NV refuses to run a mode whose
  whole point is keeping the CA key away from NV). The auto-generated
  CA files are never created or read in this mode either.
- **`NETVISOR_CAPTURE_CA_CERT` is REQUIRED** (the operator PKI
  certificate, public part only): it is the trust anchor NV verifies
  agent certificates against during the dialer TLS handshake.
- **The dialer client certificate is provided via config** — see the
  next section.
- **Startup validation:** the external-CA config (CA cert present, CA
  key absent, dialer pair present and complete) is validated at boot —
  every problem is logged as a `CAPTURE PKI CONFIG` error before any
  agent interaction, with the app still starting (never raises); the
  lazy path re-enforces the same rules on every CSR/dial, so a config
  fixed mid-run is picked up there. No key material is read or
  generated at startup — the auto-CA generation keeps its documented
  first-use timing.
- **Agent CSRs are queued PENDING.** The operator flow:

  1. **Agent enrolls as usual.** `POST /api/agents/csr` (same deploy
     token) answers **202** with `{"pending": true, "cn": "<host>"}` —
     the CSR is stored in the queue, no certificate exists yet. The
     agent keeps its private key on disk, so re-running the enrollment
     play re-submits the *identical* CSR (the Ansible role generates the
     CSR once; the play fails loudly at the enrollment task until the
     certificate is delivered — the operator intervention point).
  2. **Operator retrieves the queue.** `GET
     /api/capture/agents/pending-csrs` (JWT cookie, same audience as
     the agent list) returns pending and delivered requests, pending
     first:
     `{cn, csr_pem, listen_addr, listen_port, requested_at, status,
     cert_pem, delivered_at}` (`status`: `"pending"` | `"delivered"`;
     `cert_pem` null until delivered). Optional `?status=pending|delivered`
     filter.
  3. **Operator signs the CSR** with their own PKI/HSM. Profile
     requirements (mirror of NV's own auto-CA profile): CA=false,
     `digitalSignature` (+`keyEncipherment`), EKU `clientAuth` AND
     `serverAuth` (the agent presents this same certificate as its TLS
     server certificate), subject CN = the host identity. The operator
     may sign with any intermediate the agents will pin.
  4. **Operator submits the certificate back.** `PUT
     /api/capture/agents/{cn}/certificate` with `{"cert_pem": "..."}`.
     NV validates: parseable PEM certificate, subject CN equals the
     path CN, and the certificate's public key equals the queued CSR's
     public key (the operator signed **this** CSR). The chain itself is
     not verified at delivery — the operator's PKI owns issuance; the
     dialer enforces the trust anchor at TLS time. 400 on validation
     failure, 404 for an unknown CN, 200 with the updated queue row.
  5. **Agent retries and receives the certificate.** Re-running the
     enrollment (same CSR) answers `200 {cert_pem}` with the
     operator-signed certificate. The agent registry row is upserted
     and audited (`agent_issued` with `mode: "external"`, plus
     `agent_csr_pending` / `agent_cert_delivered` audit rows along the
     way).

- **Binding invariant:** a delivered certificate belongs to exactly the
  CSR public key the operator signed. A retry presenting a DIFFERENT
  public key for a CN whose certificate is already delivered answers
  **409** — the operator re-delivers explicitly (the PUT replaces the
  stored certificate, upsert like manifest approval) after signing the
  fresh CSR. Re-requesting while the request is still PENDING simply
  replaces the request (an agent that lost its key re-enrolls cleanly
  before any certificate exists).

- **Deliveries are one-row-per-CN upserts** keyed by the agent CN; the
  queue row stores only public material (CSR PEM, certificate PEM) —
  private keys never leave the agent host or the operator PKI.

## NV dialer client certificate

NV presents a client certificate to agents on every mTLS dial/probe
(the agent requires and verifies it against the pinned CA and checks
the peer CN against its `nv_client_cn` config). Resolution order:

1. **Provided via config** (both files together):
   `NETVISOR_CAPTURE_DIALER_CERT` + `NETVISOR_CAPTURE_DIALER_KEY` —
   file paths of a matching PEM pair, signed by whatever CA the
   deployment pins (the operator PKI in external-CA mode; equally
   honored in auto mode). The pair is validated at load (key must match
   the certificate); the CN must match the agents' `nv_client_cn`
   (default `netvisor-mission-service`).
2. **Auto-issued from the capture CA** (legacy path, AUTO-CA mode
   only): generated on first use and persisted as
   `nv-mission-client.crt` / `.key` under `capture_ca_dir`.

**EXTERNAL-CA mode REQUIRES the provided pair** — auto-issuance would
need the CA private key, which external mode forbids. A missing or
half-configured pair is logged at startup (`CAPTURE PKI CONFIG` error)
and, until fixed, every dial fails loudly with a config-error log.

```bash
# external-CA deployment (all paths examples)
NETVISOR_CAPTURE_CA_MODE=external
NETVISOR_CAPTURE_CA_CERT=/etc/netvisor/pki/operator-ca.crt      # public part ONLY
NETVISOR_CAPTURE_DIALER_CERT=/etc/netvisor/pki/nv-dialer.crt
NETVISOR_CAPTURE_DIALER_KEY=/etc/netvisor/pki/nv-dialer.key
# NETVISOR_CAPTURE_CA_KEY must remain unset in this mode
```

On Kubernetes, mount the operator-issued files as a Secret/ConfigMap
volume and point the path variables at the mount (the auto-generated
`capture-ca` directory under the data volume stays unused in this mode;
the ed25519 mission-signing key continues to auto-generate there — it
is NV's own signing key, unrelated to the TLS CA).

## Rotation

- **Dialer client certificate (provided pair):** replace the files at
  the configured paths (or the mounted Secret) with the new pair and
  restart NV. The paths are read at dial time from the config — a
  rolling restart picks the new pair up; agents verify the new
  certificate against the same pinned CA, so no agent change is needed
  as long as the issuer chain still anchors there.
- **Dialer client certificate (AUTO-CA legacy pair):** delete
  `nv-mission-client.crt` / `nv-mission-client.key` under
  `capture_ca_dir` and restart NV — a fresh pair is issued from the
  capture CA on next dial. Deleting only one of the two files fails
  loudly (half-present material never self-heals silently).
- **Agent host certificates:** enroll again. AUTO-CA: re-submit the
  CSR (`POST /api/agents/csr`) — NV re-issues immediately. EXTERNAL-CA:
  the agent generates a fresh CSR (fresh key), re-enrolls (202 pending),
  the operator signs and delivers the new certificate (the PUT replaces
  the previous binding), and the agent's retry receives it.
- **TLS CA (AUTO-CA):** a new CA means new material — point
  `NETVISOR_CAPTURE_CA_CERT`/`KEY` at the replacement pair (or clear
  `capture-ca.*` under `capture_ca_dir` to regenerate) and **re-enroll
  every agent**: certificates signed by the old CA no longer verify
  against the new anchor. Agents re-verify NV's dialer certificate too
  (re-issue it from the new CA, or provide the pair).
- **TLS CA (EXTERNAL-CA):** rotation is entirely the operator PKI's
  concern: re-issue certificates under the new CA, update
  `NETVISOR_CAPTURE_CA_CERT` to the new public CA certificate (restart
  NV), and re-enroll every agent (fresh CSR → operator signature →
  delivery). NV holds no CA key material to rotate.

## Revocation

NetVisor does not consume CRLs or OCSP (the Go agent is stdlib-only and
pinned to the CA certificate; NV pins the same trust anchor). Revocation
is therefore trust removal, by design:

- **Cut an agent's mission access (authorization):** revoke its approved
  manifest (`PUT /api/capture/agents/{cn}/manifest` with empty lists)
  and/or delete the agent registry row — pre-flight then blocks every
  mission for that host, and NV never dials it again. This is the
  primary, supported offboarding action and is audit-trailed.
- **Cut TLS trust in one certificate:** in EXTERNAL-CA mode the operator
  PKI owns the revocation machinery — swap the compromised certificate
  for a fresh one (re-delivery) and re-enroll the host. If the CA key
  itself is compromised, rotate the CA (see above); every agent must
  re-enroll.
- **Cut TLS trust in one certificate (AUTO-CA):** re-issue the host
  certificate (re-enrollment invalidates the old one operationally), or
  rotate the CA to invalidate everything at once.
- **Trust-anchor swap as a kill switch:** replacing
  `NETVISOR_CAPTURE_CA_CERT` (restart) instantly invalidates every
  certificate not issued by the new anchor — a hard revocation of all
  agents at once.

## Variable reference

| Variable | Modes | Purpose |
|---|---|---|
| `NETVISOR_CAPTURE_CA_MODE` | both | `auto` (default) \| `external` |
| `NETVISOR_CAPTURE_CA_CERT` | both | Operator/external CA certificate (public). AUTO-CA: optional external CA files. EXTERNAL-CA: required trust anchor. |
| `NETVISOR_CAPTURE_CA_KEY` | AUTO-CA only | CA private key — **rejected in external mode** (NV never touches it). |
| `NETVISOR_CAPTURE_DIALER_CERT` / `NETVISOR_CAPTURE_DIALER_KEY` | both | NV dialer client certificate/key pair (required together; required in external mode). |
| `NETVISOR_CAPTURE_SIGNING_KEY` | both | NV's own ed25519 mission-signing key (unrelated to the TLS CA; unchanged). |
| `NETVISOR_CAPTURE_DEPLOY_TOKEN` | both | Bearer token protecting the CSR endpoint (unset = endpoint disabled). |