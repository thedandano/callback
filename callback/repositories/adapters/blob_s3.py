"""BlobStore over boto3 (endpoint_url for R2 or MinIO).

Stub: `repositories/storage.py` does not select it yet. A later milestone fills it in.
"""

from __future__ import annotations


class S3Blobs:
    def __init__(self, bucket: str, prefix: str = "", endpoint_url: str | None = None) -> None:
        raise NotImplementedError("the S3 blob adapter is not built yet")
