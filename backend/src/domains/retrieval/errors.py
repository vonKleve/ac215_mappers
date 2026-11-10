from domains.observability import ClassifiedError, ErrorClass


class RAGError(ClassifiedError):
    """Base exception for retrieval-domain failures."""


class IndexCompatibilityError(RAGError):
    """Raised when query and document embeddings are incompatible."""


class DatabaseUnavailableError(RAGError):
    """Raised when the retrieval database cannot serve a request."""

    error_class = ErrorClass.DATABASE_ERROR


class DatabaseConnectionError(DatabaseUnavailableError):
    """Raised when no connection to the retrieval database can be made."""

    error_class = ErrorClass.POSTGRES_UNAVAILABLE


class ConfigurationError(RAGError):
    """Raised when required RAG configuration is missing or invalid."""
