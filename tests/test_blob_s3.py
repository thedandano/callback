"""S3Blobs unit tests: botocore's Stubber answers, so no server is needed."""

import os
import time
from unittest.mock import ANY

import pytest
from botocore.exceptions import ConnectTimeoutError
from botocore.stub import Stubber

from callback.config import paths
from callback.repositories.adapters.blob_s3 import S3Blobs
from callback.repositories.ports import (
    BlobKeyError,
    StorageError,
    StorageNotConfigured,
    StorageUnavailable,
)

BUCKET = "bkt"
KEY = "applications/2026-11-30/acme/resume.pdf"
SECRET = "SK"  # noqa: S105 - fake credential


@pytest.fixture
def blobs():
    return S3Blobs(
        BUCKET,
        prefix="p/",
        access_key_id="AK",
        secret_access_key=SECRET,
        endpoint_url="http://localhost:9000",
    )


@pytest.fixture
def stub(blobs):
    with Stubber(blobs.client) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def _head_params(key=KEY):
    return {"Bucket": BUCKET, "Key": f"p/{key}"}


def _not_found(stub, key=KEY):
    stub.add_client_error(
        "head_object",
        service_error_code="404",
        http_status_code=404,
        expected_params=_head_params(key),
    )


def test_client_ignores_ambient_aws_credentials_and_sets_retries_and_timeout(tmp_path, monkeypatch):
    creds = tmp_path / "credentials"
    creds.write_text("[default]\naws_access_key_id = LEAK\naws_secret_access_key = LEAK\n")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(creds))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "LEAK")

    client = S3Blobs(
        BUCKET,
        access_key_id="AK",
        secret_access_key=SECRET,
        endpoint_url="https://r2.example.com",
    ).client

    actual = (
        client._request_signer._credentials.access_key,
        client.meta.config.retries,
        client.meta.config.connect_timeout,
    )
    assert actual == ("AK", {"mode": "standard", "total_max_attempts": 3}, 5)


@pytest.mark.parametrize("endpoint", ["http://example.com", "ftp://x", "example.com"])
def test_plain_http_is_refused_except_localhost(endpoint):
    with pytest.raises(StorageNotConfigured, match="CALLBACK_S3_ENDPOINT"):
        S3Blobs(BUCKET, access_key_id="AK", secret_access_key=SECRET, endpoint_url=endpoint)


def test_write_target_is_a_cache_path_and_commit_uploads_it(blobs, stub):
    target = blobs.write_target(KEY)
    target.write_bytes(b"%PDF")
    stub.add_response("put_object", {}, {**_head_params(), "Body": ANY})

    blobs.commit(KEY, target)

    assert (target, target.read_bytes()) == (paths.blob_cache_dir() / KEY, b"%PDF")


def test_commit_uploads_a_file_outside_the_cache(blobs, stub, tmp_path):
    source = tmp_path / "sandbox" / "out.pdf"
    source.parent.mkdir()
    source.write_bytes(b"made")
    stub.add_response("put_object", {}, {**_head_params(), "Body": ANY})

    blobs.commit(KEY, source)


def test_local_path_downloads_when_missing_and_reuses_when_size_matches(blobs, stub, monkeypatch):
    downloads = []

    def fake_download(_bucket, key, dest):
        downloads.append(key)
        with open(dest, "wb") as out:
            out.write(b"abcd")

    monkeypatch.setattr(blobs.client, "download_file", fake_download)
    for _ in range(2):
        stub.add_response("head_object", {"ContentLength": 4}, _head_params())

    with blobs.local_path(KEY) as first:
        content = first.read_bytes()
    with blobs.local_path(KEY) as second:
        pass

    assert (content, downloads, second) == (b"abcd", [f"p/{KEY}"], paths.blob_cache_dir() / KEY)


def test_local_path_redownloads_when_remote_size_differs(blobs, stub, monkeypatch):
    blobs.write_target(KEY).write_bytes(b"old")

    def fake_download(_bucket, _key, dest):
        with open(dest, "wb") as out:
            out.write(b"newer")

    monkeypatch.setattr(blobs.client, "download_file", fake_download)
    stub.add_response("head_object", {"ContentLength": 5}, _head_params())

    with blobs.local_path(KEY) as path:
        assert path.read_bytes() == b"newer"


def test_local_path_of_a_gone_blob_raises_and_drops_the_cache_entry(blobs, stub):
    cached = blobs.write_target(KEY)
    cached.write_bytes(b"stale")
    _not_found(stub)

    with pytest.raises(BlobKeyError) as caught, blobs.local_path(KEY):
        pass

    assert (str(caught.value), cached.exists()) == (f"blob not found: {KEY!r}", False)


def test_forbidden_head_says_access_denied_or_missing(blobs, stub):
    stub.add_client_error(
        "head_object",
        service_error_code="403",
        http_status_code=403,
        expected_params=_head_params(),
    )

    with pytest.raises(StorageError) as caught, blobs.local_path(KEY):
        pass

    assert str(caught.value) == (
        f"blob head failed for {KEY!r}: access denied, "
        "or the key is missing (the bucket policy hides which)"
    )


def test_exists_list_and_delete(blobs, stub):
    stub.add_response("head_object", {"ContentLength": 1}, _head_params())
    _not_found(stub, "resumes/none.pdf")
    stub.add_response(
        "list_objects_v2",
        {"Contents": [{"Key": f"p/{KEY}"}], "IsTruncated": False},
        {"Bucket": BUCKET, "Prefix": "p/applications"},
    )
    stub.add_response("delete_object", {}, _head_params())

    actual = (
        blobs.exists(KEY),
        blobs.exists("resumes/none.pdf"),
        list(blobs.list("applications/")),
    )
    blobs.delete(KEY)

    assert actual == (True, False, [KEY])


def test_server_error_is_storage_unavailable_naming_the_key(blobs, stub):
    stub.add_client_error("head_object", service_error_code="InternalError", http_status_code=503)

    with pytest.raises(StorageUnavailable) as caught:
        blobs.exists(KEY)

    assert str(caught.value) == f"blob head failed for {KEY!r}: InternalError"


def test_connection_error_is_storage_unavailable_without_the_endpoint(blobs, monkeypatch):
    def boom(**_kwargs):
        raise ConnectTimeoutError(endpoint_url="http://secret-host:9000")

    monkeypatch.setattr(blobs.client, "head_object", boom)

    with pytest.raises(StorageUnavailable) as caught:
        blobs.exists(KEY)

    assert str(caught.value) == f"blob head failed for {KEY!r}: ConnectTimeoutError"


def test_access_denied_is_a_plain_storage_error(blobs, stub):
    stub.add_client_error("delete_object", service_error_code="AccessDenied", http_status_code=403)

    with pytest.raises(StorageError) as caught:
        blobs.delete(KEY)

    assert (type(caught.value), str(caught.value)) == (
        StorageError,
        f"blob delete failed for {KEY!r}: AccessDenied",
    )


def test_bad_keys_keep_todays_error_text(blobs):
    with pytest.raises(BlobKeyError, match=r"blob key must not contain '\.\.'"):
        blobs.write_target("resumes/../x.pdf")


def test_stale_cache_files_are_purged_on_build_and_fresh_ones_kept():
    root = paths.blob_cache_dir() / "applications"
    root.mkdir(parents=True)
    old, fresh = root / "old.pdf", root / "fresh.pdf"
    old.write_bytes(b"x")
    fresh.write_bytes(b"y")
    stale = time.time() - 25 * 60 * 60
    os.utime(old, (stale, stale))

    S3Blobs(BUCKET, access_key_id="AK", secret_access_key=SECRET)

    assert (old.exists(), fresh.exists()) == (False, True)
