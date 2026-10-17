class RAGError(Exception):
    """Base exception for retrieval-domain failures."""


class AuthorizationError(RAGError):
    """Raised when the caller is not allowed to access a patient."""


class IndexCompatibilityError(RAGError):
    """Raised when query and document embeddings are incompatible."""


class DatabaseUnavailableError(RAGError):
    """Raised when the retrieval database cannot serve a request."""


class ConfigurationError(RAGError):
    """Raised when required RAG configuration is missing or invalid."""
