#!/usr/bin/env bash
# Build the NetVisor image on the DEV BOX (Docker Desktop) and push it to the
# k3s minipc for the auto-import. Run from the repo root on the dev box
# (git-bash on Windows or any POSIX shell). Single-tag model: everything is
# tbyczek/netvisor:latest (no version tags). The repo does NOT need to be
# cloned on the minipc - it only receives the tarball. The script has NO
# cluster access: it prints the rollout/verify/cleanup commands for the
# operator (MCP deployment server or ssh kubectl). See DEV-FLOW.md.
set -euo pipefail

IMAGE="tbyczek/netvisor:latest"
IMPORT_DIR="/var/lib/rancher/k3s/agent/images"
TARBALL="/tmp/netvisor-latest.tar.gz"
TARBALL_NAME="netvisor-latest.tar.gz"

MINIPC_HOST="${MINIPC_HOST:-192.168.1.125}"
if [ -z "${MINIPC_USER:-}" ]; then
  echo "ERROR: MINIPC_USER is not set (ssh user on the minipc)." >&2
  echo "Usage: MINIPC_USER=<user> [MINIPC_HOST=<host>] $0" >&2
  echo "  MINIPC_HOST defaults to ${MINIPC_HOST}." >&2
  exit 2
fi

# Digest of netvisor:latest in the minipc's containerd (empty if the image is
# not there yet). Keyed on the sha256: VALUE, not a fixed column number:
# `ctr images ls` column layout varies between containerd versions, the
# digest column is the one whose field starts with "sha256:".
DIGEST_CMD="sudo k3s ctr images ls | awk '\$1 ~ /tbyczek\/netvisor:latest\$/ { for (i = 1; i <= NF; i++) if (\$i ~ /^sha256:/) { print \$i; exit } }'"

minipc_digest() {
  ssh "${MINIPC_USER}@${MINIPC_HOST}" "${DIGEST_CMD}"
}

echo "[1/6] Building ${IMAGE} on the dev box ..."
docker build -t "${IMAGE}" .

echo "[2/6] Saving image (docker save | gzip) -> ${TARBALL} ..."
docker save "${IMAGE}" | gzip > "${TARBALL}"

echo "[3/6] Copying to ${MINIPC_USER}@${MINIPC_HOST}:/tmp/ ..."
scp "${TARBALL}" "${MINIPC_USER}@${MINIPC_HOST}:/tmp/"

echo "[4/6] Capturing the pre-import digest of netvisor:latest on the minipc ..."
baseline="$(minipc_digest)"
echo "      baseline: ${baseline:-<none yet - first import>}"

echo "[5/6] Moving the tarball into ${IMPORT_DIR} and waiting for the import ..."
# The import dir may not exist on a fresh k3s install (mv with a trailing
# slash onto a missing dir fails with ENOTDIR) — create it first. Verified
# live: the k3s agent's watcher picks up a newly created dir, no restart
# of k3s needed.
ssh "${MINIPC_USER}@${MINIPC_HOST}" \
  "sudo mkdir -p ${IMPORT_DIR} && sudo mv /tmp/${TARBALL_NAME} ${IMPORT_DIR}/"

# k3s auto-import is asynchronous - the digest may lag a few seconds.
imported=0
new_digest=""
for _ in $(seq 1 15); do
  current="$(minipc_digest)"
  if [ -z "${baseline}" ]; then
    # First import: any netvisor:latest appearing is success.
    if [ -n "${current}" ]; then
      imported=1
      new_digest="${current}"
      break
    fi
  elif [ -n "${current}" ] && [ "${current}" != "${baseline}" ]; then
    imported=1
    new_digest="${current}"
    break
  fi
  sleep 2
done
if [ "${imported}" -ne 1 ]; then
  echo "ERROR: netvisor:latest digest unchanged after ~30 s (still: ${baseline:-<none>})." >&2
  echo "Either the k3s import failed, or the rebuilt image is byte-identical" >&2
  echo "(same digest - e.g. rebuild with no code changes). Check manually:" >&2
  echo "  sudo k3s ctr images ls | grep netvisor:latest" >&2
  exit 1
fi
echo "      import confirmed: ${baseline:-<none>} -> ${new_digest}"

echo "[6/6] Removing the tarball from the import dir (it would re-import on every k3s restart) ..."
ssh "${MINIPC_USER}@${MINIPC_HOST}" "sudo rm ${IMPORT_DIR}/${TARBALL_NAME}"

echo
echo "Now run these yourself (the script has no cluster access):"
echo
echo "  # 1. Restart the deployment so a NEW pod picks up the imported image"
echo "  #    (IfNotPresent will NOT swap the image inside a running pod) -"
echo "  #    via the MCP deployment server, or over ssh:"
echo "  kubectl -n netvisor rollout restart deployment/netvisor"
echo
echo "  # 2. Verify: pod Running, no pull errors, and the version field in"
echo "  #    /api/config matches the code you just built. Do NOT trust the"
echo "  #    tag (it is always latest) or 'it restarted' - check the version."
echo
echo "  # 3. Once the upgrade is verified, clean up dead weight (NOT done"
echo "  #    automatically) - keep ONLY the current latest:"
echo "  docker image prune -f                           # dev box (dangling)"
echo "  docker rmi tbyczek/netvisor:<old-version-tag>   # if any remain"
echo "  #    On the minipc: do NOT run bare 'crictl rmi --prune' - it deletes"
echo "  #    k3s's sandbox pause image and new pods cannot start. Old netvisor"
echo "  #    tags go via 'sudo k3s ctr images rm <ref>'; the rest is containerd"
echo "  #    GC's job."
