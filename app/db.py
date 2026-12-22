"""Database engine / session wiring.

SQLAlchemy keeps the store swappable: pointing ``QUILLON_DATABASE_URL`` at a
Postgres DSN is the only change needed to move off SQLite.
"""
from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def _make_engine():
    url = get_settings().database_url
    connect_args = {}
    if url.startswith("sqlite"):
        # The queue worker and request threads both write; wait for the
        # single SQLite write lock instead of failing with "locked".
        connect_args = {"check_same_thread": False, "timeout": 30}
        # Ensure the parent directory exists for file-based SQLite.
        if url.startswith("sqlite:///./") or url.startswith("sqlite:////"):
            path = url.split("sqlite:///", 1)[1]
            parent = Path(path).parent
            if str(parent) not in ("", "."):
                os.makedirs(parent, exist_ok=True)
    # hide_parameters: DB errors must not print member data into the logs.
    engine = create_engine(
        url, connect_args=connect_args, future=True, hide_parameters=True
    )
    if url.startswith("sqlite"):
        # WAL lets reads continue while the worker is writing.
        @event.listens_for(engine, "connect")
        def _enable_wal(dbapi_conn, _):
            dbapi_conn.execute("PRAGMA journal_mode=WAL")

    return engine


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    # Import models so they register on Base.metadata before create_all.
    from . import models  # noqa: F401

    Base.metadata.create_all(bind=engine)


def get_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
