# Deploying NetVisor to SEOHost.pl (shared hosting, Passenger)

Manual deployment guide — Target A from `netvisor-backend/docs/TODO.md` P11.
Verified working layout: Passenger (Python 3.13) → FastAPI via WSGI bridge →
serves both `/api/*` and the built frontend from one domain.

## Prerequisites (one-time)

- SEOHost.pl plan with SSH + "Aplikacje internetowe" (Node.js/Python apps UI)
- Domain pointed at the hosting (e.g. `tomaszbyczek.pl`)
- Deploy artifact: `netvisor-deploy.tar.gz` (built locally: backend src + frontend dist)

## 1. Create the app in DirectAdmin

Panel → **Aplikacje internetowe → Utwórz aplikację** (Python) — ACTUAL layout used:

| Field | Value |
|---|---|
| Wersja Python | **3.13.15 (zalecane)** |
| Katalog główny aplikacji | `/domains/netvisor.tomaszbyczek.pl/backend` |
| URL aplikacji | `netvisor.tomaszbyczek.pl` + path `/backend` |
| Plik startowy aplikacji | `passenger_wsgi.py` |
| Punkt wejścia aplikacji | `application` |

Architecture: LiteSpeed serves the built frontend from
`/domains/netvisor.tomaszbyczek.pl/public_html` at the domain root; the Python
app handles `/backend/*`. Frontend is built with `VITE_API_URL=/backend/api`.

## 2. Upload and extract

```bash
# From your PC (repo root):
scp netvisor-deploy.tar.gz srv94329@h65.seohost.pl:~/

# On the server:
ssh srv94329@h65.seohost.pl
tar -xzf netvisor-deploy.tar.gz -C ~/tmp-deploy    # staging dir
cp -r ~/tmp-deploy/netvisor-backend/src ~/tmp-deploy/netvisor-backend/passenger_wsgi.py \
      ~/tmp-deploy/netvisor-backend/requirements.txt \
      /domains/netvisor.tomaszbyczek.pl/backend/
cp -r ~/tmp-deploy/netvisor-frontend/dist/* /domains/netvisor.tomaszbyczek.pl/public_html/
```

(FTP via DirectAdmin File Manager works too.)

## 3. Install dependencies into the app venv

```bash
source ~/virtualenv/<app-venv-path>/3.13/bin/activate   # path shown in panel
pip install --upgrade pip
pip install -r /domains/netvisor.tomaszbyczek.pl/backend/requirements.txt
```

## 4. Environment variables (panel UI)

| Name | Value |
|---|---|
| `NETVISOR_JWT_SECRET` | `openssl rand -hex 32` (run over SSH, paste output) |

Optional later: `NETVISOR_GOOGLE_CLIENT_ID` (OAuth for the domain).

⚠️ **Panel env vars do NOT reliably reach the Passenger process on this
host (verified 2026-11-29).** The dependable channel is the backend
`.env` file: add variables to
`/domains/netvisor.tomaszbyczek.pl/backend/.env` (create it if absent)
and restart the app.

**Demo-only GA4 (release pipeline):** the `deploy` job writes
`/backend/.env.ga4` (`NETVISOR_GA4_MEASUREMENT_ID`, served by `/api/config`)
and a static `/public_html/ga4.json` (`{"ga4MeasurementId":"..."}`) from the
`GA4_MEASUREMENT_ID` GitHub secret. The frontend fetches `/ga4.json` at boot
independently of `/config` so analytics keeps working while LiteSpeed
throttles/hangs `/backend`.
Self-hosted/Docker deployments never receive either file (analytics off).

**Required since v1.15.0 — add to `/backend/.env`:**

```
NETVISOR_LOG_STDOUT=false
```

Without it, every log line also streams to stdout, which Passenger pipes
into the LiteSpeed error log (the pipe can close mid-write → BrokenPipe
spam). The file log (`logs/netvisor.log`) is unaffected by the toggle.
It now rotates by size (`NETVISOR_LOG_MAX_BYTES`, default 10 MiB, keeping
`NETVISOR_LOG_BACKUP_COUNT` default 5 backups — see the README env table);
the stdlib rotation handler is single-process, so forked Passenger workers
can at worst lose lines during a concurrent rollover.

## 5. Restart and test

Panel → **Restart** (or `mkdir -p /domains/netvisor.tomaszbyczek.pl/backend/tmp && touch /domains/netvisor.tomaszbyczek.pl/backend/tmp/restart.txt`).

```bash
# ⚠️ Passenger sub-URI check — first thing to verify:
curl -i https://netvisor.tomaszbyczek.pl/backend/health
# expect {"status":"ok"}; if 404 → Passenger didn't strip the /backend prefix
# (PATH_INFO vs SCRIPT_NAME) — fix: strip prefix in passenger_wsgi.py

curl https://netvisor.tomaszbyczek.pl/backend/api/sessions   # []
curl -I https://netvisor.tomaszbyczek.pl/                    # frontend index.html (LiteSpeed)
```

Then open `https://netvisor.tomaszbyczek.pl` — upload `test_drop.pcapng`.

## Known limitations on shared hosting (first deploy)

- **No tshark** → packet table, dissection, filters, Follow TCP Stream return 503.
  Graph, upload, stats, sessions, auth all work. Fix = Scapy fallback (TODO P11.5).
- **Upload size** — Passenger/LiteSpeed may cap request bodies; test with the small
  `test_drop.pcapng` first, then try bigger files to find the ceiling.
- **Logs** — `~/netvisor/logs/netvisor.log` (writable home dir, fine).
  Since v1.15.0 the app also writes to stdout by default — set
  `NETVISOR_LOG_STDOUT=false` in `/backend/.env` (see §4) to keep it
  file-only here. Size-based rotation bounds the file to ~60 MiB by default
  (single-process handler — forked Passenger workers can at worst drop lines
  during a concurrent rollover).

## External database (optional)

Every install defaults to a local SQLite file (`NETVISOR_DB_PATH`).
Setting `NETVISOR_DB_URL` redirects the whole app — ORM engine **and**
Alembic — to any SQLAlchemy URL (e.g. `postgresql+psycopg://...`) and
overrides the SQLite file entirely; the on-disk stores keep holding the
uploaded PCAPs, the pcapstore and the topology JSON either way.

When you'd want it: several app instances sharing one database, a
database managed (and backed up) by dedicated tooling or another team, or
keeping the web host disposable. Whether the hosting plan even offers a
reachable PostgreSQL database decides this on shared hosting — container
deployments are the natural fit (the compose file ships a commented
`db` service to uncomment, including the one-line image extension for
the psycopg driver). Shared-hosting prod keeps SQLite.

**The backup story changes with the engine:**

- **SQLite (default)** — the database IS one file: stop the app (or take
  a `sqlite3 ... ".backup"` snapshot to avoid a mid-write copy), copy
  `netvisor.db` somewhere safe, restore by copying it back. No tooling.
- **PostgreSQL (external)** — a file copy no longer applies: the data
  lives inside the database server. Back up with `pg_dump` (restore by
  piping the dump into `psql`) or the host's point-in-time snapshots.
  Whatever backs the database up now owns the restore path — verify it
  before you need it.

Moving a live install between engines, including the one-shot tool:
[Move to an external database](../netvisor-backend/README.md#move-to-an-external-database-one-shot-migration-tool).

## Rollback (pipeline era — releases deploy via `.github/workflows/release.yml`)

Every tag's GitHub Release keeps both deploy artifacts permanently
(backend `netvisor-backend-package.tar.gz` + frontend
`netvisor-frontend-dist.zip`) — they are the rollback source.

When prod is broken AFTER a deploy (failed smoke + deploy success, or the
user sees breakage), roll back to the previous tag:

1. Pick the last-known-good tag (e.g. `v1.2.2`) and download its two assets:
   `gh release download v1.2.2 --repo Byku98/Netvisor`
2. Upload them to the server over the SAME paths the deploy job uses:
   - `netvisor-frontend-dist.zip` → unzip → contents to `/public_html/`
     (keep the `.well-known/` dot-dir — easy to miss; it holds api-catalog)
   - `netvisor-backend-package.tar.gz` → extract → `src/`, `alembic/`,
     `alembic.ini`, `requirements.txt`, `pyproject.toml`,
     `passenger_wsgi.py`, `.env.example` to `/backend/`
   (FTP via File Manager or curl, as in section 2 — upload-only, never delete
   `data/`, `.env`, logs.)
3. If the rolled-back-from release added a migration, check whether the DB
   needs a downgrade (`alembic downgrade -1` from the app venv) — most
   releases won't; when unsure, ask before touching the DB.
4. Restart the app in the DirectAdmin panel, then verify:
   `curl https://netvisor.tomaszbyczek.pl/backend/health` → `{"status":"ok"}`
   and `GET /backend/api/config` shows the OLD version string (the version
   field identifies exactly which build is live).

Rollback is NEVER needed for a failed pipeline run alone — deploy only runs
after the release job succeeds, so a red pipeline never deployed anything.
