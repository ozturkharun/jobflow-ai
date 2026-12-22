"""Database engine and session management (SQLite & PostgreSQL compatible)."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

DEFAULT_DATABASE_URL = "sqlite:///./data/app.db"


def get_database_url() -> str:
    """Resolve DATABASE_URL from environment with SQLite local default."""
    load_dotenv()
    return os.getenv("DATABASE_URL") or DEFAULT_DATABASE_URL


def _ensure_sqlite_dir(database_url: str) -> None:
    """Create parent directory for file-based SQLite databases if missing."""
    prefix = "sqlite:///"
    if not database_url.startswith(prefix):
        return
    raw_path = database_url[len(prefix) :]
    if not raw_path or raw_path == ":memory:" or raw_path.startswith("file::memory:"):
        return
    db_path = Path(raw_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(database_url: str | None = None) -> Engine:
    """Create a SQLAlchemy Engine configured for SQLite or PostgreSQL."""
    url = database_url or get_database_url()
    if url.startswith("sqlite"):
        _ensure_sqlite_dir(url)
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False},
            future=True,
        )

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=15000")
            cursor.close()

        return engine

    return create_engine(url, pool_pre_ping=True, future=True)


def get_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Return a configured sessionmaker bound to the given or default engine."""
    bound_engine = engine or create_db_engine()
    return sessionmaker(bind=bound_engine, autoflush=False, expire_on_commit=False)


def get_db(engine: Engine | None = None) -> Generator[Session, None, None]:
    """Yield a database session and ensure it closes after use."""
    session_factory = get_session_factory(engine)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
