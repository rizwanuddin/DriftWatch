"""Fetch news, reject off-topic results, embed, and queue persistence."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse

import psycopg
import redis
import requests
from dotenv import load_dotenv
from rq import Queue, Retry
from sentence_transformers import SentenceTransformer

from app.db import get_conn
from app.worker import parse_serpapi_date, store_embeddings

load_dotenv()
logger = logging.getLogger(__name__)

MODEL_NAME = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
SERPAPI_URL = "https://serpapi.com/search.json"
TOPIC_RELEVANCE_THRESHOLD = float(os.getenv("TOPIC_RELEVANCE_THRESHOLD", "0.35"))
SERPAPI_REQUEST_DELAY_SECONDS = float(os.getenv("SERPAPI_REQUEST_DELAY_SECONDS", "0.35"))
_model: SentenceTransformer | None = None
_queue: Queue | None = None
_init_lock = threading.Lock()


class IngestionError(RuntimeError):
    """Raised when an external ingestion dependency fails."""


@dataclass(frozen=True)
class EntityConfig:
    entity_id: int
    name: str
    topic: str
    anchor_text: str
    aliases: tuple[str, ...]
    source_scope: str
    official_domains: tuple[str, ...]


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise IngestionError(f"{name} is required; add it to your .env file")
    return value


def _get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        with _init_lock:
            if _model is None:
                logger.info("Loading embedding model %s", MODEL_NAME)
                _model = SentenceTransformer(MODEL_NAME)
    return _model


def _get_queue() -> Queue:
    global _queue
    if _queue is None:
        with _init_lock:
            if _queue is None:
                connection = redis.Redis.from_url(
                    _required_env("REDIS_URL"),
                    socket_connect_timeout=5,
                    socket_timeout=5,
                    health_check_interval=30,
                )
                connection.ping()
                _queue = Queue("default", connection=connection)
    return _queue


def load_entity_config(entity_id: int) -> EntityConfig:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, name, topic, anchor_text, aliases,
                   source_scope, official_domains
            FROM entities
            WHERE id = %s
            """,
            (entity_id,),
        ).fetchone()
    if row is None:
        raise IngestionError(f"Entity {entity_id} does not exist")
    if not row[2] or not str(row[2]).strip():
        raise IngestionError(
            "This subject has no tracked topic. Apply migration 003 and create it again."
        )
    return EntityConfig(
        entity_id=int(row[0]),
        name=str(row[1]).strip(),
        topic=str(row[2]).strip(),
        anchor_text=str(row[3] or "").strip(),
        aliases=tuple(str(value).strip() for value in (row[4] or []) if str(value).strip()),
        source_scope=str(row[5] or "coverage").strip(),
        official_domains=tuple(
            str(value).strip().lower() for value in (row[6] or []) if str(value).strip()
        ),
    )


def build_search_query(config: EntityConfig, search_term: str = "") -> str:
    """Force every SerpApi request to contain both the entity and tracked topic."""
    # Keep the entity exact, but leave topic words unquoted: exact-phrase topic
    # matching is too brittle for older coverage whose wording naturally differs.
    pieces = [f'"{config.name}"', f"({config.topic})"]
    term = str(search_term or "").strip()
    if term and term.casefold() not in {config.name.casefold(), config.topic.casefold()}:
        pieces.append(term)
    if config.source_scope == "official" and config.official_domains:
        sites = " OR ".join(f"site:{domain}" for domain in config.official_domains)
        pieces.append(f"({sites})")
    return " ".join(pieces)


def flatten_news_results(raw_results: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_results, list):
        return []
    flattened: list[dict[str, Any]] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        if item.get("title"):
            flattened.append(item)
        highlight = item.get("highlight")
        if isinstance(highlight, dict) and highlight.get("title"):
            flattened.append(highlight)
        stories = item.get("stories")
        if isinstance(stories, list):
            flattened.extend(
                story for story in stories if isinstance(story, dict) and story.get("title")
            )
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for article in flattened:
        key = str(article.get("link") or article.get("title") or "").strip()
        if key and key not in seen:
            seen.add(key)
            result.append(article)
    return result


def _date_filter(start_date: date | None, end_date: date | None) -> str | None:
    if start_date is None and end_date is None:
        return None
    start = start_date or date(2000, 1, 1)
    end = end_date or date.today()
    if start > end:
        raise ValueError("start_date cannot be after end_date")
    return f"cdr:1,cd_min:{start:%m/%d/%Y},cd_max:{end:%m/%d/%Y}"


def historical_windows(start_date: date, end_date: date, days: int = 180) -> list[tuple[date, date]]:
    """Split a long archive into bounded windows so older results are not crowded out."""
    if start_date > end_date:
        raise ValueError("start_date cannot be after end_date")
    if days < 30 or days > 366:
        raise ValueError("window days must be between 30 and 366")
    windows: list[tuple[date, date]] = []
    cursor = start_date
    while cursor <= end_date:
        window_end = min(cursor + timedelta(days=days - 1), end_date)
        windows.append((cursor, window_end))
        cursor = window_end + timedelta(days=1)
    return windows


def sampled_historical_windows(
    start_date: date, end_date: date, max_windows: int = 12
) -> list[tuple[date, date]]:
    """Create a representative, evenly spaced sample for a long date range."""
    if max_windows < 1:
        raise ValueError("max_windows must be positive")
    total_days = (end_date - start_date).days + 1
    window_days = max(30, min(366, (total_days + max_windows - 1) // max_windows))
    return historical_windows(start_date, end_date, days=window_days)


def fetch_articles_from_serpapi(
    search_query: str,
    num_articles: int = 10,
    start_date: date | None = None,
    end_date: date | None = None,
    start_offset: int = 0,
) -> list[dict[str, Any]]:
    query = str(search_query).strip()
    if not query:
        raise ValueError("search_query cannot be blank")
    if not 1 <= int(num_articles) <= 100:
        raise ValueError("num_articles must be between 1 and 100")
    date_filter = _date_filter(start_date, end_date)
    dated_query = query
    if start_date is not None or end_date is not None:
        first_day = (start_date or date(2000, 1, 1)) - timedelta(days=1)
        last_day = (end_date or date.today()) + timedelta(days=1)
        dated_query = f"{query} after:{first_day.isoformat()} before:{last_day.isoformat()}"
    params: dict[str, Any] = {
        "q": dated_query,
        "engine": "google" if date_filter else "google_news",
        "api_key": _required_env("SERPAPI_KEY"),
        "num": int(num_articles),
        "hl": "en",
        "gl": "us",
        "start": max(0, int(start_offset)),
    }
    if date_filter:
        params["tbm"] = "nws"
        params["tbs"] = f"{date_filter},ar:1"

    response = None
    for attempt in range(2):
        try:
            response = requests.get(SERPAPI_URL, params=params, timeout=(7, 15))
            response.raise_for_status()
            break
        except requests.Timeout:
            if attempt == 0:
                logger.warning("SerpApi timed out; retrying archive request once")
                time.sleep(1.5)
                continue
            raise IngestionError("SerpApi timed out after two attempts") from None
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else "network"
            if attempt == 0 and isinstance(status, int) and (status == 429 or status >= 500):
                logger.warning("SerpApi returned %s; retrying once", status)
                time.sleep(1.5)
                continue
            raise IngestionError(f"SerpApi request failed (status: {status})") from None

    if response is None:
        raise IngestionError("SerpApi returned no response")
    try:
        payload = response.json()
    except ValueError:
        raise IngestionError("SerpApi returned invalid JSON") from None
    if not isinstance(payload, dict):
        raise IngestionError("SerpApi returned an unexpected response")
    if payload.get("error"):
        raise IngestionError(f"SerpApi error: {str(payload['error'])[:200]}")
    return flatten_news_results(payload.get("news_results"))[: int(num_articles)]


def _normalized(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def entity_mentioned(article: Mapping[str, Any], config: EntityConfig) -> bool:
    text = _normalized(f"{article.get('title', '')} {article.get('snippet', '')}")
    if not text:
        return False
    padded = f" {text} "
    return any(
        f" {_normalized(candidate)} " in padded
        for candidate in (config.name, *config.aliases)
        if _normalized(candidate)
    )


def _official_source(article: Mapping[str, Any], domains: Sequence[str]) -> bool:
    host = urlparse(str(article.get("link") or "")).hostname or ""
    host = host.casefold().removeprefix("www.")
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def _source_name(article: Mapping[str, Any]) -> str | None:
    source = article.get("source")
    name = source.get("name") if isinstance(source, Mapping) else source
    return str(name or "").strip() or None


def _article_text(article: Mapping[str, Any]) -> str:
    return " ".join(
        str(value).strip()
        for value in (article.get("title"), article.get("snippet"), _source_name(article))
        if value and str(value).strip()
    )


def filter_and_embed_articles(
    articles: Sequence[Mapping[str, Any]], config: EntityConfig
) -> tuple[list[dict[str, Any]], list[list[float]], list[float], list[dict[str, Any]]]:
    """Return accepted articles, their vectors, the topic vector, and rejected articles.

    Each rejected article carries a ``_reject_reason``. Articles stopped by the
    subject or domain check are never embedded, so they have no relevance score.
    """
    candidates: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    texts: list[str] = []
    for source_article in articles:
        if not isinstance(source_article, Mapping):
            continue
        if not entity_mentioned(source_article, config):
            rejected.append({**source_article, "_reject_reason": "no_subject_mention"})
            continue
        if (
            config.source_scope == "official"
            and config.official_domains
            and not _official_source(source_article, config.official_domains)
        ):
            rejected.append({**source_article, "_reject_reason": "not_official_source"})
            continue
        text = _article_text(source_article)
        if text:
            candidates.append(dict(source_article))
            texts.append(text)

    anchor = config.anchor_text or f"{config.name}: {config.topic}"
    encoded = _get_model().encode(
        [anchor, *texts],
        show_progress_bar=False,
        convert_to_numpy=True,
        normalize_embeddings=True,
    )
    topic_vector = [float(value) for value in encoded[0].tolist()]
    accepted: list[dict[str, Any]] = []
    vectors: list[list[float]] = []
    for article, vector in zip(candidates, encoded[1:], strict=True):
        score = float(vector @ encoded[0])
        article["_relevance_score"] = score
        if score >= TOPIC_RELEVANCE_THRESHOLD:
            accepted.append(article)
            vectors.append([float(value) for value in vector.tolist()])
        else:
            article["_reject_reason"] = "low_relevance"
            rejected.append(article)
    return accepted, vectors, topic_vector, rejected


def _save_topic_embedding(entity_id: int, topic_vector: Sequence[float]) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE entities SET topic_embedding = %s WHERE id = %s",
            (list(topic_vector), entity_id),
        )


def save_rejected_articles(articles: Sequence[Mapping[str, Any]], entity_id: int) -> None:
    """Keep filtered-out articles so the filter's accuracy can be measured later.

    This is evaluation data, not something the dashboard needs, so a database
    problem here is logged and never stops the ingestion.
    """
    rows = [
        (
            entity_id,
            str(article.get("title") or "").strip() or None,
            str(article.get("snippet") or "").strip() or None,
            _source_name(article),
            str(article.get("link") or "").strip() or None,
            parse_serpapi_date(article.get("date")),
            article.get("_relevance_score"),
            article["_reject_reason"],
        )
        for article in articles
    ]
    if not rows:
        return
    try:
        with get_conn() as conn, conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO rejected_articles
                    (entity_id, title, snippet, source_name, source_url,
                     published_at, relevance_score, reject_reason)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                rows,
            )
    except psycopg.Error:
        logger.warning("Could not save rejected articles; was migration 008 applied?", exc_info=True)


def queue_ingestion_job(
    articles: Sequence[Mapping[str, Any]], embeddings: Sequence[Sequence[float]], entity_id: int
) -> str | None:
    if not articles:
        return None
    if len(articles) != len(embeddings):
        raise ValueError("articles and embeddings must have the same length")
    job = _get_queue().enqueue(
        store_embeddings,
        list(articles),
        list(embeddings),
        entity_id,
        job_timeout=300,
        result_ttl=86_400,
        failure_ttl=604_800,
        retry=Retry(max=2, interval=[10, 30]),
    )
    return job.id


def run_ingestion(
    search_query: str,
    entity_id: int,
    num_articles: int = 10,
    start_date: date | None = None,
    end_date: date | None = None,
    start_offset: int = 0,
) -> bool:
    config = load_entity_config(entity_id)
    constrained_query = build_search_query(config, search_query)
    fetched = fetch_articles_from_serpapi(
        constrained_query,
        num_articles=min(100, max(num_articles * 3, 20)),
        start_date=start_date,
        end_date=end_date,
        start_offset=start_offset,
    )
    accepted, embeddings, topic_vector, rejected = filter_and_embed_articles(fetched, config)
    _save_topic_embedding(entity_id, topic_vector)
    save_rejected_articles(rejected, entity_id)
    logger.info(
        "Accepted %s of %s results for %s / %s",
        len(accepted),
        len(fetched),
        config.name,
        config.topic,
    )
    return queue_ingestion_job(accepted[:num_articles], embeddings[:num_articles], entity_id) is not None


def run_historical_ingestion(
    search_queries: Sequence[str],
    entity_id: int,
    start_date: date,
    end_date: date | None = None,
) -> dict[str, int]:
    """Collect a small, evenly spaced archive sample without exhausting SerpApi."""
    final_date = min(end_date or date.today(), date.today())
    windows = sampled_historical_windows(start_date, final_date, max_windows=12)
    queued_batches = 0
    searched_windows = 0
    failed_requests = 0
    selected_queries = [query.strip() for query in search_queries if query.strip()][:2]
    combined_query = " OR ".join(selected_queries)
    for window_start, window_end in windows:
        searched_windows += 1
        try:
            if run_ingestion(
                combined_query,
                entity_id,
                num_articles=8,
                start_date=window_start,
                end_date=window_end,
            ):
                queued_batches += 1
        except IngestionError as exc:
            failed_requests += 1
            logger.warning(
                "Skipping failed archive request %s to %s: %s",
                window_start,
                window_end,
                exc,
            )
        time.sleep(max(0.0, SERPAPI_REQUEST_DELAY_SECONDS))
    return {
        "searched_windows": searched_windows,
        "queued_batches": queued_batches,
        "failed_requests": failed_requests,
    }
