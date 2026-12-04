"""The daily_usage table in ehr_db: how many questions the chat let through each UTC day.

The table is created on first use, like the uploads table. Rows hold a date and a count only.
"""
from adapters.store.chunk_store import PgVectorStore

_SCHEMA = """
    CREATE TABLE IF NOT EXISTS daily_usage (
        day        DATE PRIMARY KEY,           -- UTC day
        questions  INTEGER NOT NULL DEFAULT 0  -- questions allowed through that day
    )"""

# One atomic statement, so concurrent instances cannot pass the limit together. A returned row
# means the question is allowed; no row means the counter is at the limit.
_TAKE = """
    INSERT INTO daily_usage (day, questions)
    VALUES ((now() AT TIME ZONE 'UTC')::date, 1)
    ON CONFLICT (day) DO UPDATE
        SET questions = daily_usage.questions + 1
        WHERE daily_usage.questions < %(limit)s
    RETURNING questions"""


class DailyUsageStore:
    def __init__(self, store: PgVectorStore) -> None:
        self._store = store
        self._ready = False

    def _connection(self):
        """The store's connection, after creating the table once per process."""
        if not self._ready:
            with self._store.connection(vectors=False) as conn:
                conn.execute(_SCHEMA)
            self._ready = True
        return self._store.connection(vectors=False)

    def try_take_question(self, limit: int) -> bool:
        """Count one question for today if fewer than `limit` were allowed; False when the limit is reached."""
        if limit <= 0:
            return False   # the INSERT path would let the first question of a day through
        with self._connection() as conn:
            return conn.execute(_TAKE, {"limit": limit}).fetchone() is not None
