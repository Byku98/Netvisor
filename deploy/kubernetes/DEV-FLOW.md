# Image deploy flow (k3s on the minipc, 192.168.1.125)

Single-tag model: only `tbyczek/netvisor:latest` exists — in the manifest and
on DockerHub. There are NO version tags and NO version pins. The version is
baked into the image at build time (APP_VERSION) and is the only honest
identity check; rollback = rebuild from the git tag.

Delivery to THIS cluster is the LOCAL IMPORT, never a pull: the image is
built on the dev box (Docker Desktop — the minipc is an SBC, too slow to
build on, and the repo does not need to live there), transferred to the
minipc and imported into k3s under the same `latest` tag (the import
re-points the tag to the new digest). The flow needs no DockerHub and no DNS
on the minipc. That is the point: a DNS outage cannot break an upgrade.

## Prerequisites

- Docker Desktop running on the dev box (the build happens HERE).
- SSH access from the dev box to the minipc; `sudo` rights there for the
  k3s auto-import dir `/var/lib/rancher/k3s/agent/images/` (root-owned).
- Repo cloned on the dev box only — the minipc no longer needs a checkout.
- The cluster restart/verify is driven by the operator (MCP deployment
  server or `ssh` + `kubectl`).

## Upgrade: build here, transfer, import, restart

Helper: `deploy/push-dev-image.sh` (runs ON THE DEV BOX, from the repo root).
Connection: `MINIPC_USER` is REQUIRED (no default is guessed);
`MINIPC_HOST` defaults to `192.168.1.125`:

    MINIPC_USER=tomasz ./deploy/push-dev-image.sh

The helper builds, saves, transfers, captures the PRE-IMPORT digest of
`netvisor:latest`, waits until the import CHANGES that digest (the import is
asynchronous — up to ~30 s of retries), then removes the tarball from the
import dir automatically.

Manual steps, if you prefer:

1. `docker build -t tbyczek/netvisor:latest .` (dev box, repo root)
2. `docker save tbyczek/netvisor:latest | gzip > /tmp/netvisor-latest.tar.gz`
3. `scp /tmp/netvisor-latest.tar.gz <user>@192.168.1.125:/tmp/`
4. On the minipc: `sudo mkdir -p /var/lib/rancher/k3s/agent/images && sudo mv /tmp/netvisor-latest.tar.gz /var/lib/rancher/k3s/agent/images/`
   - `mkdir -p` is NOT optional: on a fresh k3s install the dir does not
     exist and `mv` onto it fails with ENOTDIR. Verified live: the agent's
     watcher picks up a newly created dir — no k3s restart needed.
5. Verify the import — it is asynchronous, so retry for up to ~30 s
   (`sleep 2` between tries) before concluding failure:
   `sudo k3s ctr images ls | grep netvisor:latest`
   - The tag alone is NOT proof of a fresh import (the old image has the
     same tag) — compare the digest against the pre-import one.
6. Remove the tarball — left in place it re-imports on every k3s restart:
   `sudo rm /var/lib/rancher/k3s/agent/images/netvisor-latest.tar.gz`
   (the helper script does this automatically).
7. `kubectl -n netvisor rollout restart deployment/netvisor`
   (MCP deployment server, or ssh + kubectl on the minipc).
   - Mandatory. The tag is unchanged (`latest`) and
     `imagePullPolicy: IfNotPresent` means a RUNNING pod keeps its old
     container image — only a new pod picks up the freshly imported one.
   - ⚠️ A restart only re-creates pods of the LIVE deployment spec. If the
     cluster still runs a manifest that pins an old version tag (pre-
     latest-only install), restart alone redeploys the OLD image — apply
     the repo manifest first:
     `kubectl apply -f deploy/kubernetes/30-deployment.yaml`.
     This is a ONE-TIME migration step; afterwards restart alone suffices.
     Verified live: a restart without the apply kept serving 1.14.6.
8. Verify: pod is Running with no pull errors
   (`kubectl -n netvisor get pods`, `kubectl -n netvisor describe pod`),
   and the `version` field in `/api/config` matches the code you just built.
   Do NOT trust the tag — it is always `latest`; the version field is the
   only honest identity check. Do not trust "it restarted" either.

## Cleanup (after a verified upgrade)

Old images are dead weight. Once the new version is verified running:

- Dev box: `docker image prune -f` (the previous `latest` is now dangling)
  and `docker rmi tbyczek/netvisor:<old>` for any old version tags that
  still exist (they predate the latest-only model).
- Minipc: do NOT run bare `sudo k3s crictl rmi --prune` — it also deletes
  k3s's sandbox pause image (`rancher/mirrored-pause:3.6`), after which
  NO new pod can start until it is re-imported (verified the hard way:
  prune ate it, a `docker pull` + `k3s ctr images import` brought it
  back). Old netvisor tags are removed explicitly with
  `sudo k3s ctr images rm` (they are the only netvisor-specific dead
  weight); leftover unreferenced blobs are reclaimed by containerd GC on
  its own — a manual prune is unnecessary on this cluster.

## Release path

1. Verify locally first (the flow above).
2. Tag the release; CI builds and pushes ONLY `tbyczek/netvisor:latest` to
   DockerHub (existing `release.yml` — the version is verified in the CI
   image smoke against the tag).
3. DockerHub `latest` exists for fresh installs / other deployments. It is
   NOT an upgrade path for this cluster: `imagePullPolicy: IfNotPresent`
   would keep the old local image anyway, and a forced pull would need DNS.
4. The manifest is never re-pinned and no release-commit bump happens —
   there is no version pin anywhere to bump.
