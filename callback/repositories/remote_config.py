"""Build, validate and save the remote-storage settings in env.json.

Shared by `callback config storage remote` (values typed at a prompt) and the `migrate_storage`
tool (values the user typed into the host's own form, so they never pass through the agent).
Secrets are written only to env.json (mode 0600) and are never logged or returned.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from urllib.parse import quote, urlsplit

from callback.config import paths, settings
from callback.repositories.atomic import write_json_atomic

STORAGE_ENV = "CALLBACK_STORAGE"


class RemoteConfigError(ValueError):
    """A remote-storage setting is malformed."""


def check_database_url(url: str) -> None:
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise RemoteConfigError("database URL is not a valid URL") from exc
    if parts.scheme.split("+")[0] not in ("postgresql", "postgres"):
        raise RemoteConfigError("database URL must start with postgresql://")
    if parts.password is not None or not parts.hostname or not parts.username:
        raise RemoteConfigError(
            "database URL must look like scheme://user@host/db: "
            "a user name, a host, and no password (you are prompted for it)"
        )


def url_with_password(url: str, password: str) -> str:
    parts = urlsplit(url)
    netloc = f"{parts.username}:{quote(password, safe='')}@{parts.hostname}"
    netloc += f":{parts.port}" if parts.port else ""
    return parts._replace(netloc=netloc).geturl()


def remote_env_values(
    *,
    database_url: str,
    password: str,
    bucket: str,
    prefix: str,
    endpoint: str,
    access_key_id: str,
    secret_access_key: str,
) -> dict[str, str]:
    check_database_url(database_url)
    return {
        "CALLBACK_DATABASE_URL": url_with_password(database_url, password),
        "CALLBACK_BLOB_BUCKET": bucket,
        "CALLBACK_BLOB_PREFIX": prefix,
        "CALLBACK_S3_ENDPOINT": endpoint,
        "CALLBACK_S3_ACCESS_KEY_ID": access_key_id,
        "CALLBACK_S3_SECRET_ACCESS_KEY": secret_access_key,
    }


def save_env(values: Mapping[str, str]) -> None:
    """Merge `values` into env.json and force owner-only permissions (it holds secrets)."""
    env = settings.read_env_file()
    env.update(values)
    path = paths.env_file()
    write_json_atomic(path, env)
    path.chmod(settings.ENV_FILE_MODE)


def save_remote_settings(values: Mapping[str, str]) -> None:
    """Save elicited settings and make them visible to this process (no restart needed)."""
    save_env(values)
    for name, value in values.items():
        os.environ[name] = value


def set_storage_mode(mode: str) -> None:
    """Write CALLBACK_STORAGE to env.json. The running process keeps its mode until restarted."""
    save_env({STORAGE_ENV: mode})
