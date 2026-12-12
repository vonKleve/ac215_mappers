"""Feature flags: the file, the 30 s cache, the fallbacks, and the two stores behind them.
Fakes only: a local file or a function stands in for GCS, and a fake connection for Postgres."""
import logging
import types
from pathlib import Path

import pytest

from adapters.files.flag_file import GcsFlagFile, LocalFlagFile, open_flag_file
from adapters.store.usage_store import DailyUsageStore
from application.feature_flags import CACHE_SECONDS, FeatureFlagReader, FeatureFlags

DEFAULTS = FeatureFlags(chat=True, signup=True, daily_question_limit=500)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Source:
    """A flag file that returns what a test sets, and counts its reads."""

    def __init__(self, text: str | None = None) -> None:
        self.text, self.reads = text, 0

    def __call__(self) -> str | None:
        self.reads += 1
        if isinstance(self.text, Exception):
            raise self.text
        return self.text


def reader(source: Source | None, clock: Clock | None = None) -> FeatureFlagReader:
    return FeatureFlagReader(source, clock or Clock(), default_limit=lambda: 500)


def test_without_a_file_every_flag_takes_its_default() -> None:
    assert reader(None).current() == DEFAULTS


def test_the_default_limit_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DAILY_QUESTION_LIMIT", "42")

    assert FeatureFlagReader(None).current().daily_question_limit == 42


def test_a_local_file_is_read(tmp_path: Path) -> None:
    path = tmp_path / "flags.json"
    path.write_text('{"chat": false, "daily_question_limit": 7}')

    flags = reader(open_flag_file(str(path)).read_text).current()

    assert flags == FeatureFlags(chat=False, signup=True, daily_question_limit=7)


def test_a_missing_or_empty_file_means_the_defaults(tmp_path: Path) -> None:
    assert LocalFlagFile(tmp_path / "none.json").read_text() is None
    assert reader(Source(None)).current() == DEFAULTS
    assert reader(Source("  \n")).current() == DEFAULTS
    assert reader(Source("{}")).current() == DEFAULTS


def test_the_file_is_cached_for_30_seconds_then_read_again() -> None:
    clock, source = Clock(), Source('{"chat": false}')
    flags = reader(source, clock)

    assert flags.current().chat is False
    source.text = '{"chat": true}'
    clock.now += CACHE_SECONDS - 1
    assert flags.current().chat is False and source.reads == 1
    clock.now += 1
    assert flags.current().chat is True and source.reads == 2


@pytest.mark.parametrize("text", [
    "{not json", '{"chatt": false}', '{"chat": "no"}', '{"signup": 1}',
    '{"daily_question_limit": -1}', '{"daily_question_limit": 1.5}', '{"daily_question_limit": true}',
    '{"daily_question_limit": "5"}', "[]", "null",
])
def test_an_invalid_file_keeps_the_last_good_value(text: str, caplog: pytest.LogCaptureFixture) -> None:
    clock, source = Clock(), Source('{"chat": false}')
    flags = reader(source, clock)
    good = flags.current()
    source.text = text
    clock.now += CACHE_SECONDS

    with caplog.at_level(logging.WARNING):
        assert flags.current() == good

    event = [r for r in caplog.records if getattr(r, "event", "") == "feature_flags_unreadable"]
    assert len(event) == 1
    assert set(event[0].fields) == {"error_type"}   # never the content


def test_an_invalid_first_read_uses_the_defaults_and_the_next_read_waits_30_seconds() -> None:
    clock, source = Clock(), Source('{"chatt": false}')
    flags = reader(source, clock)

    assert flags.current() == DEFAULTS
    flags.current()
    assert source.reads == 1


def test_a_read_error_keeps_the_last_good_value() -> None:
    clock, source = Clock(), Source('{"signup": false}')
    flags = reader(source, clock)
    good = flags.current()
    source.text = TimeoutError("gcs")
    clock.now += CACHE_SECONDS

    assert flags.current() == good


def test_a_change_is_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    clock, source = Clock(), Source('{"chat": false}')
    flags = reader(source, clock)

    with caplog.at_level(logging.INFO):
        flags.current()
        clock.now += CACHE_SECONDS
        flags.current()   # same value: no event
        source.text = '{"chat": true}'
        clock.now += CACHE_SECONDS
        flags.current()

    events = [r.fields for r in caplog.records if getattr(r, "event", "") == "feature_flags_changed"]
    assert events == [{"chat": False, "signup": True, "daily_question_limit": 500},
                      {"chat": True, "signup": True, "daily_question_limit": 500}]


# ---------- the GCS reader ----------

class FakeBlob:
    def __init__(self, result: object) -> None:
        self.result, self.kwargs = result, None

    def download_as_text(self, **kwargs: object) -> str:
        self.kwargs = kwargs
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def fake_gcs(monkeypatch: pytest.MonkeyPatch, blob: FakeBlob) -> list[tuple[str, str]]:
    opened: list[tuple[str, str]] = []

    class Bucket:
        def __init__(self, name: str) -> None:
            self.name = name

        def blob(self, name: str) -> FakeBlob:
            opened.append((self.name, name))
            return blob

    client = types.SimpleNamespace(Client=lambda: types.SimpleNamespace(bucket=Bucket))
    monkeypatch.setattr("google.cloud.storage.Client", client.Client)
    return opened


def test_the_gcs_reader_gives_up_fast_and_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = FakeBlob('{"chat": false}')
    opened = fake_gcs(monkeypatch, blob)

    text = open_flag_file("gs://app-config/dir/flags.json").read_text()

    assert text == '{"chat": false}'
    assert opened == [("app-config", "dir/flags.json")]
    assert blob.kwargs == {"timeout": 2, "retry": None}


def test_the_gcs_reader_sees_a_new_version_of_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    # Like google-cloud-storage: a download stores the object's generation on the Blob, and a
    # later download from that Blob asks for that generation, which a versioned bucket still has
    versions = ['{"signup": false}']

    class VersionedBlob:
        def __init__(self) -> None:
            self.generation: int | None = None

        def download_as_text(self, **kwargs: object) -> str:
            if self.generation is None:
                self.generation = len(versions) - 1
            return versions[self.generation]

    class Bucket:
        def blob(self, name: str) -> VersionedBlob:
            return VersionedBlob()

    monkeypatch.setattr("google.cloud.storage.Client",
                        lambda: types.SimpleNamespace(bucket=lambda name: Bucket()))
    file = GcsFlagFile("gs://app-config/flags.json")

    assert file.read_text() == '{"signup": false}'
    versions.append('{"signup": true}')   # an operator uploads a new version
    assert file.read_text() == '{"signup": true}'


def test_a_missing_gcs_object_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.api_core.exceptions import NotFound

    fake_gcs(monkeypatch, FakeBlob(NotFound("no object")))

    assert GcsFlagFile("gs://app-config/flags.json").read_text() is None


def test_another_gcs_error_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_gcs(monkeypatch, FakeBlob(TimeoutError("slow")))

    with pytest.raises(TimeoutError):
        GcsFlagFile("gs://app-config/flags.json").read_text()


def test_a_gcs_client_that_cant_be_made_leaves_the_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_credentials() -> None:
        raise RuntimeError("no credentials")

    monkeypatch.setattr("google.cloud.storage.Client", no_credentials)
    file = open_flag_file("gs://app-config/flags.json")   # making the reader must not fail

    assert reader(file.read_text).current() == DEFAULTS


# ---------- the usage store ----------

class FakeConnection:
    def __init__(self, row: tuple | None) -> None:
        self.row, self.executed = row, []

    def execute(self, sql: str, params: dict | None = None) -> FakeConnection:
        self.executed.append((sql, params))
        return self

    def fetchone(self) -> tuple | None:
        return self.row


class FakePg:
    def __init__(self, row: tuple | None) -> None:
        self.conn, self.opened = FakeConnection(row), 0

    def connection(self, vectors: bool = True):
        self.opened += 1
        conn = self.conn

        class Context:
            def __enter__(self) -> FakeConnection:
                return conn

            def __exit__(self, *exc: object) -> None:
                return None
        return Context()


@pytest.mark.parametrize("limit", [0, -3])
def test_a_limit_of_zero_refuses_without_the_database(limit: int) -> None:
    pg = FakePg((1,))

    assert DailyUsageStore(pg).try_take_question(limit) is False
    assert pg.opened == 0


@pytest.mark.parametrize(("row", "allowed"), [((5,), True), (None, False)])
def test_a_returned_row_means_the_question_is_allowed(row: tuple | None, allowed: bool) -> None:
    pg = FakePg(row)
    store = DailyUsageStore(pg)

    assert store.try_take_question(10) is allowed
    assert store.try_take_question(10) is allowed

    statements = [item for item in pg.conn.executed if item[1] is not None]
    assert [params for _, params in statements] == [{"limit": 10}, {"limit": 10}]
    assert "ON CONFLICT (day)" in statements[0][0] and "%(limit)s" in statements[0][0]
    creates = [sql for sql, params in pg.conn.executed if params is None]
    assert len(creates) == 1 and "CREATE TABLE IF NOT EXISTS daily_usage" in creates[0]   # once per process
