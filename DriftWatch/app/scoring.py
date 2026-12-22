"""Fixed-baseline narrative-shift scoring, per article and per month."""

from __future__ import annotations

import os
import threading
import time
from typing import Any

from app.db import get_conn

BASELINE_STATEMENT_COUNT = max(2, int(os.getenv("BASELINE_STATEMENT_COUNT", "5")))
CACHE_TTL_SECONDS = 5.0
_baseline_cache: dict[int, tuple[float, Any]] = {}
_cache_lock = threading.Lock()


def _validate_entity_id(entity_id: int) -> None:
    if isinstance(entity_id, bool) or not isinstance(entity_id, int) or entity_id <= 0:
        raise ValueError("entity_id must be a positive integer")


def invalidate_centroid_cache(entity_id: int | None = None) -> None:
    """Backward-compatible cache invalidator used by main.py."""
    with _cache_lock:
        if entity_id is None:
            _baseline_cache.clear()
        else:
            _baseline_cache.pop(entity_id, None)


def compute_centroid(entity_id: int) -> Any | None:
    """Return a fixed baseline from the earliest accepted statements."""
    _validate_entity_id(entity_id)
    now = time.monotonic()
    with _cache_lock:
        cached = _baseline_cache.get(entity_id)
        if cached and now - cached[0] < CACHE_TTL_SECONDS:
            return cached[1]
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT AVG(embedding)
            FROM (
                SELECT embedding
                FROM statements
                WHERE entity_id = %s
                  AND embedding IS NOT NULL
                  AND relevance_score IS NOT NULL
                ORDER BY COALESCE(published_at, ingested_at) ASC, id ASC
                LIMIT %s
            ) AS baseline_rows
            """,
            (entity_id, BASELINE_STATEMENT_COUNT),
        ).fetchone()
    baseline = row[0] if row else None
    if baseline is not None:
        with _cache_lock:
            _baseline_cache[entity_id] = (now, baseline)
    return baseline


def _topic_embedding(entity_id: int) -> Any | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT topic_embedding FROM entities WHERE id = %s", (entity_id,)
        ).fetchone()
    return row[0] if row else None


def score_all_statements(entity_id: int) -> list[tuple[Any, ...]]:
    """Return relevant articles with their distance from the early baseline."""
    _validate_entity_id(entity_id)
    baseline = compute_centroid(entity_id)
    if baseline is None:
        return []
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id,
                   raw_text,
                   published_at,
                   source_url,
                   ingested_at,
                   embedding <=> %s::vector AS narrative_shift,
                   relevance_score,
                   title,
                   source_name
            FROM statements
            WHERE entity_id = %s
              AND embedding IS NOT NULL
              AND relevance_score IS NOT NULL
            ORDER BY COALESCE(published_at, ingested_at) ASC, id ASC
            """,
            (baseline, entity_id),
        ).fetchall()
    return list(rows)


def monthly_shift(entity_id: int) -> list[tuple[Any, ...]]:
    """Return (month, average narrative shift, article count), oldest month first.

    Undated articles are left out: placing them in the month they were
    downloaded would invent a data point.
    """
    _validate_entity_id(entity_id)
    baseline = compute_centroid(entity_id)
    if baseline is None:
        return []
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT date_trunc('month', published_at AT TIME ZONE 'UTC')::date AS month,
                   AVG(embedding <=> %s::vector) AS average_shift,
                   COUNT(*) AS article_count
            FROM statements
            WHERE entity_id = %s
              AND embedding IS NOT NULL
              AND relevance_score IS NOT NULL
              AND published_at IS NOT NULL
            GROUP BY month
            ORDER BY month
            """,
            (baseline, entity_id),
        ).fetchall()
    return list(rows)


def get_representative_statement(entity_id: int) -> tuple[Any, ...] | None:
    """Return the relevant statement closest to the explicit topic anchor."""
    topic = _topic_embedding(entity_id)
    if topic is None:
        return None
    with get_conn() as conn:
        return conn.execute(
            """
            SELECT raw_text,
                   COALESCE(published_at, ingested_at) AS statement_date,
                   embedding <=> %s::vector AS distance
            FROM statements
            WHERE entity_id = %s
              AND embedding IS NOT NULL
              AND relevance_score IS NOT NULL
            ORDER BY distance ASC, id ASC
            LIMIT 1
            """,
            (topic, entity_id),
        ).fetchone()
