"""FastAPI application for DriftWatch."""

from __future__ import annotations

import csv
import io
import logging
import os
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Callable, Literal
from uuid import uuid4

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Path as ApiPath, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, Field, field_validator, model_validator

from app.db import get_conn, pool
from app.scoring import (
    get_representative_statement,
    invalidate_centroid_cache,
    monthly_shift,
    score_all_statements,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Run code before the first request (above yield) and at shutdown (below it)."""
    warn_about_direct_database_host()
    yield
    pool.close()


app = FastAPI(title="DriftWatch", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv("CORS_ORIGINS", "*").split(",")],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type"],
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DASHBOARD_PATH = ROOT_DIR / "dashboard.html"
EntityId = Annotated[int, ApiPath(gt=0, description="Positive entity id")]


@app.exception_handler(PoolTimeout)
async def pool_timeout_handler(_request: Request, exc: PoolTimeout) -> JSONResponse:
    logger.error("Database pool checkout timed out", exc_info=exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Database connection timed out. Check DATABASE_URL and database availability."},
    )


@app.exception_handler(psycopg.Error)
async def database_error_handler(_request: Request, exc: psycopg.Error) -> JSONResponse:
    logger.error("PostgreSQL operation failed", exc_info=exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Database operation failed. Check the service logs for details."},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": exc.errors()},
    )


@app.exception_handler(Exception)
async def unexpected_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled request error", exc_info=exc)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error. Check the service logs for details."},
    )


_rate_limit_log: defaultdict[str, list[float]] = defaultdict(list)
_redis_client: Any | None = None
_redis_checked_at = 0.0
REDIS_RECHECK_SECONDS = 30.0


def _get_redis() -> Any | None:
    """Return a reachable Redis client, or None for local fallback."""
    global _redis_client, _redis_checked_at
    now = time.monotonic()
    if _redis_client is not None:
        return _redis_client
    if now - _redis_checked_at < REDIS_RECHECK_SECONDS:
        return None

    _redis_checked_at = now
    redis_url = os.getenv("REDIS_URL", "").strip()
    if not redis_url:
        return None
    try:
        import redis

        client = redis.Redis.from_url(
            redis_url,
            socket_connect_timeout=2,
            socket_timeout=2,
            health_check_interval=30,
        )
        client.ping()
        _redis_client = client
    except Exception:
        logger.warning("Redis unavailable; using per-process rate limiting", exc_info=True)
        _redis_client = None
    return _redis_client


def client_ip(request: Request) -> str:
    """Return the first proxy-forwarded IP, or the direct peer address."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",", maxsplit=1)[0].strip()
    return request.client.host if request.client else "unknown"


def _allow_redis(client: Any, key: str, limit: int, window_seconds: int, now: float) -> bool | None:
    """Perform an atomic sliding-window check in Redis."""
    global _redis_client, _redis_checked_at
    redis_key = f"ratelimit:{key}"
    member = f"{now:.6f}:{uuid4().hex}"
    script = """
    redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
    local count = redis.call('ZCARD', KEYS[1])
    if count >= tonumber(ARGV[2]) then
        return 0
    end
    redis.call('ZADD', KEYS[1], ARGV[3], ARGV[4])
    redis.call('EXPIRE', KEYS[1], ARGV[5])
    return 1
    """
    try:
        result = client.eval(
            script,
            1,
            redis_key,
            now - window_seconds,
            limit,
            now,
            member,
            window_seconds + 1,
        )
        return bool(result)
    except Exception:
        logger.warning("Redis rate-limit check failed; using local fallback", exc_info=True)
        _redis_client = None
        _redis_checked_at = 0.0
        return None


def _allow_in_process(key: str, limit: int, window_seconds: int, now: float) -> bool:
    timestamps = [value for value in _rate_limit_log[key] if now - value < window_seconds]
    if len(timestamps) >= limit:
        _rate_limit_log[key] = timestamps
        return False
    timestamps.append(now)
    _rate_limit_log[key] = timestamps
    return True


def rate_limit(limit: int, window_seconds: int) -> Callable[[Request], None]:
    """Build a per-client, per-route rate-limit dependency."""
    if limit <= 0 or window_seconds <= 0:
        raise ValueError("rate-limit values must be positive")

    def dependency(request: Request) -> None:
        key = f"{client_ip(request)}:{request.url.path}"
        now = time.time()
        allowed: bool | None = None
        redis_client = _get_redis()
        if redis_client is not None:
            allowed = _allow_redis(redis_client, key, limit, window_seconds, now)
        if allowed is None:
            allowed = _allow_in_process(key, limit, window_seconds, now)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded: maximum {limit} requests per {window_seconds} seconds.",
                headers={"Retry-After": str(window_seconds)},
            )

    return dependency


def warn_about_direct_database_host() -> None:
    """Warn when a Supabase direct host may be unreachable from IPv4-only cloud services."""
    database_url = os.getenv("DATABASE_URL", "")
    if ".supabase.co" in database_url and "pooler.supabase.com" not in database_url:
        logger.warning(
            "DATABASE_URL uses Supabase's direct host. Use the pooler URL on IPv4-only runtimes."
        )


@app.get("/", include_in_schema=False)
def serve_dashboard() -> FileResponse:
    """Serve the single-file dashboard."""
    if not DASHBOARD_PATH.is_file():
        raise HTTPException(status_code=500, detail="dashboard.html is missing from the application image")
    return FileResponse(DASHBOARD_PATH)


@app.get("/health")
def health() -> dict[str, str]:
    """Report database and Redis reachability independently."""
    database_status = "ok"
    try:
        with get_conn() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:
        logger.warning("Health check could not reach PostgreSQL", exc_info=True)
        database_status = "unreachable"

    redis_status = "ok"
    client = _get_redis()
    if client is None:
        redis_status = "unreachable"
    else:
        try:
            client.ping()
        except Exception:
            redis_status = "unreachable"

    overall = "ok" if database_status == redis_status == "ok" else "degraded"
    return {"status": overall, "database": database_status, "redis": redis_status}


class NewEntity(BaseModel):
    """A subject plus the exact topic whose coverage should be tracked."""

    name: str = Field(min_length=1, max_length=100)
    topic: str = Field(min_length=2, max_length=200)
    anchor_text: str = Field(default="", max_length=1000)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    search_terms: list[str] = Field(default_factory=list, max_length=10)
    source_scope: Literal["coverage", "official"] = "coverage"
    official_domains: list[str] = Field(default_factory=list, max_length=20)
    history_start: date | None = None
    history_end: date | None = None

    @field_validator("name", "topic")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name and topic cannot be blank")
        return normalized

    @field_validator("anchor_text")
    @classmethod
    def normalize_anchor_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("search_terms", "aliases", "official_domains")
    @classmethod
    def normalize_search_terms(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for value in values:
            term = value.strip()
            if not term:
                continue
            if len(term) > 200:
                raise ValueError("each search term must be at most 200 characters")
            key = term.casefold()
            if key not in seen:
                seen.add(key)
                normalized.append(term)
        return normalized

    @model_validator(mode="after")
    def validate_source_scope(self) -> "NewEntity":
        if self.source_scope == "official" and not self.official_domains:
            raise ValueError("official_domains is required when source_scope is official")
        if self.history_start and self.history_end and self.history_start > self.history_end:
            raise ValueError("history_start cannot be after history_end")
        if self.history_start and self.history_start > date.today():
            raise ValueError("history_start cannot be in the future")
        return self


@app.get("/entities")
def get_entities() -> dict[str, list[dict[str, Any]]]:
    """List available entities."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, name, topic, source_scope, history_start, history_end
            FROM entities ORDER BY id
            """
        ).fetchall()
    return {
        "entities": [
            {
                "id": row[0], "name": row[1], "topic": row[2],
                "source_scope": row[3], "history_start": row[4], "history_end": row[5],
            }
            for row in rows
        ]
    }


@app.post(
    "/entities",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(limit=5, window_seconds=60))],
)
def create_entity(payload: NewEntity) -> dict[str, Any]:
    """Add one validated subject. Existing subjects are left alone."""
    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO entities
                (name, entity_type, search_terms, topic, anchor_text, aliases,
                 source_scope, official_domains, history_start, history_end)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                payload.name,
                "custom",
                payload.search_terms or [payload.topic],
                payload.topic,
                payload.anchor_text or None,
                payload.aliases,
                payload.source_scope,
                payload.official_domains,
                payload.history_start,
                payload.history_end,
            ),
        ).fetchone()
        if row is None:
            raise RuntimeError("PostgreSQL did not return the new entity id")
        conn.commit()
    return {"id": row[0], "name": payload.name, "topic": payload.topic}


@app.delete(
    "/entities/{entity_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit(limit=10, window_seconds=60))],
)
def delete_entity(entity_id: EntityId) -> None:
    """Delete one subject. Its articles go too, through ON DELETE CASCADE."""
    with get_conn() as conn:
        deleted = conn.execute(
            "DELETE FROM entities WHERE id = %s RETURNING id", (entity_id,)
        ).fetchone()
        conn.commit()
    if deleted is None:
        raise HTTPException(status_code=404, detail=f"Entity {entity_id} not found")
    invalidate_centroid_cache(entity_id)


def _entity_exists(entity_id: int) -> bool:
    with get_conn() as conn:
        return conn.execute("SELECT 1 FROM entities WHERE id = %s", (entity_id,)).fetchone() is not None


@app.get("/drift/{entity_id}")
def get_drift(entity_id: EntityId) -> dict[str, Any]:
    """Return every article plus monthly averages for the chart."""
    if not _entity_exists(entity_id):
        raise HTTPException(status_code=404, detail=f"Entity {entity_id} not found")
    results = score_all_statements(entity_id)
    return {
        "entity_id": entity_id,
        "timeline": [
            {
                "id": row[0],
                "text": row[1],
                "published_at": row[2],
                "url": row[3],
                "ingested_at": row[4],
                "narrative_shift": row[5],
                "relevance_score": row[6],
                "title": row[7],
                "source_name": row[8],
            }
            for row in results
        ],
        "monthly": [
            {"month": row[0], "average_shift": row[1], "article_count": row[2]}
            for row in monthly_shift(entity_id)
        ],
    }


@app.get("/baseline/{entity_id}")
def get_baseline(entity_id: EntityId) -> dict[str, Any]:
    """Return the stored statement closest to the centroid."""
    if not _entity_exists(entity_id):
        raise HTTPException(status_code=404, detail=f"Entity {entity_id} not found")
    row = get_representative_statement(entity_id)
    if row is None:
        return {"entity_id": entity_id, "baseline_text": None, "published_at": None}
    return {"entity_id": entity_id, "baseline_text": row[0], "published_at": row[1]}


@app.get("/export/{entity_id}")
def export_csv(entity_id: EntityId) -> StreamingResponse:
    """Download the scored timeline as UTF-8 CSV."""
    if not _entity_exists(entity_id):
        raise HTTPException(status_code=404, detail=f"Entity {entity_id} not found")
    results = score_all_statements(entity_id)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "id", "text", "published_at", "url", "ingested_at",
        "narrative_shift", "relevance_score", "title", "source_name",
    ])
    writer.writerows(results)
    response = StreamingResponse(iter([output.getvalue()]), media_type="text/csv; charset=utf-8")
    response.headers["Content-Disposition"] = f'attachment; filename="entity_{entity_id}_drift.csv"'
    return response


@app.post(
    "/trigger-ingest/{entity_id}",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit(limit=3, window_seconds=600))],
)
def trigger_ingest(entity_id: EntityId) -> dict[str, Any]:
    """Fetch, embed, and enqueue every configured search term."""
    try:
        from app.ingest import run_historical_ingestion, run_ingestion
    except Exception as exc:
        logger.exception("Could not initialize the ingestion pipeline")
        raise HTTPException(status_code=503, detail="Ingestion pipeline is unavailable") from exc

    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT search_terms, topic, history_start, history_end
            FROM entities WHERE id = %s
            """,
            (entity_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Entity {entity_id} not found")

    terms = list(row[0] or []) or [str(row[1])]

    if row[2] is not None:
        try:
            summary = run_historical_ingestion(
                terms,
                entity_id,
                start_date=row[2],
                end_date=row[3],
            )
            return {
                "entity_id": entity_id,
                "historical": True,
                "results": [
                    {
                        "query": f"{row[2]} to {row[3] or date.today()}",
                        "queued": summary["queued_batches"] > 0,
                        **summary,
                    }
                ],
            }
        except Exception as exc:
            logger.exception("Historical ingestion failed for entity %s", entity_id)
            return {
                "entity_id": entity_id,
                "historical": True,
                "results": [{"query": "historical archive", "queued": False, "error": f"{type(exc).__name__}: {exc}"}],
            }

    results: list[dict[str, Any]] = []
    for term in terms:
        try:
            queued = bool(run_ingestion(search_query=term, entity_id=entity_id))
            results.append({"query": term, "queued": queued})
        except Exception as exc:
            logger.exception("Ingestion failed for entity %s query %r", entity_id, term)
            results.append(
                {
                    "query": term,
                    "queued": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    return {"entity_id": entity_id, "results": results}

