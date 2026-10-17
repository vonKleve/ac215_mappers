import os
from collections.abc import Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from domains.retrieval.answerer import ExtractiveDraftAnswerer
from domains.retrieval.context import ContextBuilder
from domains.retrieval.embeddings.provider import TokenHashEmbeddingProvider
from domains.retrieval.errors import AuthorizationError
from domains.retrieval.models import AccessScope, RetrievalRequest
from domains.retrieval.service import RAGEngine
from domains.retrieval.store.pgvector_store import PgVectorEvidenceStore
from scripts.seed_rag_demo import seed_demo


TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql://postgres:mysecretpassword@localhost:5433/ehr_db",
)


def patient_a_scope() -> AccessScope:
    return AccessScope(
        subject_id="end-to-end-user",
        allowed_patient_ids=frozenset({"patient-a"}),
        role="local-demo",
        purpose="end-to-end-test",
    )


@pytest.fixture
def isolated_database_url() -> Iterator[str]:
    schema_name = f"test_rag_e2e_{uuid4().hex}"
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as connection:
        connection.execute(
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name))
        )

    parsed = urlsplit(TEST_DATABASE_URL)
    query = dict(parse_qsl(parsed.query))
    query["options"] = f"-csearch_path={schema_name},public"
    isolated_url = urlunsplit(parsed._replace(query=urlencode(query)))
    try:
        yield isolated_url
    finally:
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as connection:
            connection.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema_name))
            )


def test_real_pipeline_returns_only_authorized_patient_evidence(
    isolated_database_url: str,
) -> None:
    assert seed_demo(isolated_database_url) == 3
    engine = RAGEngine(
        embedder=TokenHashEmbeddingProvider(),
        store=PgVectorEvidenceStore(isolated_database_url),
        context_builder=ContextBuilder(max_characters=6000),
        answerer=ExtractiveDraftAnswerer(),
        dataset_id="coherent-synthea",
        index_version="v0",
        default_top_k=5,
        min_score=0.0,
    )

    response = engine.query(
        RetrievalRequest(
            prompt="What was the patient's blood pressure?",
            patient_id="patient-a",
        ),
        patient_a_scope(),
    )

    assert response.status == "answered"
    assert response.evidence
    assert {item.patient_id for item in response.evidence} == {"patient-a"}
    for item in response.evidence:
        assert f"[{item.evidence_id}]" in response.answer
        assert item.source_uri is None

    with pytest.raises(AuthorizationError):
        engine.query(
            RetrievalRequest(prompt="Private question", patient_id="patient-b"),
            patient_a_scope(),
        )


def test_demo_seeder_refuses_remote_database_without_explicit_permission() -> None:
    with pytest.raises(ValueError, match="remote database"):
        seed_demo(
            "postgresql://postgres:password@db.example.com:5432/ehr_db",
            allow_remote=False,
        )
