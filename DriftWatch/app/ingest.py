"""SerpApi article retrieval, embedding, and RQ enqueueing."""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Mapping, Sequence

import redis
import requests
from dotenv import load_dotenv
from rq import Queue, Retry
from sentence_transformers import SentenceTransformer

from app.worker import store_embeddings

load_dotenv()
logger = logging.getLogger(__name__)

MODEL_NAME = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
SERPAPI_URL = "https://serpapi.com/search.json"
_model: SentenceTransformer | None = None
_queue: Queue | None = None
_init_lock = threading.Lock()


class IngestionError(RuntimeError):
    """Raised when an external ingestion dependency fails."""


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise IngestionError(f"{name} is required; copy .env.example to .env and fill it in")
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


def flatten_news_results(raw_results: Any) -> list[dict[str, Any]]:
    """Flatten Google News clusters and remove duplicate links/titles."""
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
    deduplicated: list[dict[str, Any]] = []
    for article in flattened:
        key = str(article.get("link") or article.get("title") or "").strip()
        if key and key not in seen:
            seen.add(key)
            deduplicated.append(article)
    return deduplicated


def fetch_articles_from_serpapi(search_query: str, num_articles: int = 10) -> list[dict[str, Any]]:
    """Fetch and validate Google News results from SerpApi."""
    query = str(search_query).strip()
    if not query:
        raise ValueError("search_query cannot be blank")
    if len(query) > 200:
        raise ValueError("search_query cannot exceed 200 characters")
    if isinstance(num_articles, bool) or not isinstance(num_articles, int) or not 1 <= num_articles <= 100:
        raise ValueError("num_articles must be an integer between 1 and 100")

    try:
        response = requests.get(
            SERPAPI_URL,
            params={
                "q": query,
                "engine": "google_news",
                "api_key": _required_env("SERPAPI_KEY"),
                "num": num_articles,
            },
            timeout=(5, 20),
        )
        response.raise_for_status()
    except requests.Timeout as exc:
        raise IngestionError("SerpApi timed out") from exc
    except requests.RequestException as exc:
        raise IngestionError(f"SerpApi request failed: {exc}") from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise IngestionError("SerpApi returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise IngestionError("SerpApi returned an unexpected response shape")
    if payload.get("error"):
        raise IngestionError(f"SerpApi error: {payload['error']}")

    articles = flatten_news_results(payload.get("news_results"))
    logger.info("SerpApi returned %s usable articles for %r", len(articles), query)
    return articles[:num_articles]


def extract_and_embed_articles(
    articles: Sequence[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], list[list[float]]]:
    """Build article text and create aligned 384-dimensional embeddings."""
    valid_articles: list[Mapping[str, Any]] = []
    texts: list[str] = []
    for article in articles:
        if not isinstance(article, Mapping):
            continue
        title = str(article.get("title") or "").strip()
        snippet = str(article.get("snippet") or "").strip()
        source = article.get("source")
        if isinstance(source, Mapping):
            source_name = str(source.get("name") or "").strip()
        else:
            source_name = str(source or "").strip()
        text = " ".join(part for part in (title, snippet, source_name) if part)
        if text:
            valid_articles.append(article)
            texts.append(text)

    if not texts:
        return [], []

    embeddings = _get_model().encode(
        texts,
        show_progress_bar=False,
        convert_to_numpy=True,
        normalize_embeddings=True,
    )
    vectors = [[float(value) for value in row] for row in embeddings.tolist()]
    if any(len(vector) != 384 for vector in vectors):
        raise IngestionError(f"{MODEL_NAME} did not produce 384-dimensional embeddings")
    return valid_articles, vectors


def queue_ingestion_job(
    articles: Sequence[Mapping[str, Any]],
    embeddings: Sequence[Sequence[float]],
    entity_id: int,
) -> str | None:
    """Queue one validated persistence job and return its RQ job id."""
    if not articles or not embeddings:
        return None
    if len(articles) != len(embeddings):
        raise ValueError("articles and embeddings must contain the same number of items")
    if isinstance(entity_id, bool) or not isinstance(entity_id, int) or entity_id <= 0:
        raise ValueError("entity_id must be a positive integer")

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


def run_ingestion(search_query: str, entity_id: int, num_articles: int = 10) -> bool:
    """Fetch, embed, and queue one search query."""
    articles = fetch_articles_from_serpapi(search_query, num_articles=num_articles)
    if not articles:
        return False
    valid_articles, embeddings = extract_and_embed_articles(articles)
    return queue_ingestion_job(valid_articles, embeddings, entity_id) is not None


def run_backfill(entity_id: int, queries: Sequence[str] | None = None) -> None:
    """Queue a small multi-query historical backfill."""
    selected_queries = queries or (
        "Tesla full self-driving 2023",
        "Tesla FSD delay",
        "Tesla full self-driving 2024",
        "Tesla FSD robotaxi 2025",
        "Tesla full self-driving next year",
    )
    for query in selected_queries:
        run_ingestion(search_query=query, entity_id=entity_id, num_articles=6)
        time.sleep(2)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_backfill(entity_id=1)

