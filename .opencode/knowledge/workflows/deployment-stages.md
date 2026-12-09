# NetVisor — Deployment stages (ground truth)

The deployment pipeline is a 4-stage progression. Each stage has its OWN
helper — do not confuse them. Each stage exercises a bigger blast radius
than the previous one; a stage counts as done only when the thing it tests
actually worked.

## Stage 1 — Run locally (processes)

- Backend: uvicorn from `netvisor-backend` (`.venv`), frontend: Vite dev
  server (strict port 5173). PCAP checks against the repo fixtures.
- No helper script — this is the daily loop.

## Stage 2 — Local k3s cluster (the minipc, 192.168.1.125)

- Purpose: test the yamls / k8s / agents on OUR lab cluster.
- Helper: `deploy/push-dev-image.sh` — builds the image on the dev box,
  scp's the tarball to the minipc, auto-imports it into k3s
  (`/var/lib/rancher/k3s/agent/images/`, digest-checked), then the operator
  restarts the deployment. Runbook: `deploy/kubernetes/DEV-FLOW.md`.
- NOT a release: single tag `tbyczek/netvisor:latest`, local import, no
  DockerHub, no DNS dependency on the minipc.

## Stage 3 — Pack + transfer to another environment's k8s cluster

- Purpose: hand yamls + image (+ agent) to a LARGER k8s cluster in a
  DIFFERENT environment, via the minipc as the transfer hop.
- Helper: `deploy/pack-deploy.sh <scope> [--no-send]` with scope
  `yamls | image | netvisor | agent | all`. Env: `MINIPC_USER` is
  REQUIRED for every run (even `--no-send`, which only skips the final
  scp); `MINIPC_HOST` defaults to `192.168.1.125`.
- What it does: renders `10-secret.yaml` with the lab's LIVE values pulled
  over ssh (POC-only — never for a customer; values never printed),
  snapshots the current `tbyczek/netvisor:latest` (NO rebuild — the pack
  carries whatever stage 2 is currently testing), builds the linux-amd64
  agent binary, writes a README.md addressed to the receiving side, zips
  into `deploy/_pack/` (git-ignored) and scp's the zip to
  `$MINIPC_USER@$MINIPC_HOST:/home/<user>/transfer/` (remote history is
  KEPT — never delete remote zips; only the newest zip is kept locally).
- The pack deliberately EXCLUDES `DEV-FLOW.md`: the stage-2 local-import
  runbook is meaningless on a foreign cluster.

## Stage 4 — Release (after successful major steps)

- Update README/diagrams, push to git, then tag a release:
  `.github/workflows/release.yml` runs gates -> GitHub Release -> FTP deploy
  of the demo hosting (netvisor.tomaszbyczek.pl) + DockerHub
  `tbyczek/netvisor:latest` push.

## Anti-confusion map

| Stage | Helper | Touches |
|---|---|---|
| 1 | (none) | dev box processes |
| 2 | `deploy/push-dev-image.sh` | dev box -> OUR lab k3s (image import) |
| 3 | `deploy/pack-deploy.sh` | dev box -> minipc transfer dir -> foreign k8s |
| 4 | `.github/workflows/release.yml` | git tag -> demo hosting + DockerHub |

- `push-dev-image.sh` = stage 2 ONLY. `pack-deploy.sh` = stage 3 ONLY.
  Neither replaces the other: the pack snapshots the image stage 2 produced
  and never rebuilds.
- DockerHub `latest` is a fresh-install path, NOT the lab's upgrade path
  (the lab upgrades by local import, see DEV-FLOW.md).
- `release.yml` is stage 4; it never touches the lab cluster or the pack.
- Pack zips are git-ignored (`deploy/_pack/`) and contain live secrets —
  never commit them and never hand them to a real customer unmodified.
