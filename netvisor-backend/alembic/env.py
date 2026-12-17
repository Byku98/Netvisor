"""Alembic environment configuration."""

from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from src.db.engine import database_url, is_sqlite_url
from src.db.models import Base

# this is the Alembic Config object
config = context.config

# Set the database URL from the SAME setting the ORM engine uses
# (NETVISOR_DB_URL, issue #2): set -> the external URL verbatim; unset ->
# the local sqlite fallback. Re-executed on every alembic command, so the
# URL is always resolved live from src.config.settings.
# set_main_option routes through configparser interpolation, so a literal
# '%' (e.g. a percent-encoded password like https://...:%40host) would
# raise InterpolationSyntaxError on the alembic path while the ORM honors
# the same URL — escape it back to verbatim ('%%' decodes to '%').
_db_url = database_url()
config.set_main_option("sqlalchemy.url", _db_url.replace("%", "%%"))

# Batch mode is the SQLite ALTER TABLE workaround: render_as_batch is
# only for sqlite dialects (on server dialects it would force pointless
# table re-creation instead of in-place ALTERs).
RENDER_AS_BATCH = is_sqlite_url(_db_url)

# Interpret the config file for Python logging. Skipped when alembic runs
# IN-PROCESS (src/db/migrations.py sets the "in_process" attribute):
# fileConfig() would reconfigure the root logger and disable the app's
# netvisor.* loggers. Standalone CLI runs still get the ini logging config.
if config.config_file_name is not None and not config.attributes.get("in_process", False):
    fileConfig(config.config_file_name)

# Import all models so Alembic can detect them for autogenerate
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (generates SQL without connecting)."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=RENDER_AS_BATCH,  # Required for SQLite ALTER TABLE support
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode (connects to the database)."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=RENDER_AS_BATCH,  # Required for SQLite ALTER TABLE support
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
