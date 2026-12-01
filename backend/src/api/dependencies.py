from collections.abc import Callable

from fastapi import Depends, HTTPException, Security, status
from fastapi.security import APIKeyHeader
from pydantic_ai import Agent

from agent import map_agent
from api.observability import RequestFailure
from application import answer, feature_flags, sessions
from application.rag_config import RAGSettings
from domains.observability import ErrorClass
from domains.retrieval.errors import ConfigurationError
from domains.retrieval.models import RetrievalResult
from domains.retrieval.service import RAGEngine

# auto_error=False, so a missing header gets the same 401 as a bad token. Declaring the
# header as a security scheme gives /docs its Authorize box.
_session_header = APIKeyHeader(name="X-MAP-Session", auto_error=False,
                               description="The token from POST /api/v1/auth/login.")
_NOT_SIGNED_IN = "Not signed in, or the session expired."


def get_settings() -> RAGSettings:
    try:
        return RAGSettings.from_env()
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service configuration is unavailable.",
        ) from error


def get_rag_engine(settings: RAGSettings = Depends(get_settings)) -> RAGEngine:
    try:
        return answer.get_rag_engine(settings)
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service configuration is unavailable.",
        ) from error


def get_conversational_agent() -> Agent:
    return map_agent


def get_record_retriever() -> Callable[[str, str, int], RetrievalResult]:
    """(question, patient_id, top_k) -> evidence. The API binds the patient and hands it to the agent."""
    return answer.retrieve_patient_records


def get_session(token: str | None = Security(_session_header)) -> sessions.Session:
    """The caller's session, from the X-MAP-Session header. Patient routes take the patient from it."""
    if not token:
        raise _not_signed_in()
    try:
        return sessions.read(token)
    except sessions.InvalidSessionError as error:
        raise _not_signed_in() from error


def require_admin(session: sessions.Session = Depends(get_session)) -> sessions.Session:
    if session.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admins only.")
    return session


def _not_signed_in() -> HTTPException:
    # HTTP requires a WWW-Authenticate header on a 401; FastAPI's own API-key schemes send "APIKey"
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_NOT_SIGNED_IN,
                         headers={"WWW-Authenticate": "APIKey"})


# Sync, so FastAPI runs them in its threadpool: reading the flag file may block on GCS
def require_chat_enabled() -> None:
    if not feature_flags.current().chat:
        raise RequestFailure(ErrorClass.FEATURE_PAUSED, detail="Chat is paused. Try again later.")


def require_signup_enabled() -> None:
    if not feature_flags.current().signup:
        raise RequestFailure(ErrorClass.FEATURE_PAUSED, detail="Sign-up is closed right now. Try again later.")
