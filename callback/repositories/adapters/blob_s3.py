"""BlobStore over boto3 (endpoint_url for R2 or MinIO).

Object keys are `<prefix><key>`. Files live in a local cache (`paths.blob_cache_dir()`):
`write_target` returns a cache path, `commit` uploads from any path, `local_path` downloads into
the cache when the file is missing or its size differs from the remote object. Cache files older
than 24 h are purged when the adapter is built. Failures never fall back to local storage.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

from boto3.exceptions import Boto3Error
from boto3.session import Session
from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from callback.config import paths
from callback.repositories.adapters.blob_local import _split_key
from callback.repositories.ports import BlobKeyError, StorageError, StorageUnavailable

logger = logging.getLogger(__name__)

_CACHE_MAX_AGE_S = 24 * 60 * 60
_NOT_FOUND_CODES = {"404", "NoSuchKey", "NotFound"}
_UNAVAILABLE_STATUS_MIN = 500
_FORBIDDEN = 403
_PLAIN_HTTP_HOSTS = {"localhost", "127.0.0.1"}


class _NotFoundError(StorageError):
    """Internal: the object does not exist."""


class S3Blobs:
    def __init__(
        self,
        bucket: str,
        *,
        access_key_id: str,
        secret_access_key: str,
        prefix: str = "",
        endpoint_url: str | None = None,
        region_name: str = "us-east-1",
    ) -> None:
        _require_https(endpoint_url)
        self._bucket = bucket
        self._prefix = prefix
        # Explicit credentials: boto3 then skips its default chain (env vars, ~/.aws).
        self.client: BaseClient = Session(
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            region_name=region_name,
        ).client(
            "s3",
            endpoint_url=endpoint_url,
            config=Config(
                retries={"mode": "standard", "total_max_attempts": 3},
                connect_timeout=5,
                read_timeout=30,
                s3={"addressing_style": "path"},
            ),
        )
        _purge_cache()

    def _validated(self, key: str) -> tuple[str, Path]:
        """Return (object key, cache path) for a valid key."""
        namespace, relative = _split_key(key)
        if not relative.parts:
            raise BlobKeyError(f"blob key names a namespace, not a file: {key!r}")
        clean = "/".join([namespace, *relative.parts])
        return self._prefix + clean, paths.blob_cache_dir().joinpath(namespace, *relative.parts)

    @contextmanager
    def local_path(self, key: str) -> Iterator[Path]:
        object_key, cached = self._validated(key)
        remote_size = self._remote_size(key, object_key)
        if remote_size is None:
            cached.unlink(missing_ok=True)  # never serve a copy of an object that is gone
            raise BlobKeyError(f"blob not found: {key!r}")
        # shortcut: size-only freshness check, a same-size remote change is missed until the
        # cache purge; upgrade to an ETag compare if resumes get replaced in place.
        if not cached.is_file() or cached.stat().st_size != remote_size:
            self._download(key, object_key, cached)
        yield cached

    def write_target(self, key: str) -> Path:
        _, cached = self._validated(key)
        cached.parent.mkdir(parents=True, exist_ok=True)
        return cached

    def commit(self, key: str, path: Path) -> bool:
        self.put_file(key, path)
        return True

    def put_file(self, key: str, path: Path) -> None:
        object_key, _ = self._validated(key)
        with path.open("rb") as body, _translate("upload", key):
            self.client.put_object(Bucket=self._bucket, Key=object_key, Body=body)

    def exists(self, key: str) -> bool:
        object_key, _ = self._validated(key)
        return self._remote_size(key, object_key) is not None

    def list(self, prefix: str) -> Iterator[str]:
        namespace, relative = _split_key(prefix)
        start = "/".join([namespace, *relative.parts])
        pages = self.client.get_paginator("list_objects_v2").paginate(
            Bucket=self._bucket, Prefix=self._prefix + start
        )
        with _translate("list", prefix):
            for page in pages:
                for item in page.get("Contents", []):
                    yield item["Key"][len(self._prefix) :]

    def delete(self, key: str) -> None:
        object_key, _ = self._validated(key)
        with _translate("delete", key):
            self.client.delete_object(Bucket=self._bucket, Key=object_key)

    def _remote_size(self, key: str, object_key: str) -> int | None:
        """The object's size, or None when it does not exist."""
        try:
            with _translate("head", key):
                head = self.client.head_object(Bucket=self._bucket, Key=object_key)
        except _NotFoundError:
            return None
        return int(head["ContentLength"])

    def _download(self, key: str, object_key: str, cached: Path) -> None:
        cached.parent.mkdir(parents=True, exist_ok=True)
        partial = cached.with_name(f"{cached.name}.part-{os.getpid()}")
        try:
            with _translate("download", key):
                self.client.download_file(self._bucket, object_key, str(partial))
            partial.replace(cached)
        finally:
            partial.unlink(missing_ok=True)


def _require_https(endpoint_url: str | None) -> None:
    if endpoint_url is None:
        return
    parsed = urlparse(endpoint_url)
    if parsed.scheme == "https" or (
        parsed.scheme == "http" and parsed.hostname in _PLAIN_HTTP_HOSTS
    ):
        return
    raise StorageError("S3 endpoint must use https (plain http only for localhost)")


def _purge_cache() -> None:
    cutoff = time.time() - _CACHE_MAX_AGE_S
    root = paths.blob_cache_dir()
    if not root.is_dir():
        return
    for file in root.rglob("*"):
        try:
            if file.is_file() and file.stat().st_mtime < cutoff:
                file.unlink()
        except OSError as exc:
            logger.warning("could not purge blob cache file %s: %s", file, exc)


@contextmanager
def _translate(operation: str, key: str) -> Iterator[None]:
    """Turn boto errors into storage errors. Messages carry the key, never the endpoint or keys."""
    try:
        yield
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
        if operation == "head" and code in _NOT_FOUND_CODES:
            raise _NotFoundError(key) from exc
        message = f"blob {operation} failed for {key!r}: {code or 'unknown error'}"
        if status == _FORBIDDEN and operation in ("head", "download"):
            message = (
                f"blob {operation} failed for {key!r}: access denied, "
                "or the key is missing (the bucket policy hides which)"
            )
        logger.warning("%s (http %s)", message, status)
        if status >= _UNAVAILABLE_STATUS_MIN:
            raise StorageUnavailable(message) from exc
        raise StorageError(message) from exc
    except (BotoCoreError, Boto3Error) as exc:
        message = f"blob {operation} failed for {key!r}: {type(exc).__name__}"
        logger.warning("%s; storage unreachable, no local fallback", message)
        raise StorageUnavailable(message) from exc
