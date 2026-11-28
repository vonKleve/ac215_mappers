"""The uploads table in ehr_db: one row per FHIR JSON file a patient uploaded.

The table is created on first use, so neither the ingestion job nor a migration has to know it.
Rows hold counts and names, never record content.
"""
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from adapters.store.chunk_store import PgVectorStore

_SCHEMA = """
    CREATE TABLE IF NOT EXISTS uploads (
        upload_id   UUID PRIMARY KEY,
        patient_id  TEXT NOT NULL,
        file_name   TEXT NOT NULL,
        format      TEXT NOT NULL,
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        status      TEXT NOT NULL,
        resources   INTEGER NOT NULL DEFAULT 0,
        by_type     JSONB NOT NULL DEFAULT '{}'::jsonb
    )"""
_COLUMNS = "upload_id::text, patient_id, file_name, format, created_at, status, resources, by_type"


@dataclass(frozen=True)
class UploadRecord:
    upload_id: str
    patient_id: str
    file_name: str
    format: str            # "bundle" or "resource"
    created_at: datetime
    status: str            # "loaded" or "failed"
    resources: int         # resources loaded into HAPI
    by_type: dict[str, int]


class UploadsStore:
    def __init__(self, store: PgVectorStore) -> None:
        self._store = store
        self._ready = False

    def _connection(self):
        """The store's connection, after creating the table once per process."""
        if not self._ready:
            with self._store.connection(vectors=False) as conn:
                conn.execute(_SCHEMA)
                conn.execute("CREATE INDEX IF NOT EXISTS uploads_patient_idx ON uploads (patient_id, created_at)")
            self._ready = True
        return self._store.connection(vectors=False)

    def add(self, upload_id: str, patient_id: str, file_name: str, format_: str, status: str,
            by_type: Mapping[str, int]) -> UploadRecord:
        with self._connection() as conn:
            row = conn.execute(
                f"INSERT INTO uploads (upload_id, patient_id, file_name, format, status, resources, by_type) "
                f"VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING {_COLUMNS}",
                (upload_id, patient_id, file_name, format_, status, sum(by_type.values()),
                 json.dumps(dict(by_type)))).fetchone()
        return _record(row)

    def list(self, patient_id: str) -> list[UploadRecord]:
        """The patient's uploads, newest first."""
        with self._connection() as conn:
            rows = conn.execute(f"SELECT {_COLUMNS} FROM uploads WHERE patient_id = %s "
                                "ORDER BY created_at DESC, upload_id", (patient_id,)).fetchall()
        return [_record(row) for row in rows]

    def get(self, upload_id: str, patient_id: str) -> UploadRecord | None:
        """The upload, if it is this patient's. Another patient's upload is None, like a missing one."""
        with self._connection() as conn:
            row = conn.execute(f"SELECT {_COLUMNS} FROM uploads WHERE upload_id = %s AND patient_id = %s",
                               (upload_id, patient_id)).fetchone()
        return _record(row) if row else None

    def delete(self, upload_id: str) -> None:
        with self._connection() as conn:
            conn.execute("DELETE FROM uploads WHERE upload_id = %s", (upload_id,))


def _record(row) -> UploadRecord:
    by_type = row[7] if isinstance(row[7], dict) else json.loads(row[7])
    return UploadRecord(upload_id=row[0], patient_id=row[1], file_name=row[2], format=row[3],
                        created_at=row[4], status=row[5], resources=row[6], by_type=by_type)
