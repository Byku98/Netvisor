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
- **NEVER delete merged feature branches** — local or remote. Merged branches are kept as history/archive. Do NOT run `git branch -d` or `git push origin --delete` on them.
- **Finished work goes to archive:** when work on a branch is merged/complete, rename the local branch to `archive/<category>/<name>` (e.g. `archive/fix/loopback-self-edge`). Remote branches stay untouched — never rename or delete them remotely.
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

### Triage labels

Default five-role triage vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` + `docs/adr/` at the repo root, shared by frontend and backend. See `docs/agents/domain.md`.
