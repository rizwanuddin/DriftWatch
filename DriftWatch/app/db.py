"""PostgreSQL connection-pool configuration."""

from __future__ import annotations

import os
from contextlib import AbstractContextManager
from typing import Any

from dotenv import load_dotenv
from pgvector.psycopg import register_vector
from psycopg import Connection
from psycopg_pool import ConnectionPool

load_dotenv()


def _positive_float(name: str, default: float) -> float:
    """Read a positive floating-point environment setting."""
    raw = os.getenv(name, str(default))
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number, got {raw!r}") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be greater than zero")
    return value


def _positive_int(name: str, default: int) -> int:
    """Read a positive integer environment setting."""
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be greater than zero")
    return value


DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is required; copy .env.example to .env and fill it in")

POOL_TIMEOUT_SECONDS = _positive_float("DB_POOL_TIMEOUT", 8.0)
POOL_MAX_SIZE = _positive_int("DB_POOL_MAX_SIZE", 5)


def _configure_connection(conn: Connection[Any]) -> None:
    """Register pgvector and make the connection safe for PgBouncer."""
    conn.prepare_threshold = None
    register_vector(conn)
    # register_vector() queries PostgreSQL's type catalog. Pool configure
    # callbacks must return an idle connection, so finish that transaction.
    conn.commit()


pool = ConnectionPool(
    conninfo=DATABASE_URL,
    min_size=0,
    max_size=POOL_MAX_SIZE,
    timeout=POOL_TIMEOUT_SECONDS,
    max_idle=300,
    max_lifetime=1_800,
    configure=_configure_connection,
    check=ConnectionPool.check_connection,
    open=True,
)


def get_conn() -> AbstractContextManager[Connection[Any]]:
    """Return a context manager that checks out one pooled connection."""
    return pool.connection()

