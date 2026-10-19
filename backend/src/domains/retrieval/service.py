from domains.retrieval.errors import AuthorizationError, IndexCompatibilityError
from domains.retrieval.interfaces import DraftAnswerer, EvidenceStore, QueryEmbedder
from domains.retrieval.models import (
    AccessScope,
    EvidenceItem,
    QueryMetadata,
    RAGResponse,
    RetrievalRequest,
    RetrievalResult,
)


class RAGEngine:
    def __init__(
        self,
        *,
        embedder: QueryEmbedder,
        store: EvidenceStore,
        context_builder: object,
        answerer: DraftAnswerer,
        dataset_id: str,
        index_version: str,
        default_top_k: int,
        min_score: float,
    ) -> None:
        self._embedder = embedder
        self._store = store
        self._context_builder = context_builder
        self._answerer = answerer
        self._dataset_id = dataset_id
        self._index_version = index_version
        self._default_top_k = default_top_k
        self._min_score = min_score

    def retrieve(self, request: RetrievalRequest, access_scope: AccessScope) -> RetrievalResult:
        """Return scoped evidence for an agent, without invoking an answerer."""
        if request.patient_id not in access_scope.allowed_patient_ids:
            raise AuthorizationError("The caller is not authorized for the requested patient.")

        index_metadata = self._store.get_index_metadata(
            self._dataset_id,
            self._index_version,
        )
        if self._embedder.metadata.embedding_signature() != index_metadata.embedding_signature():
            raise IndexCompatibilityError(
                "The query embedding configuration does not match the vector index."
            )

        query_embedding = self._embedder.embed(request.prompt)
        retrieved = self._store.search(
            query_embedding=query_embedding,
            patient_id=request.patient_id,
            allowed_patient_ids=access_scope.allowed_patient_ids,
            dataset_id=self._dataset_id,
            index_version=self._index_version,
            top_k=request.top_k or self._default_top_k,
            min_score=self._min_score,
        )
        build_context = getattr(self._context_builder, "build")
        evidence: list[EvidenceItem] = build_context(retrieved)
        metadata = QueryMetadata(
            patient_id=request.patient_id,
            retrieval_count=len(evidence),
            dataset_id=self._dataset_id,
            index_version=self._index_version,
            embedding_model_id=self._embedder.metadata.model_id,
            embedding_revision=self._embedder.metadata.revision,
        )
        warnings = []
        if "unrecorded" in (index_metadata.revision, index_metadata.normalization,
                            index_metadata.index_version, index_metadata.chunking_version):
            warnings.append("Some index metadata is unrecorded; exact embedding revision and snapshot reproducibility are not verified.")
        return RetrievalResult(evidence=evidence, query_metadata=metadata, warnings=warnings)

    def query(self, request: RetrievalRequest, access_scope: AccessScope) -> RAGResponse:
        result = self.retrieve(request, access_scope)
        evidence, metadata = result.evidence, result.query_metadata

        if not evidence:
            return RAGResponse(
                status="insufficient_evidence",
                answer=(
                    "The indexed record does not contain enough evidence to answer this question."
                ),
                evidence=[],
                warnings=["Synthetic-data demo; not medical advice.", *result.warnings],
                query_metadata=metadata,
            )

        return RAGResponse(
            status="answered",
            answer=self._answerer.answer(request.prompt, evidence),
            evidence=evidence,
            warnings=["Draft answer from synthetic data; not medical advice.", *result.warnings],
            query_metadata=metadata,
        )
