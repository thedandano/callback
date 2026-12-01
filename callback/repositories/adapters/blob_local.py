"""BlobStore over local folders, one root per namespace.

Keys look like "resumes/primary.pdf" or "applications/2026-11-30/acme-dev/resume.pdf". The first
segment picks the root (`resumes` -> inputs folder, `applications` -> applications folder); the
rest is a path under it. Roots resolve from `config.paths` on each call, so an env override or a
test redirect is honored.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath

from callback.config import paths
from callback.repositories.ports import BlobKeyError

_NAMESPACE_ROOTS: dict[str, Callable[[], Path]] = {
    "resumes": lambda: paths.inputs_dir(),
    "applications": lambda: paths.apps_dir(),
}


def _split_key(key: str) -> tuple[str, PurePosixPath]:
    """Validate a key and split it into (namespace, relative path)."""
    if key.startswith(("/", "\\")) or PureWindowsPath(key).is_absolute():
        raise BlobKeyError(f"blob key must be relative: {key!r}")
    parts = key.replace("\\", "/").split("/")
    if ".." in parts:
        raise BlobKeyError(f"blob key must not contain '..': {key!r}")
    namespace, *rest = [part for part in parts if part not in ("", ".")] or [""]
    if namespace not in _NAMESPACE_ROOTS:
        raise BlobKeyError(f"unknown blob namespace {namespace!r} in key {key!r}")
    return namespace, PurePosixPath(*rest)


class LocalBlobs:
    def _path(self, key: str) -> Path:
        namespace, relative = _split_key(key)
        if not relative.parts:
            raise BlobKeyError(f"blob key names a namespace, not a file: {key!r}")
        return _NAMESPACE_ROOTS[namespace]().joinpath(*relative.parts)

    @contextmanager
    def local_path(self, key: str) -> Iterator[Path]:
        yield self._path(key)

    def write_target(self, key: str) -> Path:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def commit(self, key: str, path: Path) -> None:
        if path.resolve() != self._path(key).resolve():
            self.put_file(key, path)

    def put_file(self, key: str, path: Path) -> None:
        shutil.copy2(path, self.write_target(key))

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def list(self, prefix: str) -> Iterator[str]:
        namespace, relative = _split_key(prefix)
        root = _NAMESPACE_ROOTS[namespace]()
        if not root.is_dir():
            return
        start = "/".join([namespace, *relative.parts])
        for file in sorted(p for p in root.rglob("*") if p.is_file()):
            key = f"{namespace}/{file.relative_to(root).as_posix()}"
            if key.startswith(start):
                yield key

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)
