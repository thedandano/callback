"""Refuse to run a smoke script against real data.

The smoke scripts replace the registered resume and write test rows. In remote mode that
would hit the user's real database and bucket, so they only run on scratch storage.
"""

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

SCRATCH_ENV = "CALLBACK_SMOKE_SCRATCH"
TEST_MARKERS = ("smoke", "test")
_XDG_DEFAULTS = {
    "XDG_CONFIG_HOME": Path.home() / ".config",
    "XDG_DATA_HOME": Path.home() / ".local" / "share",
    "XDG_STATE_HOME": Path.home() / ".local" / "state",
}


def _looks_like_test(value: str) -> bool:
    return any(marker in value.lower() for marker in TEST_MARKERS)


def _problems() -> list[str]:
    found = []
    if "--scratch" not in sys.argv and os.environ.get(SCRATCH_ENV) != "1":
        found.append(f"pass --scratch (or set {SCRATCH_ENV}=1) to confirm this is scratch storage")
    for name, default in _XDG_DEFAULTS.items():
        value = os.environ.get(name)
        if not value or Path(value).expanduser().resolve() == default.resolve():
            found.append(f"set {name} to a scratch folder (it is unset or the default)")
    if os.environ.get("CALLBACK_STORAGE", "local").lower() == "remote":
        database = urlsplit(os.environ.get("CALLBACK_DATABASE_URL", "")).path.lstrip("/")
        prefix = os.environ.get("CALLBACK_BLOB_PREFIX", "")
        if not (_looks_like_test(database) or _looks_like_test(prefix)):
            found.append(
                "remote mode needs a database name or blob prefix containing 'smoke' or 'test'"
            )
    return found


def require_scratch() -> None:
    """Exit with a clear message unless the run is pointed at scratch storage.

    Call after `settings.apply_env_file()` so the storage mode is the one the run will use.
    """
    if problems := _problems():
        print(
            "Refusing to run: this script replaces your resume and writes test rows.",
            file=sys.stderr,
        )
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        raise SystemExit(2)
