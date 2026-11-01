"""PgVectorStore opens one connection and reuses it. No database needed."""
import pytest

from adapters.store import chunk_store
from adapters.store.chunk_store import PgVectorStore


class FakeConnection:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[FakeConnection]:
    connections: list[FakeConnection] = []

    def connect(url: str, **kwargs: object) -> FakeConnection:
        connections.append(FakeConnection())
        return connections[-1]

    monkeypatch.setattr(chunk_store.psycopg, "connect", connect)
    monkeypatch.setattr(chunk_store, "register_vector", lambda conn: None)
    return connections


def test_calls_share_one_connection(opened: list[FakeConnection]) -> None:
    store = PgVectorStore("postgresql://db/ehr_db")

    with store.connection(vectors=False) as first:
        pass
    with store.connection() as second:
        pass

    assert first is second
    assert len(opened) == 1
    assert not first.closed   # leaving the `with` block keeps it open


def test_a_closed_connection_is_replaced(opened: list[FakeConnection]) -> None:
    store = PgVectorStore("postgresql://db/ehr_db")
    with store.connection() as first:
        first.close()   # as psycopg marks a connection the server dropped

    with store.connection() as second:
        pass

    assert second is not first
    assert len(opened) == 2


def test_close_closes_the_connection(opened: list[FakeConnection]) -> None:
    store = PgVectorStore("postgresql://db/ehr_db")
    with store.connection():
        pass

    store.close()

    assert opened[0].closed
