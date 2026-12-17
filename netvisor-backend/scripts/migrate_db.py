"""One-shot NetVisor database migration tool (issue #3).

Moves a live NetVisor database between SQLAlchemy backends -- typically
from the default local SQLite file to an external database selected via
NETVISOR_DB_URL (issue #2) -- without losing users, sessions or AI data.

Usage (from netvisor-backend/, the app venv active):

    python scripts/migrate_db.py --to <sqlalchemy-url> [--from <url>]
                                 [--dry-run] [--force]

- Source (default): the local SQLite file (NETVISOR_DB_PATH / data/netvisor.db).
  Pass --from <url> to migrate from any other SQLAlchemy URL instead.
- Target: --to <url>, or NETVISOR_DB_URL from the environment / .env when
  --to is omitted.

Steps:
  1. Schema: 'alembic upgrade head' is run against the TARGET URL through
     the repo's own alembic.ini / env.py funnel (the exact code path app
     startup uses), so the tool can never drift from app migrations.
  2. Rows: every table is copied parents-first (Base.metadata.sorted_tables
     FK dependency order) with ONE transaction per table, so FK constraints
     hold on every dialect without disabling enforcement. alembic_version
     is copied last (guarded: the source must already be at the repo's
     alembic head revision -- see the guard below).
  3. Verify: per-table row counts (source vs target), a full-column spot
     check of one known row, a byte-for-byte check of the encrypted
     personal-key column, and the target's alembic stamp.
  4. Report: an ASCII summary table.

NOT copied: files on disk (data/pcaps, data/pcapstore, data/topology,
capture chunks, encryption keys). Only the database moves -- file paths
are separate NETVISOR_* settings on the new deployment. Stop the NetVisor
backend (or stop serving traffic from the source URL) while running this
tool: the copy is transaction-per-table, not one global snapshot.

Encrypted columns are copied byte-for-byte and are NOT re-encrypted:
user_llm_keys.api_key_encrypted (Fernet) decrypts on the target with the
SAME NETVISOR_ENCRYPTION_KEY (or data/encryption.key). Copy that secret to
the new deployment or stored personal keys become undecryptable.

Idempotency: a run refuses to write to a target whose app tables already
hold rows unless --force is passed (then every table is cleared in reverse
FK order before copying). --dry-run counts and reports without writing.

Timestamps: SQLite stores datetime values as naive UTC components (the app
writes datetime.now(UTC)). Naive datetimes are tagged UTC before the insert
so server dialects (PostgreSQL timestamptz) receive the correct instant;
for sqlite targets this is byte-identical to what a naive copy would write.
Set the target database's timezone to UTC for the values to read back as
stored.

PostgreSQL sequences: copied rows carry their explicit ids, so integer
autoincrement sequences would keep their pre-copy values and the first new
insert on the target would collide. After copying, the tool resets pg
sequences (best effort, PostgreSQL dialects only) to max(id) per table.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
# The script must import the src/ tree it ships with, not whatever an
# editable install (or another checkout on sys.path) would provide: this
# keeps NETVISOR_DB_URL/.env semantics local to the deployment the script
# belongs to.
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import sqlalchemy  # noqa: E402
from sqlalchemy import select, text  # noqa: E402

from src.config import settings  # noqa: E402
from src.db.engine import build_engine  # noqa: E402
from src.db.models import Base  # noqa: E402


class MigrationError(Exception):
    """Fatal migration problem -- the message is operator-facing."""


def alembic_ini_path() -> Path:
    """The repo's alembic.ini (script_location resolves via %(here)s)."""
    return settings.base_dir / "alembic.ini"


def alembic_head_revision() -> str:
    """The head revision according to the repo's migration scripts."""
    from alembic.config import Config as AlembicConfig
    from alembic.script import ScriptDirectory

    head = ScriptDirectory.from_config(AlembicConfig(str(alembic_ini_path()))).get_current_head()
    if head is None:
        raise MigrationError("no alembic head revision found in the repo")
    return head


def ensure_schema_at(url: str) -> None:
    """Run 'alembic upgrade head' against `url` via the repo's env.py funnel.

    alembic/env.py resolves the database URL from src.config.settings (the
    same singleton app startup and the CLI use), so this temporarily pins
    settings.db_url to `url` and restores it afterwards. Deterministic in a
    fresh process AND in-process (tests call this helper directly).
    """
    from alembic.config import Config as AlembicConfig

    from alembic import command

    previous = settings.db_url
    settings.db_url = url
    try:
        cfg = AlembicConfig(str(alembic_ini_path()))
        # Tell env.py to skip fileConfig(): applying alembic's logging
        # config in-process would clobber the caller's logging.
        cfg.attributes["in_process"] = True
        command.upgrade(cfg, "head")
    finally:
        settings.db_url = previous


def resolve_urls(args: argparse.Namespace) -> tuple[str, str]:
    """Resolve the (source, target) URLs from the flags + settings.

    Default source: the local SQLite file (NETVISOR_DB_PATH / default).
    Default target: NETVISOR_DB_URL (settings.db_url) when set.
    """
    target_url = (args.to or settings.db_url or "").strip()
    if not target_url:
        raise MigrationError(
            "no target database: pass --to <sqlalchemy-url> or set NETVISOR_DB_URL"
        )
    source_url = (args.from_url or "").strip() or f"sqlite:///{settings.db_path}"
    if source_url == target_url:
        # String compare only: a URL equivalent modulo percent-encoding or
        # path form would evade this guard -- the non-empty refusal below
        # still saves the target unless --force is passed.
        raise MigrationError("source and target are the same database URL")
    source_url_obj = sqlalchemy.make_url(source_url)
    if source_url_obj.get_backend_name() == "sqlite":
        db_file = source_url_obj.database
        if db_file and not Path(db_file).exists():
            raise MigrationError(
                f"source SQLite file not found: {db_file} (run the backend "
                "once to create it, or pass --from <sqlalchemy-url>)"
            )
    return source_url, target_url


def _ordered_app_tables() -> list[sqlalchemy.Table]:
    """All app tables in FK dependency order (parents first).

    Derived from the models' metadata, NOT a hardcoded list, so new tables
    cannot drift out of the tool. alembic_version is handled separately.
    """
    return list(Base.metadata.sorted_tables)


def _count_rows(conn: sqlalchemy.Connection, table: sqlalchemy.Table) -> int:
    return int(conn.execute(select(sqlalchemy.func.count()).select_from(table)).scalar_one())


def _table_names(engine: sqlalchemy.Engine) -> set[str]:
    return set(sqlalchemy.inspect(engine).get_table_names())


def _stamp_of(conn: sqlalchemy.Connection) -> str | None:
    """The connection's alembic_version row, or None when the table is absent."""
    if "alembic_version" not in _table_names(conn.engine):
        return None
    rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
    return rows[0][0] if rows else None


def _ensure_sqlite_parent_dir(url: str) -> None:
    """alembic does not create the target file's parent directory."""
    url_obj = sqlalchemy.make_url(url)
    if url_obj.get_backend_name() == "sqlite":
        db_file = url_obj.database
        if db_file and db_file != ":memory:":
            Path(db_file).parent.mkdir(parents=True, exist_ok=True)


def _tag_naive_utc(col: sqlalchemy.Column, value: object) -> object:
    """Normalize a naive datetime to UTC (see module docstring)."""
    if (
        value is not None
        and isinstance(col.type, sqlalchemy.DateTime)
        and isinstance(value, datetime)
        and value.tzinfo is None
    ):
        return value.replace(tzinfo=UTC)
    return value


def _txn(conn: sqlalchemy.Connection):
    """Explicit transaction on a connection that may hold a stale reader.

    Counts and inspection reads leave a SQLAlchemy autobegin transaction
    open on the connection; commit the reader (reads only -- nothing to
    lose) before starting the writer transaction.
    """
    if conn.in_transaction():
        conn.commit()
    return conn.begin()


def _copy_rows(
    src_conn: sqlalchemy.Connection,
    tgt_conn: sqlalchemy.Connection,
    src_table: sqlalchemy.Table,
    tgt_table: sqlalchemy.Table,
    *,
    clear: bool = False,
) -> int:
    """Copy one table's rows inside ONE target transaction.

    clear=True empties the target table first (used when the target table
    may already hold rows); delete+insert share the same transaction so a
    failed run never leaves a half-cleared table.
    """
    rows = [dict(r) for r in src_conn.execute(select(src_table)).mappings()]
    with _txn(tgt_conn):
        if clear:
            tgt_conn.execute(tgt_table.delete())
        if rows:
            payload = [
                {c.name: _tag_naive_utc(c, row[c.name]) for c in tgt_table.columns}
                for row in rows
            ]
            tgt_conn.execute(tgt_table.insert(), payload)
    return len(rows)


def _reset_pg_sequences(
    tgt_conn: sqlalchemy.Connection, tables: list[sqlalchemy.Table]
) -> list[str]:
    """Reset PostgreSQL autoincrement sequences to max(id) post-copy.

    Copied rows carry explicit ids; without this the next app insert on the
    target would collide with a copied row. Best effort by design: it runs
    only on PostgreSQL dialects and is skipped when a sequence is absent.
    """
    if sqlalchemy.make_url(tgt_conn.engine.url).get_backend_name() != "postgresql":
        return []
    reset: list[str] = []
    with _txn(tgt_conn):
        for table in tables:
            pk_cols = list(table.primary_key.columns)
            if len(pk_cols) != 1 or not isinstance(pk_cols[0].type, sqlalchemy.Integer):
                continue
            col = pk_cols[0]
            max_id = tgt_conn.execute(
                text(f'SELECT MAX("{col.name}") FROM "{table.name}"')
            ).scalar()
            if max_id is None:
                tgt_conn.execute(
                    text("SELECT setval(pg_get_serial_sequence(:t, :c), 1, false)"),
                    {"t": table.name, "c": col.name},
                )
            else:
                tgt_conn.execute(
                    text("SELECT setval(pg_get_serial_sequence(:t, :c), :m, true)"),
                    {"t": table.name, "c": col.name, "m": max_id},
                )
            reset.append(table.name)
    return reset


def _dt_key(value: datetime) -> str:
    """Compare datetimes by instant (naive values are stored as UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC).isoformat()
    return value.astimezone(UTC).isoformat()


def _norm(col: sqlalchemy.Column, value: object) -> object:
    """Normalize one column value for a cross-dialect spot check."""
    if isinstance(value, datetime):
        return _dt_key(value)
    return value


def _row_matches(table: sqlalchemy.Table, src_row: dict, tgt_row: dict) -> list[str]:
    """Full-column comparison of one copied row; returns mismatched names."""
    mismatches: list[str] = []
    for col in table.columns:
        left = _norm(col, src_row[col.name])
        right = _norm(col, tgt_row[col.name])
        if left != right:
            mismatches.append(col.name)
    return mismatches


def _spot_check_row(
    src_conn: sqlalchemy.Connection,
    tgt_conn: sqlalchemy.Connection,
    table: sqlalchemy.Table,
) -> tuple[str | None, list[str]]:
    """Fetch the first source row (by PK) and compare it to the target copy.

    Returns (pk label or None when the table is empty, mismatched columns).
    """
    pk_cols = list(table.primary_key.columns)
    ordered = select(table).order_by(*[table.c[c.name] for c in pk_cols]).limit(1)
    src_row = src_conn.execute(ordered).mappings().first()
    if src_row is None:
        return None, []
    where = [table.c[c.name] == src_row[c.name] for c in pk_cols]
    tgt_row = tgt_conn.execute(select(table).where(*where)).mappings().first()
    if tgt_row is None:
        return (
            ",".join(str(src_row[c.name]) for c in pk_cols),
            ["<row missing on target>"],
        )
    return (
        ",".join(str(src_row[c.name]) for c in pk_cols),
        _row_matches(table, dict(src_row), dict(tgt_row)),
    )


def _print_summary(
    title: str, rows: list[tuple[str, int | str, int | str, int | str, str]]
) -> None:
    print()
    print(title)
    print("-" * 60)
    print(f"{'table':<26}{'source':>8}{'target':>8}{'copied':>8}{'status':>8}")
    print("-" * 60)
    for name, s, t, c, status in rows:
        print(f"{name:<26}{s:>8}{t:>8}{c:>8}{status:>8}")
    print("-" * 60)


def run_migration(
    source_url: str,
    target_url: str,
    *,
    force: bool = False,
    dry_run: bool = False,
) -> bool:
    """Run the migration and print the ASCII report.

    Raises MigrationError on refusals, guard failures and verification
    mismatches. Returns True on success (and on an honest dry-run report).
    """
    if source_url == target_url:
        # String compare only: a URL equivalent modulo percent-encoding or
        # path form would evade this guard -- the non-empty refusal below
        # still saves the target unless --force is passed.
        raise MigrationError("source and target are the same database URL")
    source_engine = build_engine(source_url)
    target_engine = build_engine(target_url)
    try:
        _ensure_sqlite_parent_dir(target_url)
        head = alembic_head_revision()

        with source_engine.connect() as src_conn:
            src_tables = _table_names(source_engine)
            app_tables = _ordered_app_tables()
            src_counts = {
                t.name: _count_rows(src_conn, t) if t.name in src_tables else 0
                for t in app_tables
            }
            total_rows = sum(src_counts.values())

            # Guard: the source must be at the repo's alembic head. The app
            # auto-migrates at startup (issue #7), so this is the normal
            # case. It fires UPFRONT for populated AND empty sources alike:
            # copying a stale stamp onto the target (which was just created
            # at head) would only be caught by the late verification, after
            # Step 1 (schema) and Step 2 (copy) already ran.
            stamp = _stamp_of(src_conn)
            if stamp is not None and stamp != head:
                raise MigrationError(
                    f"source is not at alembic head (stamped: {stamp}, "
                    f"head: {head}). Run the NetVisor backend once against "
                    "this source (it auto-migrates at startup) or run "
                    "'alembic upgrade head' against it, then re-run this tool."
                )
            if stamp is None and total_rows > 0:
                raise MigrationError(
                    "source has rows but no alembic_version stamp -- its "
                    "provenance is unknown; migrate it with the backend "
                    "first (start the backend once against it)."
                )

            print("NetVisor one-shot DB migration")
            print(f"Source: {source_url}")
            print(f"Target: {target_url}")
            print(f"Mode:   {'dry-run (no writes)' if dry_run else 'copy'}")
            print(f"Source state: {total_rows} app row(s) in the app tables")

            if dry_run:
                # Read-only target probe: reachability + existing rows.
                with target_engine.connect() as probe:
                    probe_meta = sqlalchemy.MetaData()
                    probe_rows = 0
                    for name in _table_names(target_engine) - {"alembic_version"}:
                        probe_rows += _count_rows(
                            probe,
                            sqlalchemy.Table(name, probe_meta, autoload_with=probe),
                        )
                if probe_rows:
                    print(
                        f"Target state: holds {probe_rows} app row(s) -> the real "
                        "run would REFUSE; pass --force to overwrite."
                    )
                else:
                    print(
                        "Target state: empty (or absent schema) -> the real run "
                        "would proceed."
                    )
                print(
                    f"Plan: alembic upgrade head on the target, then copy "
                    f"{total_rows} row(s) across {len(app_tables)} tables "
                    "(parents first, one transaction per table), then verify."
                )
                return True

            print("Step 1: ensuring target schema (alembic upgrade head) ...")
            ensure_schema_at(target_url)
            print(f"        done (target stamped at head {head})")

            with target_engine.connect() as tgt_conn:
                tgt_by_name = {t.name: t for t in app_tables}
                version_table = None
                if "alembic_version" in _table_names(target_engine):
                    version_table = sqlalchemy.Table(
                        "alembic_version",
                        sqlalchemy.MetaData(),
                        autoload_with=tgt_conn,
                    )

                # Idempotency: refuse a non-empty target (app tables only --
                # a stamped-but-empty schema is the normal issue #2 workflow:
                # the app ran once against NETVISOR_DB_URL, zero app rows).
                tgt_empty = all(
                    _count_rows(tgt_conn, tgt_by_name[t.name]) == 0 for t in app_tables
                )
                if not tgt_empty and not force:
                    raise MigrationError(
                        f"refusing to overwrite a non-empty target ({target_url}):"
                        " pass --force to clear it first."
                    )
                if not tgt_empty:
                    print(
                        "Step 1b: clearing the non-empty target "
                        "(--force, reverse FK order) ..."
                    )
                    for t in reversed(app_tables):
                        with _txn(tgt_conn):
                            tgt_conn.execute(tgt_by_name[t.name].delete())
                    if version_table is not None:
                        with _txn(tgt_conn):
                            tgt_conn.execute(version_table.delete())

                print(
                    "Step 2: copying rows table by table "
                    "(parents first, one transaction per table) ..."
                )
                summary: list[tuple[str, int | str, int | str, int | str, str]] = []
                copied_total = 0
                for t in app_tables:
                    copied = 0
                    if t.name in src_tables:
                        copied = _copy_rows(src_conn, tgt_conn, t, tgt_by_name[t.name])
                        copied_total += copied
                    summary.append(
                        (
                            t.name,
                            src_counts[t.name],
                            _count_rows(tgt_conn, tgt_by_name[t.name]),
                            copied,
                            "OK",
                        )
                    )
                print(f"        {copied_total} rows copied in this pass")

                if stamp is not None and version_table is not None:
                    src_version = sqlalchemy.Table(
                        "alembic_version",
                        sqlalchemy.MetaData(),
                        autoload_with=src_conn,
                    )
                    copied = _copy_rows(
                        src_conn, tgt_conn, src_version, version_table, clear=True
                    )
                    summary.append(
                        (
                            "alembic_version",
                            _count_rows(src_conn, src_version),
                            _count_rows(tgt_conn, version_table),
                            copied,
                            "OK",
                        )
                    )
                else:
                    summary.append(("alembic_version", "n/a", "n/a", 0, "SKIP"))

                reset = _reset_pg_sequences(tgt_conn, app_tables)
                if reset:
                    print(f"        reset PostgreSQL sequences for: {', '.join(reset)}")

            # Step 3: verification (fresh connections, fresh reflection).
            print("Step 3: verifying ...")
            fail: list[str] = []
            count_mismatch: set[str] = set()
            spot_mismatch: set[str] = set()
            with source_engine.connect() as vsrc, target_engine.connect() as vtgt:
                vsrc_tables = _table_names(source_engine)
                vtgt_tables = _table_names(target_engine)
                vmeta = sqlalchemy.MetaData()
                # One reflected table per side, keyed by name; the source-side
                # reflection is dialect-agnostic and reused for both engines.
                vtables: dict[str, sqlalchemy.Table] = {}
                for name, *_rest in summary:
                    if name not in vsrc_tables or name not in vtgt_tables:
                        continue
                    if name not in vtables:
                        vtables[name] = sqlalchemy.Table(name, vmeta, autoload_with=vsrc)
                    tgt_table = sqlalchemy.Table(
                        name, sqlalchemy.MetaData(), autoload_with=vtgt
                    )
                    src_count = _count_rows(vsrc, vtables[name])
                    tgt_count = _count_rows(vtgt, tgt_table)
                    if src_count != tgt_count:
                        count_mismatch.add(name)
                        fail.append(
                            f"{name}: source {src_count} != target {tgt_count}"
                        )
                # Spot check: first populated table in FK order.
                checked = False
                for t in app_tables:
                    if src_counts[t.name] == 0:
                        continue
                    pk, mismatches = _spot_check_row(vsrc, vtgt, vtables[t.name])
                    if mismatches:
                        spot_mismatch.add(t.name)
                        fail.append(
                            f"{t.name}: spot check of row pk={pk} failed on "
                            f"columns {', '.join(mismatches)}"
                        )
                    else:
                        print(f"        spot check: {t.name} row pk={pk} matches")
                    checked = True
                    break
                if not checked:
                    print("        source holds no rows: nothing to spot check")
                # Encrypted-column byte check: every copied personal key must
                # be the exact source token (no re-encryption anywhere) --
                # independent of which table the spot check landed on.
                if src_counts.get("user_llm_keys", 0) > 0 and "user_llm_keys" in vtables:
                    keys_col = vtables["user_llm_keys"].c.api_key_encrypted
                    key_order = vtables["user_llm_keys"].c.user_id
                    src_keys = vsrc.execute(
                        select(keys_col).order_by(key_order)
                    ).scalars().all()
                    tgt_keys = vtgt.execute(
                        select(keys_col).order_by(key_order)
                    ).scalars().all()
                    if src_keys != tgt_keys:
                        fail.append(
                            "user_llm_keys.api_key_encrypted: copied values "
                            "are not byte-for-byte identical"
                        )
                    else:
                        print(
                            "        encrypted column check: "
                            f"{len(src_keys)} api_key_encrypted value(s) "
                            "byte-for-byte identical"
                        )
                tgt_stamp = _stamp_of(vtgt)
                if tgt_stamp is not None and tgt_stamp != head:
                    fail.append(f"target alembic stamp {tgt_stamp} != head {head}")
            # Mark every verified-bad table in ONE pass over the union set
            # (count mismatches + the spot-checked table's spot mismatch).
            if count_mismatch or spot_mismatch:
                summary = [
                    (n, s, t, c, "FAIL" if n in count_mismatch | spot_mismatch else st)
                    for (n, s, t, c, st) in summary
                ]

            if fail:
                _print_summary("Migration summary (VERIFY FAILED)", summary)
                raise MigrationError("verification failed: " + "; ".join(fail))

            _print_summary("Migration summary", summary)
            print(
                "Only the database moved: files (pcaps, pcapstore, topology, "
                "capture chunks) stay on disk -- point the new deployment's "
                "NETVISOR_* path settings at them separately. Personal keys "
                "decrypt with the SAME NETVISOR_ENCRYPTION_KEY as before."
            )
            print("Result: SUCCESS")
            return True
    finally:
        source_engine.dispose()
        target_engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "One-shot NetVisor database migration (issue #3): copy the local "
            "SQLite (or any --from URL) into an external target database."
        )
    )
    parser.add_argument(
        "--to",
        metavar="URL",
        help=(
            "target SQLAlchemy URL (default: NETVISOR_DB_URL from the "
            "environment / .env when set)"
        ),
    )
    parser.add_argument(
        "--from",
        dest="from_url",
        metavar="URL",
        help=(
            "source SQLAlchemy URL (default: the local SQLite file, "
            "NETVISOR_DB_PATH / data/netvisor.db)"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="count and report what would be copied without writing anything",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "allow overwriting a non-empty target (tables are cleared in "
            "reverse FK order first)"
        ),
    )
    args = parser.parse_args(argv)

    try:
        source_url, target_url = resolve_urls(args)
        ok = run_migration(source_url, target_url, force=args.force, dry_run=args.dry_run)
    except MigrationError as exc:
        print(f"[ERROR] {exc}")
        return 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())