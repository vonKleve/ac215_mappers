"""The daily question limit: each question the chat answers is counted in the database first."""
import psycopg

from adapters.store.ingestion_adapter import database_error
from application import feature_flags, wiring


def take_question() -> bool:
    """Count one question for today. False when today's limit (the daily_question_limit flag) is
    reached. Raises the usual database errors (DatabaseUnavailableError). Blocks on Postgres."""
    limit = feature_flags.current().daily_question_limit
    try:
        return wiring.api_usage_store().try_take_question(limit)
    except psycopg.Error as error:
        raise database_error(error) from error
