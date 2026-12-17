# NetVisor — Tech Stack (ground truth, 2026-10)

Backend (`netvisor-backend/`, Python 3.13 venv in `.venv/`):
- FastAPI + Pydantic v2 (pydantic-settings for config), uvicorn
- SQLite (`data/netvisor.db`) via SQLAlchemy + Alembic — DEFAULT engine. Optional
  external DB: `NETVISOR_DB_URL` (issue #2) selects any SQLAlchemy URL verbatim
  (e.g. `postgresql+psycopg://...` via the `[postgres]` optional extra, never a
  hard dep); unset = the local SQLite fallback, byte-identical zero-config behavior
- Scapy (pure-Python) + tshark (C binary, preferred when installed) — dual packet
  engine behind `src/services/packet_source.py`; parity between engines is a hard rule
- Topology stored as JSON file (`data/topology/{session_id}.json`), NOT DB rows
- pytest configured (xdist parallel, per-process temp-dir isolation via
  tests/conftest.py, fixture-gated PCAP skips in CI)

Frontend (`netvisor-frontend/`, Node, npm):
- React 19 + TypeScript, Vite (rolldown), Tailwind CSS v4 (CSS-first `@theme` in
  `src/index.css` — no tailwind.config.js), zustand (stores/), @tanstack/react-query
- Cytoscape.js + cytoscape-dagre + cytoscape-fcose (Force layout; cose/grid removed)
- i18n: custom EN/PL in `src/i18n.ts` (zustand), system-language default
- Icons: lucide-react. File upload: react-dropzone
- Auth: Google Identity via @react-oauth/google; JWT in httpOnly cookie (single 7-day
  token, Secure auto-detected)

Capture agent (`netvisor-agent/`, added 2026-12-04, live capture Branch 1):
- Go 1.21+ module (toolchain 1.27), **STDLIB-ONLY — zero third-party deps** (user trust
  decision: auditable by conservative admins; `go list -m all` = one module)
- One static binary, cross-compiled `CGO_ENABLED=0 GOOS=linux` (amd64+arm64); target
  hosts need NOTHING installed (systemd unit grants CAP_NET_RAW + CAP_NET_ADMIN)
- AF_PACKET capture, structured filters → cBPF + userspace double-check; gzip
  classic-pcap chunks; 5 MiB rolling buffer, ack-then-delete; mTLS TLS 1.3 listener;
  ed25519 signed missions (canonical JSON, pinned by test); mission-scoped watchdog;
  panic-file killswitch; JSONL audit + syslog. Wire contract:
  `netvisor-agent/docs/PROTOCOL.md` — the mission service (Branch 2) implements
  against it; signature canonicalization is pinned by
  `internal/signature/signature_test.go` — field order MUST NOT drift.

Production (`netvisor.tomaszbyczek.pl`, SEOHost.pl shared hosting):
- LiteSpeed serves frontend from `public_html`; Passenger routes `/backend/*` to the
  app via `passenger_wsgi.py` + custom ASGI→WSGI bridge (`src/wsgi_bridge.py`)
- Python 3.13 per-app venv; NO tshark on prod → scapy mode is the prod engine
- Config via panel env vars: NETVISOR_JWT_SECRET, NETVISOR_GOOGLE_CLIENT_ID,
  NETVISOR_MAX_UPLOAD_BYTES (default 5 MB, served via GET /api/config)

API base URL: `VITE_API_URL` — local dev: `/api` (Vite proxy :5173→:8000);
prod build: MUST be `/backend/api` (build with `MSYS_NO_PATHCONV=1`).
