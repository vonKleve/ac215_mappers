"""The patient_passwords table in ehr_db: the Argon2id hash of each patient's own password.

The table is created on first use, like the daily_usage table. Only patients created through
sign-up have a row; the others use the demo password (application/passwords.py). The hash is
the only credential stored: the password itself never reaches the database.
"""
from adapters.store.chunk_store import PgVectorStore

_SCHEMA = """
    CREATE TABLE IF NOT EXISTS patient_passwords (
        patient_id     TEXT PRIMARY KEY,
        password_hash  TEXT NOT NULL,              -- Argon2id, PHC string
        created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
    )"""


class PatientPasswordsStore:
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

    def get_hash(self, patient_id: str) -> str | None:
        with self._connection() as conn:
            row = conn.execute("SELECT password_hash FROM patient_passwords WHERE patient_id = %s",
                               (patient_id,)).fetchone()
        return row[0] if row else None

    def add(self, patient_id: str, password_hash: str) -> None:
        """A plain INSERT: a second row for one ID is an error, never a silent password change."""
        with self._connection() as conn:
            conn.execute("INSERT INTO patient_passwords (patient_id, password_hash) VALUES (%s, %s)",
                         (patient_id, password_hash))
