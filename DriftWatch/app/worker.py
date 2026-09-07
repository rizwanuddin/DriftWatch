"""RQ worker and background persistence jobs."""

from __future__ import annotations

import logging
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Mapping, Sequence

import psycopg
import redis
from dotenv import load_dotenv
from pgvector.psycopg import register_vector
from rq import SimpleWorker

load_dotenv()
logger = logging.getLogger(__name__)

_RELATIVE_RE = re.compile(
    r"^(?:about\s+)?(?:an?|one|1|\d+)\s+"
    r"(second|minute|hour|day|week|month|year)s?\s+ago$",
    re.IGNORECASE,
)
_UNIT_SECONDS = {
    "second": 1,
    "minute": 60,
    "hour": 3_600,
    "day": 86_400,
    "week": 604_800,
    "month": 2_592_000,
    "year": 31_536_000,
}
_DATE_FORMATS = (
    "%m/%d/%Y, %I:%M %p, %z",
    "%m/%d/%Y, %I:%M %p",
    "%m/%d/%Y",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d",
    "%b %d, %Y",
    "%d %b %Y",
)


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required; copy .env.example to .env and fill it in")
    return value


def parse_serpapi_date(date_value: Any) -> datetime | None:
    """Parse absolute and relative date values returned by Google News."""
    if date_value is None:
        return None

    value = str(date_value).strip()
    if not value:
        return None

    now = datetime.now(timezone.utc)
    relative = _RELATIVE_RE.fullmatch(value)
    if relative:
        quantity_text = value.split(maxsplit=1)[0].lower()
        if quantity_text == "about":
            quantity_text = value.split(maxsplit=2)[1].lower()
        quantity = 1 if quantity_text in {"a", "an", "one"} else int(quantity_text)
        return now - timedelta(seconds=quantity * _UNIT_SECONDS[relative.group(1).lower()])

    lowered = value.lower()
    if lowered in {"just now", "today", "now"}:
        return now
    if lowered == "yesterday":
        return now - timedelta(days=1)

    cleaned = re.sub(r"\s+(UTC|GMT)$", "", value, flags=re.IGNORECASE).strip()
    for date_format in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(cleaned, date_format)
            return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    try:
        parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _embedding_list(embedding: Any) -> list[float]:
    values = embedding.tolist() if hasattr(embedding, "tolist") else list(embedding)
    if len(values) != 384:
        raise ValueError(f"expected a 384-dimensional embedding, got {len(values)}")
    return [float(value) for value in values]


def store_embeddings(
    articles: Sequence[Mapping[str, Any]],
    embeddings: Sequence[Any],
    entity_id: int = 1,
) -> int:
    """Store an article batch and return the number of newly inserted rows."""
    if isinstance(entity_id, bool) or not isinstance(entity_id, int) or entity_id <= 0:
        raise ValueError("entity_id must be a positive integer")
    if len(articles) != len(embeddings):
        raise ValueError("articles and embeddings must contain the same number of items")
    if not articles:
        return 0

    inserted = 0
    with psycopg.connect(_required_env("DATABASE_URL"), prepare_threshold=None) as conn:
        register_vector(conn)
        with conn.cursor() as cursor:
            cursor.execute("SELECT 1 FROM entities WHERE id = %s", (entity_id,))
            if cursor.fetchone() is None:
                logger.warning("Skipping stale job because entity %s no longer exists", entity_id)
                return 0

            for article, embedding in zip(articles, embeddings, strict=True):
                if not isinstance(article, Mapping):
                    logger.warning("Skipping malformed article: %r", article)
                    continue

                title = str(article.get("title") or "").strip()
                snippet = str(article.get("snippet") or "").strip()
                source = article.get("source")
                source_name = (
                    str(source.get("name") or "").strip()
                    if isinstance(source, Mapping)
                    else str(source or "").strip()
                ) or None
                relevance_score = float(article.get("_relevance_score", 0.0))
                narrative_stage = str(article.get("_narrative_stage") or "neutral")
                if narrative_stage not in {
                    "promised", "delayed", "delivered", "opposed", "adopted", "neutral"
                }:
                    narrative_stage = "neutral"
                raw_text = " ".join(part for part in (title, snippet) if part)
                if not raw_text:
                    logger.warning("Skipping article with no usable text")
                    continue

                source_url = str(article.get("link") or "").strip() or None
                published_at = parse_serpapi_date(article.get("date"))
                vector = _embedding_list(embedding)

                cursor.execute(
                    """
                    INSERT INTO statements
                        (entity_id, source_url, raw_text, embedding, published_at,
                         title, snippet, source_name, relevance_score, narrative_stage)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                    RETURNING id
                    """,
                    (
                        entity_id, source_url, raw_text, vector, published_at,
                        title or None, snippet or None, source_name, relevance_score,
                        narrative_stage,
                    ),
                )
                if cursor.fetchone() is not None:
                    inserted += 1

    logger.info("Stored %s of %s articles for entity %s", inserted, len(articles), entity_id)
    return inserted


def _serve_health_port() -> None:
    """Expose a tiny health endpoint when a platform provides PORT."""
    raw_port = os.getenv("PORT", "").strip()
    if not raw_port:
        return
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise RuntimeError(f"PORT must be an integer, got {raw_port!r}") from exc
    if not 1 <= port <= 65_535:
        raise RuntimeError("PORT must be between 1 and 65535")

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True, name="health-server").start()


def start_worker() -> None:
    """Start the non-forking RQ worker."""
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    _serve_health_port()
    redis_connection = redis.Redis.from_url(
        _required_env("REDIS_URL"),
        socket_connect_timeout=5,
        socket_timeout=5,
        health_check_interval=30,
    )
    redis_connection.ping()
    logger.info("DriftWatch worker is running")
    SimpleWorker(["default"], connection=redis_connection).work()


if __name__ == "__main__":
    start_worker()
