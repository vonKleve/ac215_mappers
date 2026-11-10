from opentelemetry import trace
from opentelemetry.trace import SpanKind

from domains.retrieval.errors import IndexCompatibilityError
from domains.retrieval.interfaces import DraftAnswerer, EvidenceStore, QueryEmbedder
from domains.retrieval.models import (
    EvidenceItem,
    IndexMetadata,
    QueryMetadata,
    RAGResponse,
    RetrievalRequest,
    RetrievalResult,
    SearchResult,
)

# One span per step of a search, inside the tool or route span that calls it. Without a
# configured tracer provider (application/telemetry.py) the spans cost nothing.
_tracer = trace.get_tracer("map.retrieval")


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

    def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        """Return patient evidence for an agent, without invoking an answerer."""

        index_metadata = self._compatible_index_metadata()
        evidence = self._build_context(self._search(request))
        return RetrievalResult(evidence=evidence,
                               query_metadata=self._query_metadata(request, len(evidence)),
                               warnings=self._index_warnings(index_metadata))

    def search(self, request: RetrievalRequest) -> SearchResult:
        """The store's ranked evidence before the context builder, and which of it the builder keeps.

        For evaluation: a chunk the search finds can still be skipped by the character budget,
        so the model never sees it.
        """

        index_metadata = self._compatible_index_metadata()
        found = self._search(request)
        delivered = self._build_context(found)
        return SearchResult(evidence=found,
                            delivered_chunk_ids=[item.chunk_id for item in delivered],
                            context_char_budget=getattr(self._context_builder, "max_characters", None),
                            query_metadata=self._query_metadata(request, len(found)),
                            warnings=self._index_warnings(index_metadata))

    def _compatible_index_metadata(self) -> IndexMetadata:
        with _tracer.start_as_current_span("read index metadata"):
            index_metadata = self._store.get_index_metadata(
                self._dataset_id,
                self._index_version,
            )
        if self._embedder.metadata.embedding_signature() != index_metadata.embedding_signature():
            raise IndexCompatibilityError(
                "The query embedding configuration does not match the vector index."
            )
        return index_metadata

    def _search(self, request: RetrievalRequest) -> list[EvidenceItem]:
        with _tracer.start_as_current_span("embed query"):
            query_embedding = self._embedder.embed(request.prompt)
        top_k = request.top_k or self._default_top_k
        with _tracer.start_as_current_span("vector search", kind=SpanKind.CLIENT) as span:
            span.set_attribute("db.system.name", "postgresql")
            span.set_attribute("map.search.top_k", top_k)
            found = self._store.search(
                query_embedding=query_embedding,
                patient_id=request.patient_id,
                dataset_id=self._dataset_id,
                index_version=self._index_version,
                top_k=top_k,
                min_score=self._min_score,
            )
            span.set_attribute("map.search.results", len(found))
        return found

    def _build_context(self, retrieved: list[EvidenceItem]) -> list[EvidenceItem]:
        build_context = getattr(self._context_builder, "build")
        with _tracer.start_as_current_span("build context") as span:
            evidence: list[EvidenceItem] = build_context(retrieved)
            # Results the character budget left out: the model never sees them
            span.set_attribute("map.context.results_in", len(retrieved))
            span.set_attribute("map.context.results_removed", len(retrieved) - len(evidence))
        return evidence

    def _query_metadata(self, request: RetrievalRequest, retrieval_count: int) -> QueryMetadata:
        return QueryMetadata(
            patient_id=request.patient_id,
            retrieval_count=retrieval_count,
            dataset_id=self._dataset_id,
            index_version=self._index_version,
            embedding_model_id=self._embedder.metadata.model_id,
            embedding_revision=self._embedder.metadata.revision,
        )

    @staticmethod
    def _index_warnings(index_metadata: IndexMetadata) -> list[str]:
        warnings = []
        if "unrecorded" in (index_metadata.revision, index_metadata.normalization,
                            index_metadata.index_version, index_metadata.chunking_version):
            warnings.append("Some index metadata is unrecorded; exact embedding revision and snapshot reproducibility are not verified.")
        return warnings

    def query(self, request: RetrievalRequest) -> RAGResponse:
        result = self.retrieve(request)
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
