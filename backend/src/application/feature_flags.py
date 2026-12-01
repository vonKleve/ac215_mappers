"""Feature flags: three switches an operator changes without a redeploy.

They live in one JSON file (FEATURE_FLAGS: a gs:// object or a local path). Every key is
optional and a missing key takes its default. Each process re-reads the file at most every
30 seconds, on the call that finds its copy too old, so a change reaches every instance within
30 seconds with no background job.

    {"chat": true, "signup": true, "daily_question_limit": 1000}
"""
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from application import wiring
from domains.observability import log_event

CACHE_SECONDS = 30
logger = logging.getLogger("map.feature_flags")


@dataclass(frozen=True)
class FeatureFlags:
    chat: bool
    signup: bool
    daily_question_limit: int


class FlagFileModel(BaseModel):
    """The file's content. Unknown keys and wrong types make the whole file invalid, so a typo
    such as "chatt": false cannot pass unnoticed."""

    model_config = ConfigDict(extra="forbid")

    chat: StrictBool = True
    signup: StrictBool = True
    daily_question_limit: Annotated[StrictInt, Field(ge=0)] | None = None   # None: DAILY_QUESTION_LIMIT


def default_daily_limit() -> int:
    return int(os.environ["DAILY_QUESTION_LIMIT"])


class FeatureFlagReader:
    def __init__(self, read_text: Callable[[], str | None] | None,
                 clock: Callable[[], float] = time.monotonic,
                 default_limit: Callable[[], int] = default_daily_limit) -> None:
        self._read_text = read_text           # None: no file, every flag takes its default
        self._clock = clock
        self._default_limit = default_limit
        self._cached: tuple[float, FeatureFlags] | None = None   # (when it was read, flags)
        self._last_logged: FeatureFlags | None = None

    def current(self) -> FeatureFlags:
        # A tuple assigned in one statement is safe across threads without a lock
        cached = self._cached
        if cached is not None and self._clock() - cached[0] < CACHE_SECONDS:
            return cached[1]
        flags = self._load(cached[1] if cached else None)
        self._cached = (self._clock(), flags)   # also after a failure: retry in 30 s, not per request
        if flags != self._last_logged:
            self._last_logged = flags
            log_event(logger, logging.INFO, "feature_flags_changed",
                      f"feature flags: chat={flags.chat} signup={flags.signup} "
                      f"daily_question_limit={flags.daily_question_limit}",
                      chat=flags.chat, signup=flags.signup, daily_question_limit=flags.daily_question_limit)
        return flags

    def _load(self, last_good: FeatureFlags | None) -> FeatureFlags:
        try:
            text = self._read_text() if self._read_text else None
            model = FlagFileModel.model_validate(json.loads(text)) if text and text.strip() else FlagFileModel()
            limit = model.daily_question_limit
            return FeatureFlags(chat=model.chat, signup=model.signup,
                                daily_question_limit=self._default_limit() if limit is None else limit)
        except Exception as error:   # noqa: BLE001 - any unreadable file keeps the last good value
            # error_type only: the file's content and the error text may hold anything
            log_event(logger, logging.WARNING, "feature_flags_unreadable",
                      f"feature flag file unreadable: {type(error).__name__}", error_type=type(error).__name__)
            return last_good or FeatureFlags(chat=True, signup=True, daily_question_limit=self._default_limit())


_reader: FeatureFlagReader | None = None


def current() -> FeatureFlags:
    """The flags in force now. Blocks for a GCS read (at most 2 s) once per 30 s, so call it
    from a sync function that FastAPI runs in its threadpool."""
    global _reader
    if _reader is None:
        file = wiring.api_flag_file()
        _reader = FeatureFlagReader(file.read_text if file else None)
    return _reader.current()


def reset() -> None:
    """Forget the reader and its cache (tests)."""
    global _reader
    _reader = None
