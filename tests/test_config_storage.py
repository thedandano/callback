"""Tests for `callback config storage` and the env.json secrets hardening."""

from __future__ import annotations

import json
import stat

from typer.testing import CliRunner

from callback.cli import app
from callback.config import paths, settings
from tests.fixtures_config_storage import config_home  # noqa: F401

runner = CliRunner()
MODE = lambda: stat.S_IMODE(paths.env_file().stat().st_mode)  # noqa: E731
REMOTE_INPUT = "s3cret/pw\nAKIAKEY\nS3SECRET\n"
REMOTE_ARGS = [
    "config", "storage", "remote",
    "--database-url", "postgresql://callback@db.example.com:5432/callback",
    "--bucket", "my-bucket", "--endpoint", "http://localhost:9000",
]  # fmt: skip


def test_storage_local_writes_mode_and_locks_file(config_home):  # noqa: F811
    result = runner.invoke(app, ["config", "storage", "local"])

    assert (result.exit_code, json.loads(paths.env_file().read_text()), MODE()) == (
        0,
        {"CALLBACK_STORAGE": "local"},
        0o600,
    )


def test_storage_remote_saves_settings_without_switching_the_mode(config_home):  # noqa: F811
    result = runner.invoke(app, REMOTE_ARGS, input=REMOTE_INPUT)

    assert result.exit_code == 0
    assert json.loads(paths.env_file().read_text()) == {
        "CALLBACK_DATABASE_URL": "postgresql://callback:s3cret%2Fpw@db.example.com:5432/callback",
        "CALLBACK_BLOB_BUCKET": "my-bucket",
        "CALLBACK_BLOB_PREFIX": "callback",
        "CALLBACK_S3_ENDPOINT": "http://localhost:9000",
        "CALLBACK_S3_ACCESS_KEY_ID": "AKIAKEY",
        "CALLBACK_S3_SECRET_ACCESS_KEY": "S3SECRET",
    }
    assert "Storage is still local" in result.output
    assert "callback migrate --to remote --dry-run" in result.output
    assert MODE() == 0o600


def test_storage_remote_keeps_a_mode_that_is_already_set(config_home):  # noqa: F811
    runner.invoke(app, ["config", "storage", "local"])

    runner.invoke(app, REMOTE_ARGS, input=REMOTE_INPUT)

    assert json.loads(paths.env_file().read_text())["CALLBACK_STORAGE"] == "local"


def test_storage_local_refuses_while_remote_is_active_and_points_at_migrate(
    config_home,  # noqa: F811
):
    runner.invoke(app, ["config", "env", "set", "CALLBACK_STORAGE", "remote"])
    before = paths.env_file().read_text()

    result = runner.invoke(app, ["config", "storage", "local"])

    assert (result.exit_code, "callback migrate --to local" in result.output) == (1, True)
    assert paths.env_file().read_text() == before


def test_storage_remote_rejects_password_in_url(config_home):  # noqa: F811
    args = ["config", "storage", "remote", "--database-url", "postgresql://u:pw@h/db"]

    result = runner.invoke(app, args, input="x\n")

    assert (result.exit_code, paths.env_file().exists()) == (1, False)


def test_storage_remote_rejects_url_without_user_before_prompting(config_home):  # noqa: F811
    args = ["config", "storage", "remote", "--database-url", "postgresql://db.example.com/app"]

    result = runner.invoke(app, args)  # no input: any prompt would abort with a different error

    assert (result.exit_code, "user name" in result.output, paths.env_file().exists()) == (
        1,
        True,
        False,
    )


def test_storage_rejects_unknown_mode(config_home):  # noqa: F811
    assert runner.invoke(app, ["config", "storage", "cloud"]).exit_code == 1


def test_status_and_list_mask_secrets_but_keep_host(config_home):  # noqa: F811
    runner.invoke(app, REMOTE_ARGS, input=REMOTE_INPUT)

    out = runner.invoke(app, ["config", "env", "list"]).output.splitlines()

    assert out == [
        "CALLBACK_BLOB_BUCKET=my-bucket",
        "CALLBACK_BLOB_PREFIX=callback",
        "CALLBACK_DATABASE_URL=postgresql://callback:********@db.example.com:5432/callback",
        "CALLBACK_S3_ACCESS_KEY_ID=********",
        "CALLBACK_S3_ENDPOINT=http://localhost:9000",
        "CALLBACK_S3_SECRET_ACCESS_KEY=********",
    ]
    assert "s3cret" not in runner.invoke(app, ["config", "status"]).output


def test_env_set_locks_file(config_home):  # noqa: F811
    runner.invoke(app, ["config", "env", "set", "FOO", "bar"])

    assert MODE() == 0o600


def test_env_file_is_private(config_home):  # noqa: F811
    assert settings.env_file_is_private() is True  # missing file
    paths.env_file().parent.mkdir(parents=True)
    paths.env_file().write_text("{}")
    paths.env_file().chmod(0o600)
    assert settings.env_file_is_private() is True
    paths.env_file().chmod(0o640)
    assert settings.env_file_is_private() is False
    paths.env_file().chmod(0o606)
    assert settings.env_file_is_private() is False


def test_mask_database_url_cases():
    cases = {
        "postgresql://u:pw@db.example.com:5432/app": "postgresql://u:********@db.example.com:5432/app",
        "postgresql://u@db.example.com/app": "postgresql://u@db.example.com/app",
        "postgresql://u:p@ss@db.example.com/app": "postgresql://u:********@db.example.com/app",
        "postgresql://u:pw@h/app?sslpassword=x&password=y#frag": "postgresql://u:********@h/app",
        "postgresql://u:pw@[::1]:5432/app": "postgresql://u:********@[::1]:5432/app",
        "host=x password=y": settings.MASK,
        "postgresql://h/app?x=a@b": settings.MASK,
        "postgresql:///app": settings.MASK,
        "postgresql://u:pw@h:notaport/app": settings.MASK,
        "postgresql://u:pw@[bad/app": settings.MASK,
    }

    assert {url: settings.mask_database_url(url) for url in cases} == cases


def _bad_args(*, url="postgresql://callback@db.example.com/app", endpoint=""):
    return ["config", "storage", "remote", "--database-url", url, "--bucket", "b",
            "--endpoint", endpoint]  # fmt: skip


def test_storage_remote_rejects_bad_endpoint_and_url_shapes_before_saving(config_home):  # noqa: F811
    cases = [
        _bad_args(endpoint="http://minio.example.com:9000"),
        _bad_args(endpoint="not a url"),
        _bad_args(url="mysql://callback@db.example.com/app"),
        _bad_args(url="not a url"),
    ]

    results = [runner.invoke(app, args, input="x\n") for args in cases]

    actual = ([r.exit_code for r in results], paths.env_file().exists())
    assert actual == ([1, 1, 1, 1], False)
    assert "S3 endpoint must use https" in results[0].output
    assert "database URL must start with postgresql://" in results[2].output
