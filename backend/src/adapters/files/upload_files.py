"""Where the original uploaded files are kept: a private GCS bucket in the cloud, a folder locally.

Objects are named patients/<patient id>/<upload id>/<file name>. The app's service account is the
only reader and writer of the bucket (infra/src/service_accounts.py).
"""
from pathlib import Path
from typing import Protocol


class UploadFiles(Protocol):
    def put(self, name: str, data: bytes, content_type: str) -> None: ...

    def delete_prefix(self, prefix: str) -> int:
        """Delete every object under `prefix`; how many there were."""


class GcsUploadFiles:
    def __init__(self, bucket: str) -> None:
        from google.cloud import storage   # imported here: only the cloud app needs it

        self._bucket = storage.Client().bucket(bucket)

    def put(self, name: str, data: bytes, content_type: str) -> None:
        self._bucket.blob(name).upload_from_string(data, content_type=content_type)

    def delete_prefix(self, prefix: str) -> int:
        blobs = list(self._bucket.list_blobs(prefix=prefix))
        for blob in blobs:
            blob.delete()
        return len(blobs)


class LocalUploadFiles:
    """For Compose and tests: the same names, as paths under a folder."""

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root)

    def put(self, name: str, data: bytes, content_type: str) -> None:
        path = self._root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def delete_prefix(self, prefix: str) -> int:
        folder = self._root / prefix
        if not folder.is_dir():
            return 0
        paths = sorted(folder.rglob("*"), reverse=True)   # deepest first, so folders are empty
        count = sum(path.is_file() for path in paths)
        for path in paths:
            if path.is_file():
                path.unlink()
            else:
                path.rmdir()
        folder.rmdir()
        return count
