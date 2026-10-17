import math
import re

import psycopg
from psycopg import sql

from domains.retrieval.errors import (
    ConfigurationError,
    DatabaseUnavailableError,
    IndexCompatibilityError,
)
from domains.retrieval.interfaces import EvidenceStore
from domains.retrieval.models import EvidenceItem, IndexMetadata

# to catch continuous strings of alphanumeric characters
_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validated_identifier(value: str) -> sql.Identifier:
    if not _IDENTIFIER_PATTERN.fullmatch(value):
        raise ConfigurationError("Retrieval table names must be simple SQL identifiers.")
    return sql.Identifier(value)


def _vector_literal(values: list[float]) -> str:
    if not values or any(not math.isfinite(value) for value in values):
        raise ValueError("query_embedding must contain finite numeric values")
    return "[" + ",".join(format(value, ".17g") for value in values) + "]"


class PgVectorEvidenceStore(EvidenceStore):
    def __init__(
        self,
        db_url: str,
        chunks_table: str = "rag_chunks",
        metadata_table: str = "rag_index_metadata",
    ) -> None:
        self._db_url = db_url
        self._chunks_table = _validated_identifier(chunks_table)
        self._metadata_table = _validated_identifier(metadata_table)

    def get_index_metadata(self, dataset_id: str, index_version: str) -> IndexMetadata:
        statement = sql.SQL(
            """
            SELECT model_id, model_revision, dimension, normalization, metric,
                   chunking_version, dataset_id, index_version
            FROM {}
            WHERE dataset_id = %s AND index_version = %s
            """
        ).format(self._metadata_table)
        try:
            with psycopg.connect(self._db_url) as connection, connection.cursor() as cursor:
                cursor.execute(statement, (dataset_id, index_version))
                row = cursor.fetchone()
        except psycopg.Error as error:
            raise DatabaseUnavailableError(
                "The retrieval database is unavailable."
            ) from error

        if row is None:
            raise IndexCompatibilityError(
                "No vector index metadata exists for the requested dataset version."
            )
        return IndexMetadata(
            model_id=row[0],
            revision=row[1],
            dimension=row[2],
            normalization=row[3],
            metric=row[4],
            chunking_version=row[5],
            dataset_id=row[6],
            index_version=row[7],
        )

    def search(
        self,
        *,
        query_embedding: list[float],
        patient_id: str,
        allowed_patient_ids: frozenset[str],
        dataset_id: str,
        index_version: str,
        top_k: int,
        min_score: float,
    ) -> list[EvidenceItem]:
        if patient_id not in allowed_patient_ids:
            return []
        if not 1 <= top_k <= 20:
            raise ValueError("top_k must be between 1 and 20")
        if not math.isfinite(min_score) or not -1.0 <= min_score <= 1.0:
            raise ValueError("min_score must be between -1 and 1")

        vector = _vector_literal(query_embedding)
        statement = sql.SQL(
            """
            SELECT chunk_id, patient_id, content, resource_type, resource_id,
                   event_time, source_reference, source_uri, dataset_id,
                   index_version, metadata,
                   1 - (embedding <=> %s::vector) AS similarity_score
            FROM {}
            WHERE patient_id = %s
              AND patient_id = ANY(%s::text[])
              AND dataset_id = %s
              AND index_version = %s
              AND 1 - (embedding <=> %s::vector) >= %s
            ORDER BY embedding <=> %s::vector ASC, chunk_id ASC
            LIMIT %s
            """
        ).format(self._chunks_table)
        parameters = (
            vector,
            patient_id,
            sorted(allowed_patient_ids),
            dataset_id,
            index_version,
            vector,
            min_score,
            vector,
            top_k,
        )
        try:
            with psycopg.connect(self._db_url) as connection, connection.cursor() as cursor:
                cursor.execute(statement, parameters)
                rows = cursor.fetchall()
        except psycopg.Error as error:
            raise DatabaseUnavailableError(
                "The retrieval database is unavailable."
            ) from error

        return [
            EvidenceItem(
                evidence_id=f"{row[8]}:{row[9]}:{row[0]}",
                patient_id=row[1],
                resource_type=row[3],
                resource_id=row[4],
                chunk_id=row[0],
                text=row[2],
                event_time=row[5],
                source_reference=row[6],
                source_uri=row[7],
                similarity_score=float(row[11]),
                dataset_id=row[8],
                index_version=row[9],
                metadata=row[10],
            )
            for row in rows
        ]
