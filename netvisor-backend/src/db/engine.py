"""SQLAlchemy engine and session factory.

Engine selection (issue #2): NETVISOR_DB_URL redirects the whole app
(ORM engine AND alembic) to an external database URL; unset keeps the
zero-config local SQLite file. alembic/env.py imports database_url()
and is_sqlite_url() from here so both sides can never drift apart.
"""

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from src.config import settings


def database_url() -> str:
    """The database URL the app should talk to.

    - NETVISOR_DB_URL set: returned VERBATIM (any SQLAlchemy dialect -
      the dialect decides the engine).
    - unset: the local SQLite fallback (current zero-config behavior).
    """
    if settings.db_url:
        return settings.db_url
    return f"sqlite:///{settings.db_path}"


def is_sqlite_url(url: str) -> bool:
    """True when the URL's dialect is any sqlite backend.

    Shared by the two sqlite-only knobs: check_same_thread (ORM engine)
    and render_as_batch (alembic ALTER TABLE workaround in env.py).
    """
    return make_url(url).get_backend_name() == "sqlite"


def engine_connect_args(url: str) -> dict:
    """connect_args for create_engine(url) - dialect-conditional.

    SQLite needs check_same_thread=False for FastAPI's thread pool;
    server dialects must not receive that kwarg (their DBAPI connect()
    would reject it with a TypeError).
    """
    if is_sqlite_url(url):
        return {"check_same_thread": False}
    return {}


def build_engine(url: str | None = None) -> Engine:
    """Create the app engine for `url` (default: the resolved database URL)."""
    resolved = url if url is not None else database_url()
    return create_engine(
        resolved,
        echo=False,
        connect_args=engine_connect_args(resolved),
    )


engine = build_engine()

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db():
    """FastAPI dependency — yields a DB session, auto-closes."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
