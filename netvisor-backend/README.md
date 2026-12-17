# NetVisor Backend

**Python/FastAPI backend for PCAP parsing and network topology extraction.**

---

## Overview

Parses uploaded PCAP/PCAPNG files using scapy, extracts network topology (hosts, connections, protocols), stores results in SQLite, and serves them via REST API.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Framework | FastAPI (async) |
| ORM | SQLAlchemy 2.x |
| Migrations | Alembic |
| Database | SQLite (`data/netvisor.db`) |
| PCAP parsing | scapy |
| Validation | Pydantic v2 |
| Server | uvicorn |

---

## Project Structure

```
src/
├── api/
│   ├── main.py            # FastAPI app, CORS, lifespan
│   └── routes/
│       ├── pcap.py        # POST /api/pcap/upload
│       └── sessions.py    # Sessions CRUD + packet drill-down
├── db/
│   ├── engine.py          # SQLAlchemy engine + session factory
│   └── models.py          # ORM models (Session, Node, Edge, Packet)
├── schemas/
│   └── topology.py        # Pydantic response models
├── services/
│   ├── parser.py          # scapy PCAP parsing
│   └── topology.py        # Aggregate packets into topology
└── config.py              # Settings (DB path, upload dir)
```

---

## API Endpoints

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/pcap/upload` | Upload PCAP, parse, store, return topology |
| `GET` | `/api/sessions` | List all sessions |
| `GET` | `/api/sessions/{id}` | Get topology for one session |
| `DELETE` | `/api/sessions/{id}` | Delete session + data + file |
| `GET` | `/api/sessions/{id}/packets` | Paginated packets, filter by IP |
| `GET` | `/api/sessions/{id}/packets/{index}/payload` | Hex dump (lazy load) |

---

## Quick Start

```bash
# Create virtual environment
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# Install dependencies
pip install -e .

# Run database migrations
alembic upgrade head

# Start dev server
uvicorn src.api.main:app --reload --host 0.0.0.0 --port 8000
```

API docs: http://localhost:8000/docs (Swagger UI)

---

## Database

SQLite at `data/netvisor.db`. Managed by Alembic.

```bash
# Create new migration after model changes
alembic revision --autogenerate -m "description"

# Apply migrations
alembic upgrade head

# Rollback
alembic downgrade -1
```

### Move to an external database (one-shot migration tool)

The backend defaults to a local SQLite file (`NETVISOR_DB_PATH` /
`data/netvisor.db`). To move a live install to an external database
(`NETVISOR_DB_URL`), a one-shot script migrates the existing rows:

```bash
# from netvisor-backend/, the app venv active
python scripts/migrate_db.py --to postgresql+psycopg://user:pass@host:5432/netvisor

# counts and plan only, nothing written:
python scripts/migrate_db.py --to <url> --dry-run
```

- **Source**: the local SQLite file by default; pass `--from <sqlalchemy-url>`
  to migrate from any other SQLAlchemy URL. **Target**: `--to`, or
  `NETVISOR_DB_URL` from the environment / `.env` when omitted.
- The schema is created on the target with `alembic upgrade head` (the same
  migration funnel the app uses at startup), rows are copied parents-first
  one transaction per table, and the run verifies per-table row counts and
  spot-checks a known row before reporting success.
- A target that already holds rows is refused; pass `--force` to clear and
  overwrite it.
- **Only the database moves**: uploaded PCAPs, the pcapstore, topology JSON
  and capture files stay on disk -- point the new deployment's
  `NETVISOR_*` path settings at them separately.
- Personal AI keys (`user_llm_keys.api_key_encrypted`, Fernet) are copied
  byte-for-byte and are **not** re-encrypted -- the new deployment must use
  the SAME `NETVISOR_ENCRYPTION_KEY` (or `data/encryption.key`) or those
  keys become undecryptable.
- Stop the backend while running the tool: the copy is
  transaction-per-table, not one global snapshot.

---

## Testing

```bash
# Full suite (pytest-xdist addopts apply automatically: -n auto, max 4 workers)
pytest -q

# Serial run (xdist off)
pytest -q -n 0

# Coverage (opt-in, NOT part of the CI gates job; pytest-cov combines
# xdist worker data, but a serial run gives the most stable numbers)
python -m pytest -q -n 0 --cov=src --cov-report=term-missing
```

Notes:

- Fixture-gated parser/topology tests skip when `tests/fixtures/*.pcapng`
  is absent (test data is never committed), so coverage measured in CI
  would understate the parser paths — measure coverage locally.
- Coverage is not wired into `addopts` on purpose: measuring on every
  run would slow the suite and the release gates job.

---

## Documentation

- [Session Log](docs/SESSION_LOG.md) — Work history
- [TODO](docs/TODO.md) — Task list
- [Architecture Design](docs/plans/2026-07-29-backend-design.md) — Full schema and data flow
