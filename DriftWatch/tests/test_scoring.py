"""Unit tests for scoring's empty-data path."""

from contextlib import contextmanager

import pytest

from app import scoring


class FakeCursor:
    def fetchone(self):
        return (None,)


class FakeConnection:
    def execute(self, _query, _params):
        return FakeCursor()


@contextmanager
def fake_connection():
    yield FakeConnection()


def test_no_embeddings_returns_empty_timeline(monkeypatch) -> None:
    scoring.invalidate_centroid_cache()
    monkeypatch.setattr(scoring, "get_conn", fake_connection)
    assert scoring.score_all_statements(1) == []


def test_entity_id_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive integer"):
        scoring.compute_centroid(0)



def test_no_embeddings_returns_no_months(monkeypatch) -> None:
    scoring.invalidate_centroid_cache()
    monkeypatch.setattr(scoring, "get_conn", fake_connection)
    assert scoring.monthly_shift(1) == []
