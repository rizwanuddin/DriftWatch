"""Unit tests for date parsing and embedding validation."""

from datetime import datetime, timezone

import pytest

from app.worker import _embedding_list, parse_serpapi_date


def test_parse_absolute_serpapi_date() -> None:
    parsed = parse_serpapi_date("07/22/2026, 07:00 AM, +0000 UTC")
    assert parsed == datetime(2026, 7, 22, 7, 0, tzinfo=timezone.utc)


def test_parse_relative_serpapi_date() -> None:
    before = datetime.now(timezone.utc).timestamp() - 3_605
    parsed = parse_serpapi_date("1 hour ago")
    after = datetime.now(timezone.utc).timestamp() - 3_595
    assert parsed is not None
    assert before <= parsed.timestamp() <= after


def test_parse_unknown_date_returns_none() -> None:
    assert parse_serpapi_date("not a real date") is None


def test_embedding_dimension_is_enforced() -> None:
    with pytest.raises(ValueError, match="384-dimensional"):
        _embedding_list([0.0] * 12)

