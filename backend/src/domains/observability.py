"""What MAP records about its own work: structured events, and the rule for what they may hold.

Every layer uses this module, so it lives at the bottom. It needs only the logging module, which
does nothing until application/telemetry.py configures it.

Privacy: no signal may carry question text, answer text, record content, patient names or
secrets. So events take counts and durations, and technical details pass sanitize().
"""
import logging
import re

_URL_CREDENTIALS = re.compile(r"(\w+://)[^/@\s]+@")      # postgresql://user:password@host
_URL_QUERY = re.compile(r"(\w+://[^\s?]+)\?[^\s'\"]*")    # ...?patient=<id>&code=...
MAX_DETAILS = 500


def sanitize(text: str, limit: int | None = MAX_DETAILS) -> str:
    """Technical details without URL credentials or query strings (they can hold a patient ID),
    cut to `limit` characters."""
    text = _URL_QUERY.sub(r"\1?…", _URL_CREDENTIALS.sub(r"\1***@", text))
    return text if limit is None else text[:limit]


def log_event(logger: logging.Logger, level: int, event: str, message: str, *,
              exc_info: BaseException | None = None, **fields: object) -> None:
    """One structured event: the JSON log line gets `event` and every field as its own key."""
    logger.log(level, message, exc_info=exc_info, extra={"event": event, "fields": fields})
