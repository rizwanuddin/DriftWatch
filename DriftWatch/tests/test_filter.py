"""Unit tests for the relevance filter and rejected-article storage."""

from contextlib import contextmanager

import numpy as np
import psycopg

from app import ingest

CONFIG = ingest.EntityConfig(
    entity_id=1,
    name="Apple",
    topic="USB-C",
    anchor_text="",
    aliases=(),
    source_scope="coverage",
    official_domains=(),
)


class FakeModel:
    """Articles containing 'charging' match the topic; everything else does not."""

    def encode(self, texts, **_kwargs):
        on_topic, off_topic = [1.0, 0.0], [0.0, 1.0]
        return np.array(
            [on_topic if i == 0 or "charging" in text else off_topic for i, text in enumerate(texts)]
        )


def test_filter_separates_accepted_from_rejected(monkeypatch) -> None:
    monkeypatch.setattr(ingest, "_get_model", FakeModel)
    articles = [
        {"title": "Apple changes its charging port"},
        {"title": "Apple opens a new store"},
        {"title": "Samsung charging news"},
    ]
    accepted, vectors, _topic, rejected = ingest.filter_and_embed_articles(articles, CONFIG)

    assert [article["title"] for article in accepted] == ["Apple changes its charging port"]
    assert len(vectors) == 1
    assert {article["title"]: article["_reject_reason"] for article in rejected} == {
        "Apple opens a new store": "low_relevance",
        "Samsung charging news": "no_subject_mention",
    }


def test_saving_rejected_articles_never_stops_ingestion(monkeypatch) -> None:
    @contextmanager
    def broken_connection():
        raise psycopg.OperationalError("database is down")
        yield

    monkeypatch.setattr(ingest, "get_conn", broken_connection)
    ingest.save_rejected_articles([{"title": "x", "_reject_reason": "low_relevance"}], 1)
