# NetVisor — Workflows + Gotchas (ground truth)

## Git workflow
- Branch prefixes: fix/ ux/ feat/ refactor/ docs/ — one logical change per branch
- Squash-merge to main; push work branches at creation
- After squash-merge: delete the branch locally AND on origin
  (`git push origin --delete <name>`) — origin keeps only main + parked/*
  (2026-12-22, supersedes the archive/<category>/<name> convention)
- Parked unmerged work: keep on origin under `parked/<original-name>`;
  it is the only copy of that work — delete only on the user's OK
- Stale-branch audit: squash-merges are not ancestry-merged — verify the
  cumulative diff patch is on main before deleting stale refs
- Commit style: conventional (feat/fix/chore/docs/refactor)
- Pre-merge code-review gate (mandatory, since 2026-12-03): NO squash-merge to
  main without running the `code-review` skill (mattpolloc: Standards + Spec
  in parallel) on the branch diff vs its merge-base. The reviewer is
  PER-PROJECT (the `reviewer` subagent); the skill is the shared methodology —
  never a global cross-project reviewer agent. NetVisor extra gates checked in
  the same pass: API contract sync (backend/src/schemas/topology.py vs
  frontend/src/types/), no test data staged (data/, *.pcapng, cookies), branch
  prefix matches change type. Findings are addressed or explicitly waived by
  the user before merge. Docs-only commits are exempt.

## Prod deploy (netvisor.tomaszbyczek.pl — SEOHost shared hosting)
1. Frontend: `MSYS_NO_PATHCONV=1 VITE_API_URL=/backend/api npx vite build`
   - MSYS path mangling turns `/backend/api` into `C:\Program Files\Git\backend\api`
     without MSYS_NO_PATHCONV=1 — the classic 404-everywhere deploy bug
   - main.tsx has a runtime guard: prod bundle targeting /api logs a loud error
2. Copy `netvisor-frontend/dist/*` → `~/domains/netvisor.tomaszbyczek.pl/public_html/`
3. Copy `netvisor-backend/src/` (+ passenger_wsgi.py) → `.../backend/`
4. Restart: `touch .../backend/tmp/restart.txt` or DirectAdmin panel Restart
5. Smoke: `curl https://netvisor.tomaszbyczek.pl/backend/health`

## K8s deploy (minipc k3s @ 192.168.1.125) — latest-only local-import flow
- Single tag `tbyczek/netvisor:latest` EVERYWHERE; NO version tags/pins, no
  release-commit manifest bumps; rollback = rebuild from the git tag.
- Upgrades = LOCAL IMPORT: build on the dev box (`deploy/push-dev-image.sh`
  → scp → `/var/lib/rancher/k3s/agent/images/` auto-import, digest-checked)
  → rollout restart. Runbook: `deploy/kubernetes/DEV-FLOW.md`.
- Minipc DNS outage blocks prod pulls, NOT this flow. release.yml pushes
  ONLY `latest` (APP_VERSION still verified by the CI smoke); DockerHub is
  for fresh installs, not a cluster upgrade path.
- NEVER run bare `crictl rmi --prune` on the minipc — it deletes k3s's
  sandbox pause image (`rancher/mirrored-pause:3.6`) and NO new pod can
  start until it is re-imported (2026-12-07: prune ate it; recovered via
  `docker pull` + `k3s ctr images import`). Old netvisor tags: explicit
  `k3s ctr images rm`; the rest is containerd GC's job.

## Gotchas (each cost a session — do not rediscover)
- Windows console is cp1252: NEVER print unicode arrows/emoji from python one-liners
  (UnicodeEncodeError); use ASCII in scripts
- Multiple Python/Node zombie processes accumulate on Windows:
  `taskkill //F //IM python.exe` / `node.exe` (double slashes in git-bash)
- Vite dev server: strictPort 5173; if "port in use" — a stale server is still alive
- Session dedup (SHA256) serves CACHED topology JSON — code fixes don't retro-apply
  to already-uploaded sessions until re-upload (or load-time normalization)
- LiteSpeed rate-limits the prod API (429, Retry-After: 300 after 2-3 rapid calls) —
  probe gently, never hammer prod from scripts. Boot must not block on `/config`
  (timeout + bounded retry) and GA4 fetches static `/ga4.json` independently of
  `/config` (#102)
- gtag.js ignores plain-Array commands in `dataLayer` (loads fine, fires GTM
  events, sends ZERO collect hits) — always queue the `arguments` object like
  the standard snippet (#102, broke GA4 silently from v1.13.0)
- tshark 4.x display filters: strict escaping (`\\.` in filter text for regex dot);
  address-typed fields can't use `matches` — use byte indexing (ip.dst[3]==n)
- Memory protocol: cross-session state lives in `.opencode/memory/` —
  `backend/SESSION_LOG.md`, `frontend/SESSION_LOG.md` (newest entry FIRST),
  `backend/TODO.md`, `frontend/TODO.md`. Read at session start (/session-start),
  append at session end (/session-log)
- Subagent model IDs must exist — "anthropic/claude-sonnet-4-6" failed all session
  ("Model not found"); use the primary's model for subagents
