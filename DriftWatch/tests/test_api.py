"""Tests for adding and deleting subjects, using a fake database."""

import asyncio
from contextlib import contextmanager

import pytest
from fastapi import HTTPException

from app import main


class FakeConnection:
    def __init__(self, row):
        self.row = row
        self.queries: list[str] = []

    def execute(self, query, _params=None):
        self.queries.append(" ".join(query.split()))
        return self

    def fetchone(self):
        return self.row

    def commit(self):
        pass


def use_fake_database(monkeypatch, row) -> FakeConnection:
    connection = FakeConnection(row)

    @contextmanager
    def fake_get_conn():
        yield connection

    monkeypatch.setattr(main, "get_conn", fake_get_conn)
    return connection


def test_creating_a_subject_deletes_nothing(monkeypatch) -> None:
    connection = use_fake_database(monkeypatch, (7,))
    created = main.create_entity(main.NewEntity(name="Apple", topic="USB-C"))
    assert created["id"] == 7
    assert not any("DELETE" in query for query in connection.queries)


def test_delete_removes_one_subject(monkeypatch) -> None:
    connection = use_fake_database(monkeypatch, (7,))
    main.delete_entity(7)
    assert connection.queries == ["DELETE FROM entities WHERE id = %s RETURNING id"]


def test_delete_unknown_subject_returns_404(monkeypatch) -> None:
    use_fake_database(monkeypatch, None)
    with pytest.raises(HTTPException) as error:
        main.delete_entity(99)
    assert error.value.status_code == 404


def test_lifespan_closes_the_database_pool(monkeypatch) -> None:
    closed: list[bool] = []

    class FakePool:
        def close(self) -> None:
            closed.append(True)

    async def start_and_stop() -> None:
        async with main.lifespan(main.app):
            assert closed == []

    monkeypatch.setattr(main, "pool", FakePool())
    asyncio.run(start_and_stop())
    assert closed == [True]
