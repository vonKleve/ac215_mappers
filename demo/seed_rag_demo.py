import argparse
import ipaddress
from pathlib import Path
from urllib.parse import urlparse

import psycopg
from psycopg.types.json import Jsonb

from domains.retrieval.embeddings.provider import TokenHashEmbeddingProvider


DEFAULT_DATABASE_URL = (
    "postgresql://postgres:mysecretpassword@localhost:5433/ehr_db"
)
DATASET_ID = "coherent-synthea"
INDEX_VERSION = "v0"


def _is_loopback_host(hostname: str | None) -> bool:
    if hostname == "localhost":
        return True
    if hostname is None:
        return False
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _vector_literal(values: list[float]) -> str:
    return "[" + ",".join(format(value, ".17g") for value in values) + "]"


def seed_demo(database_url: str = DEFAULT_DATABASE_URL, *, allow_remote: bool = False) -> int:
    hostname = urlparse(database_url).hostname
    if not allow_remote and not _is_loopback_host(hostname):
        raise ValueError(
            "Refusing to seed a remote database without explicit --allow-remote permission."
        )

    embedder = TokenHashEmbeddingProvider()
    records = [
        {
            "chunk_id": "demo-patient-a-blood-pressure",
            "patient_id": "patient-a",
            "content": "On 2025-01-15, the synthetic blood pressure was 120 over 80 mmHg.",
            "resource_type": "Observation",
            "resource_id": "demo-patient-a-blood-pressure",
            "event_time": "2025-01-15T09:00:00Z",
            "source_reference": "Observation/demo-patient-a-blood-pressure",
            "source_uri": None,
        },
        {
            "chunk_id": "demo-patient-a-cholesterol",
            "patient_id": "patient-a",
            "content": "On 2025-02-10, the synthetic total cholesterol result was 185 mg/dL.",
            "resource_type": "Observation",
            "resource_id": "demo-patient-a-cholesterol",
            "event_time": "2025-02-10T09:00:00Z",
            "source_reference": "Observation/demo-patient-a-cholesterol",
            "source_uri": None,
        },
        {
            "chunk_id": "demo-patient-b-private",
            "patient_id": "patient-b",
            "content": "This fictional observation belongs only to synthetic patient B.",
            "resource_type": "Observation",
            "resource_id": "demo-patient-b-private",
            "event_time": "2025-03-01T09:00:00Z",
            "source_reference": "Observation/demo-patient-b-private",
            "source_uri": None,
        },
    ]

    schema_path = Path(__file__).parent.parent / "scripts" / "ehr-db-schema.sql"
    schema_sql = schema_path.read_text(encoding="utf-8")
    with psycopg.connect(database_url) as connection, connection.cursor() as cursor:
        cursor.execute(schema_sql)
        cursor.execute(
            """
            INSERT INTO rag_index_metadata (
                dataset_id, index_version, model_id, model_revision, dimension,
                normalization, metric, chunking_version
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (dataset_id, index_version) DO UPDATE SET
                model_id = EXCLUDED.model_id,
                model_revision = EXCLUDED.model_revision,
                dimension = EXCLUDED.dimension,
                normalization = EXCLUDED.normalization,
                metric = EXCLUDED.metric,
                chunking_version = EXCLUDED.chunking_version
            """,
            (
                DATASET_ID,
                INDEX_VERSION,
                embedder.metadata.model_id,
                embedder.metadata.revision,
                embedder.metadata.dimension,
                embedder.metadata.normalization,
                embedder.metadata.metric,
                "demo-resource-v1",
            ),
        )
        for record in records:
            cursor.execute(
                """
                INSERT INTO rag_chunks (
                    chunk_id, patient_id, content, embedding, resource_type,
                    resource_id, event_time, source_reference, source_uri,
                    dataset_id, index_version, metadata
                ) VALUES (
                    %s, %s, %s, %s::vector, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (chunk_id) DO UPDATE SET
                    patient_id = EXCLUDED.patient_id,
                    content = EXCLUDED.content,
                    embedding = EXCLUDED.embedding,
                    resource_type = EXCLUDED.resource_type,
                    resource_id = EXCLUDED.resource_id,
                    event_time = EXCLUDED.event_time,
                    source_reference = EXCLUDED.source_reference,
                    source_uri = EXCLUDED.source_uri,
                    dataset_id = EXCLUDED.dataset_id,
                    index_version = EXCLUDED.index_version,
                    metadata = EXCLUDED.metadata
                """,
                (
                    record["chunk_id"],
                    record["patient_id"],
                    record["content"],
                    _vector_literal(embedder.embed(record["content"])),
                    record["resource_type"],
                    record["resource_id"],
                    record["event_time"],
                    record["source_reference"],
                    record["source_uri"],
                    DATASET_ID,
                    INDEX_VERSION,
                    Jsonb({"fixture": "fictional-local-demo"}),
                ),
            )
    return len(records)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Seed three fictional records for the local MAP RAG demo."
    )
    parser.add_argument("--database-url", default=DEFAULT_DATABASE_URL)
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Explicitly permit a non-loopback database target.",
    )
    args = parser.parse_args()
    count = seed_demo(args.database_url, allow_remote=args.allow_remote)
    print(f"Seeded {count} fictional RAG chunks.")


if __name__ == "__main__":
    main()
