"""Fixtures that run the BlobStore contract on MinIO (marked `integration`).

Reads the server from env vars; `docker/storage.yml` credentials work as-is:

    docker compose -f docker/storage.yml up -d --wait
    export CALLBACK_TEST_S3_ENDPOINT=http://localhost:9000
    export CALLBACK_TEST_S3_ACCESS_KEY_ID=callback-dev-only
    export CALLBACK_TEST_S3_SECRET_ACCESS_KEY=callback-dev-only

Without them the tests skip locally, and fail under CI so a missing service cannot pass quietly.
"""

import os
import uuid
from collections.abc import Iterator

import pytest
from botocore.exceptions import ClientError

from callback.repositories.adapters.blob_s3 import S3Blobs

ENDPOINT_ENV = "CALLBACK_TEST_S3_ENDPOINT"
ACCESS_KEY_ENV = "CALLBACK_TEST_S3_ACCESS_KEY_ID"
SECRET_KEY_ENV = "CALLBACK_TEST_S3_SECRET_ACCESS_KEY"  # noqa: S105 - env var name, not a secret
BUCKET = "callback-test"

BLOB_BACKENDS = [
    "local",
    pytest.param("s3", marks=pytest.mark.integration),
]


def minio_settings() -> dict[str, str]:
    values = {name: os.environ.get(name) for name in (ENDPOINT_ENV, ACCESS_KEY_ENV, SECRET_KEY_ENV)}
    missing = [name for name, value in values.items() if not value]
    if missing:
        message = f"{', '.join(missing)} not set; point them at a MinIO server"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    return {
        "endpoint_url": os.environ[ENDPOINT_ENV],
        "access_key_id": os.environ[ACCESS_KEY_ENV],
        "secret_access_key": os.environ[SECRET_KEY_ENV],
    }


@pytest.fixture
def s3_blobs() -> Iterator[S3Blobs]:
    """An S3Blobs under a unique prefix, emptied afterwards."""
    prefix = f"test-{uuid.uuid4().hex}/"
    blobs = S3Blobs(BUCKET, prefix=prefix, **minio_settings())
    try:
        blobs.client.head_bucket(Bucket=BUCKET)
    except ClientError:
        blobs.client.create_bucket(Bucket=BUCKET)
    yield blobs
    pages = blobs.client.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix)
    for page in pages:
        for item in page.get("Contents", []):
            blobs.client.delete_object(Bucket=BUCKET, Key=item["Key"])
