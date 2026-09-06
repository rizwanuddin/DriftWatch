"""FastAPI application for DriftWatch."""

from __future__ import annotations

import csv
import io
import logging
import os
import time
from collections import defaultdict
from pathlib import Path
from typing import Annotated, Any, Callable
from uuid import uuid4

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Path as ApiPath, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, Field, field_validator

from app.db import get_conn
from app.scoring import (
    get_representative_statement,
    invalidate_centroid_cache,
    score_all_statements,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(title="DriftWatch", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv("CORS_ORIGINS", "*").split(",")],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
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


@app.on_event("startup")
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
    """Validated payload for the one active dashboard subject."""

    name: str = Field(min_length=1, max_length=100)
    search_terms: list[str] = Field(min_length=1, max_length=10)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name cannot be blank")
        return normalized

    @field_validator("search_terms")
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
        if not normalized:
            raise ValueError("at least one non-blank search term is required")
        return normalized


@app.post("/reset", dependencies=[Depends(rate_limit(limit=10, window_seconds=60))])
def reset_all() -> dict[str, str]:
    """Delete dashboard data so the demo can start with a clean subject."""
    with get_conn() as conn:
        conn.execute("DELETE FROM drift_scores")
        conn.execute("DELETE FROM statements")
        conn.execute("DELETE FROM entities")
        conn.commit()
    invalidate_centroid_cache()
    return {"status": "cleared"}


@app.get("/entities")
def get_entities() -> dict[str, list[dict[str, Any]]]:
    """List available entities."""
    with get_conn() as conn:
        rows = conn.execute("SELECT id, name FROM entities ORDER BY id").fetchall()
    return {"entities": [{"id": row[0], "name": row[1]} for row in rows]}


@app.post(
    "/entities",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(limit=5, window_seconds=60))],
)
def create_entity(payload: NewEntity) -> dict[str, Any]:
    """Replace the current demo subject with one validated entity."""
    with get_conn() as conn:
        conn.execute("DELETE FROM drift_scores")
        conn.execute("DELETE FROM statements")
        conn.execute("DELETE FROM entities")
        row = conn.execute(
            """
            INSERT INTO entities (name, entity_type, search_terms)
            VALUES (%s, %s, %s)
            RETURNING id
            """,
            (payload.name, "custom", payload.search_terms),
        ).fetchone()
        if row is None:
            raise RuntimeError("PostgreSQL did not return the new entity id")
        conn.commit()
    invalidate_centroid_cache()
    return {"id": row[0], "name": payload.name}


def _entity_exists(entity_id: int) -> bool:
    with get_conn() as conn:
        return conn.execute("SELECT 1 FROM entities WHERE id = %s", (entity_id,)).fetchone() is not None


@app.get("/drift/{entity_id}")
def get_drift(entity_id: EntityId) -> dict[str, Any]:
    """Return the chronologically ordered drift timeline."""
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
                "drift_score": row[4],
                "ingested_at": row[5],
            }
            for row in results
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
    writer.writerow(["id", "text", "published_at", "url", "drift_score", "ingested_at"])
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
        from app.ingest import run_ingestion
    except Exception as exc:
        logger.exception("Could not initialize the ingestion pipeline")
        raise HTTPException(status_code=503, detail="Ingestion pipeline is unavailable") from exc

    with get_conn() as conn:
        row = conn.execute(
            "SELECT search_terms FROM entities WHERE id = %s", (entity_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Entity {entity_id} not found")

    terms = list(row[0] or [])
    if not terms:
        raise HTTPException(status_code=422, detail="Entity has no search terms")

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

