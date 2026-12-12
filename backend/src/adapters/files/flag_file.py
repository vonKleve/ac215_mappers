"""The feature flag file (application/feature_flags.py): a JSON object in a GCS bucket in the
cloud, a local file in Compose and tests. This module only fetches the text; the application
layer parses and checks it."""
from pathlib import Path
from typing import Protocol

READ_TIMEOUT_S = 2   # a request may wait on this read, so it must not wait long


class FlagFile(Protocol):
    def read_text(self) -> str | None:
        """The file's text, or None when the file does not exist (the normal state before
        anyone sets a flag). Any other failure raises."""


class GcsFlagFile:
    def __init__(self, uri: str) -> None:
        self._bucket_name, _, self._name = uri.removeprefix("gs://").partition("/")
        self._bucket = None

    def read_text(self) -> str | None:
        from google.api_core.exceptions import NotFound
        from google.cloud import storage   # imported here: only the cloud app needs it

        # The client is made on the first read, not in __init__, so a failure to make it (e.g. no
        # credentials) is an unreadable file, handled by the reader, not an error on every request
        if self._bucket is None:
            self._bucket = storage.Client().bucket(self._bucket_name)
        # A new Blob on every read: a download stores the object's generation on the Blob, and the
        # next download from that Blob asks for that generation. The config bucket keeps old
        # versions, so a reused Blob would serve the first version it read until the app restarts.
        blob = self._bucket.blob(self._name)
        # retry=None: the default retry can hold a request for up to 120 s during a GCS outage
        try:
            return blob.download_as_text(timeout=READ_TIMEOUT_S, retry=None)
        except NotFound:
            return None


class LocalFlagFile:
    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    def read_text(self) -> str | None:
        try:
            return self._path.read_text()
        except FileNotFoundError:
            return None


def open_flag_file(location: str) -> FlagFile:
    """`gs://<bucket>/<object>` is a GCS object, anything else a local path."""
    return GcsFlagFile(location) if location.startswith("gs://") else LocalFlagFile(location)
