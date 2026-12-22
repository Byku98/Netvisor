# NetVisor

Network topology visualization app that parses PCAP files and renders interactive graphs.

## Monorepo Structure

```
NetVisor/
├── netvisor-frontend/    # React/TypeScript UI (Vite + Cytoscape.js)
├── netvisor-backend/     # Python/FastAPI API (PCAP parsing + topology)
└── AGENTS.md             # Agent configuration
```

## Agents

- `netvisor` — Primary agent for frontend work (React/TypeScript)
- `netvisor-frontend` — Subagent for frontend development (React/TypeScript/Vite)
- `netvisor-backend` — Primary agent for backend work (Python/FastAPI)
- `cytoscape` — Subagent for Cytoscape.js graph visualization
- `session-log` — Subagent for logging session summaries

## Quick Start

```bash
# Frontend
cd netvisor-frontend
npm install
npm run dev        # http://localhost:5173

# Backend
cd netvisor-backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e .
alembic upgrade head
uvicorn src.api.main:app --reload  # http://localhost:8000
```

## API Contract

The backend exposes `POST /api/pcap/upload` which returns Cytoscape-compatible JSON (nodes, edges, stats). The frontend consumes this directly — keep the schema in sync between `netvisor-backend/src/schemas/topology.py` and `netvisor-frontend/src/types/`.

## Git Workflow

- **Branch names MUST be categorized by prefix** — match the change type:
  - `fix/` — bug fixes
  - `ux/` — UI/UX improvements and tweaks
  - `feat/` — new features
  - `refactor/` — code restructuring without behavior change
  - `docs/` — documentation-only work
  - One logical change per branch. Squash-merge to `main`.
- **Push work branches to origin at creation** — cheap backup and keeps work
  continuous across machines while it is in flight.
- **After a squash-merge, DELETE the branch — local AND remote**
  (2026-12-22, supersedes "keep remote refs as permanent record"). A
  squash-merge carries the branch's full content into the single main
  commit — the branch has no residual value. Run
  `git push origin --delete <name>` right after pushing the squash commit,
  so origin holds only `main` (plus `parked/*`, below). The permanent
  records are: main's history, GitHub issues, and the session logs.
  Remote branches are never force-pushed and never deleted while a PR or
  review is in flight.
- **Parked (unmerged) work** stays on origin under a tidy `parked/`
  namespace (`parked/<original-name>`), never under a normal work prefix;
  move it back to its original prefix when work resumes. Parked branches
  hold the only copy of unmerged content — delete only on the user's OK.
- **Stale-branch audit before pruning:** squash-merges are not
  ancestry-merged, so `git branch --merged` under-reports. Confirm each
  branch's cumulative diff patch appears on `main` (or that its commits
  are accounted for by merged issue work) before deleting.
- **Pre-merge review gate:** every squash-merge to `main` runs the `code-review` skill on the branch diff first (per-project reviewer subagent — the skill is shared, the reviewer is per-repo). Findings are addressed or explicitly waived by the user. Docs-only commits are exempt. Details: `.opencode/knowledge/workflows/workflows-gotchas.md`.
- Test data (`data/`, `*.pcapng`, cookies) must never be committed.

## Upkeep on shipped functionality (mandatory every push round)

When functionality lands on `main` (merge or push round), the orchestrator must close the loop across ALL tracking surfaces — not just the code:

1. **README.md** — user-facing sections reflect the new behavior (features, setup, endpoints).
2. **Diagrams** — refresh `docs/viz/diagrams.json` + re-render (project-viz skill) whenever architecture, processes, or known-issue state changed; commit JSON + SVGs + `DIAGRAMS.md` together.
3. **API contract** — sync `.opencode/knowledge/contract/api-contract.md` with any endpoint/schema change in the same commit as the change.
4. **GitHub issues** — create/update/close issues for the work; wire sub-issues and blocked-by edges for multi-part efforts; keep labels (`ready-for-agent`, `needs-triage`, `bug`, …) and milestones truthful.
5. **GitHub project ("NetVisor roadmap")** — every actionable issue is an item with `Area`, `Wave`, and (when scheduled) `Target` fields set; statuses move as work progresses.
6. **Repo memory** — session log + TODOs updated at session end, referencing issue numbers (no body duplication — the tracker owns bodies, memory owns pointers).

Nothing is "done" until all six surfaces agree.

## Agent skills

### Issue tracker

GitHub Issues in `Byku98/Netvisor` (via `gh` CLI); repo memory (`.opencode/memory/*/SESSION_LOG.md` + `TODO.md`) stays separate — see the sync rules in the tracker doc. See `docs/agents/issue-tracker.md`.

#### TODO files are an index, not a tracker (2026-12-14)

Every actionable TODO item lives as a GitHub issue (the TODO files in
`.opencode/memory/*/TODO.md` are an index of issues with statuses, not a
tracker — open or historical, nothing actionable may exist only in a TODO
file). New work: create the issue first, then reference it in the TODO index
(`- [ ] #<n> — <short title> (status)`). The GitHub Project ("NetVisor
roadmap", users/Byku98/projects/1) carries Area/Wave/Status for every item.
Items that only the human can perform go into the "User actions pending on
prod/demo" umbrella issue (#62), not into TODO prose. Binding operational
rules (warn-before-prod-push, migration-CHANGELOG flag, deploy stages) stay
in the TODO files under "Operational rules".

**Status discipline (2026-12-14):** the moment work starts on an issue —
i.e. BEFORE or at the same step as creating its branch — set the issue's
project **Status to "In Progress"** (via `gh`/GraphQL on the "NetVisor
roadmap" project). When the work merges, set **"Done"** (or close the
issue). An issue sitting in "Todo" while a branch for it exists is a bug
in our process.

### Triage labels

Default five-role triage vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` + `docs/adr/` at the repo root, shared by frontend and backend. See `docs/agents/domain.md`.


## Codex execution

For Codex, the main session acts as the NetVisor orchestrator. Read `.opencode/agents/netvisor.md` for the role, then the latest backend and frontend session logs and TODO indexes in `.opencode/memory/`. Use the applicable documents under `.opencode/knowledge/`, especially the API contract and workflow notes, before non-trivial work. Delegate using the roles in `.codex/agents/` and independently verify the results. This AGENTS.md governs branch cleanup when older role or workflow notes disagree. Keep the existing production and demo approval gate.
