"""The env.json settings file callback owns, independent of any MCP host config.

Read at server startup, before anything that caches env vars (e.g. the
LangSmith SDK) gets a chance to read the process environment first.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from collections.abc import MutableMapping
from urllib.parse import urlsplit

from callback.config import paths

logger = logging.getLogger(__name__)
ENV_NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
ENV_FILE_MODE = 0o600
MASK = "********"


def env_file_is_private() -> bool:
    """True when env.json is missing or no group/other permission bit is set."""
    path = paths.env_file()
    if not path.exists():
        return True
    return not stat.S_IMODE(path.stat().st_mode) & (stat.S_IRWXG | stat.S_IRWXO)


def s3_endpoint_problem(url: str) -> str | None:
    """Why `url` cannot be an S3 endpoint, or None. https, or http only on a loopback host.

    The message never echoes the URL.
    """
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
    except ValueError:
        return "is not a valid URL"
    if not host or parsed.scheme not in ("http", "https"):
        return "must be an http(s) URL with a host"
    if parsed.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"}:
        return "must use https (plain http only for localhost, 127.0.0.1 or ::1)"
    return None


def mask_database_url(url: str) -> str:
    """Show scheme://user:***@host:port/path; fail closed to a full mask if unsure.

    Query and fragment are dropped (they can carry password=/sslpassword=).
    """
    if "://" not in url:
        return MASK  # keyword DSNs ("host=x password=y") and other non-URL forms
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return MASK
    if not host or ("@" in url and "@" not in parts.netloc):
        return MASK
    host = f"[{host}]" if ":" in host else host
    userinfo = ""
    if parts.username is not None:
        userinfo = parts.username + (f":{MASK}" if parts.password is not None else "") + "@"
    port_part = f":{port}" if port is not None else ""
    return f"{parts.scheme}://{userinfo}{host}{port_part}{parts.path}"


def read_env_file() -> dict[str, str]:
    """Return the env var overrides stored in env.json, or {} if it doesn't exist."""
    path = paths.env_file()
    if not path.exists():
        return {}

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        # e.g. path is a directory, or permissions deny access. Converted into
        # the same ValueError every caller already knows how to handle
        # gracefully, rather than a startup-crashing exception class.
        raise ValueError(f"{path} could not be read: {exc}") from exc

    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc.msg}") from exc

    if not isinstance(loaded, dict) or not all(
        isinstance(key, str) and ENV_NAME_RE.fullmatch(key) and isinstance(value, str)
        for key, value in loaded.items()
    ):
        raise ValueError(f"{path} must be a JSON object of valid env-var names and string values")

    return loaded


def apply_env_file(environ: MutableMapping[str, str] = os.environ) -> None:
    """Load env.json into environ, without overriding keys already present there."""
    loaded_keys = []
    for key, value in read_env_file().items():
        if key in {"HOME", "XDG_CONFIG_HOME"}:
            # These variables locate env.json. Applying a value stored inside the
            # file would relocate where the next call looks, splitting settings.
            logger.warning(
                "Ignoring %s set inside %s — it can't relocate the "
                "file it was read from. Set it in the process environment instead.",
                key,
                paths.env_file(),
            )
            continue
        if key in environ:
            continue
        environ[key] = value
        loaded_keys.append(key)

    if loaded_keys:
        logger.info(
            "Loaded env vars from %s: %s",
            paths.env_file(),
            ", ".join(sorted(loaded_keys)),
        )
