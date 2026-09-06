"""Centroid calculation and semantic-drift scoring."""

from __future__ import annotations

import threading
import time
from typing import Any

from app.db import get_conn

CENTROID_CACHE_TTL_SECONDS = 5.0
_centroid_cache: dict[int, tuple[float, Any]] = {}
_cache_lock = threading.Lock()


def _validate_entity_id(entity_id: int) -> None:
    if isinstance(entity_id, bool) or not isinstance(entity_id, int) or entity_id <= 0:
        raise ValueError("entity_id must be a positive integer")


def invalidate_centroid_cache(entity_id: int | None = None) -> None:
    """Clear one cached centroid, or every centroid when entity_id is None."""
    with _cache_lock:
        if entity_id is None:
            _centroid_cache.clear()
        else:
            _centroid_cache.pop(entity_id, None)


def compute_centroid(entity_id: int) -> Any | None:
    """Return the average stored embedding for an entity."""
    _validate_entity_id(entity_id)
    now = time.monotonic()

    with _cache_lock:
        cached = _centroid_cache.get(entity_id)
        if cached and now - cached[0] < CENTROID_CACHE_TTL_SECONDS:
            return cached[1]

    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT AVG(embedding)
            FROM statements
            WHERE entity_id = %s AND embedding IS NOT NULL
            """,
            (entity_id,),
        ).fetchone()

    centroid = row[0] if row else None
    if centroid is not None:
        with _cache_lock:
            _centroid_cache[entity_id] = (now, centroid)
    return centroid


def score_all_statements(entity_id: int) -> list[tuple[Any, ...]]:
    """Score every statement against the entity's current centroid."""
    centroid = compute_centroid(entity_id)
    if centroid is None:
        return []

    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id,
                   raw_text,
                   published_at,
                   source_url,
                   embedding <=> %s::vector AS drift_score,
                   ingested_at
            FROM statements
            WHERE entity_id = %s AND embedding IS NOT NULL
            ORDER BY COALESCE(published_at, ingested_at) ASC, id ASC
            """,
            (centroid, entity_id),
        ).fetchall()
    return list(rows)


def get_representative_statement(entity_id: int) -> tuple[Any, ...] | None:
    """Return the statement closest to the entity's centroid."""
    centroid = compute_centroid(entity_id)
    if centroid is None:
        return None

    with get_conn() as conn:
        return conn.execute(
            """
            SELECT raw_text,
                   COALESCE(published_at, ingested_at) AS statement_date,
                   embedding <=> %s::vector AS distance
            FROM statements
            WHERE entity_id = %s AND embedding IS NOT NULL
            ORDER BY distance ASC, id ASC
            LIMIT 1
            """,
            (centroid, entity_id),
        ).fetchone()

