"""Where document files live (ADR-0015).

A file is written completely under a temporary name, flushed to disk and then renamed
into place in one step, so a reader finds either no file or a whole one. The database
records a file as ready only after that, with its checksum, and readers check it.
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

PARTIAL = ".part"
_KEY = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.pdf$")


@dataclass(frozen=True, slots=True)
class StoredFile:
    name: str
    modified_at: datetime


class Storage(Protocol):
    async def write(self, key: str, data: bytes) -> None:
        """Store ``data`` under ``key`` completely or not at all, replacing any file there."""
        ...

    async def read(self, key: str) -> bytes | None:
        """The file's bytes, or ``None`` if there is no such file."""
        ...

    async def delete(self, name: str) -> None: ...

    async def files(self) -> list[StoredFile]:
        """Every stored file, including partial ones a crash left behind."""
        ...


def _checked(key: str) -> str:
    if not _KEY.fullmatch(key):
        raise ValueError(f"not a document file name: {key!r}")
    return key


class LocalStorage:
    """A directory: a mounted volume shared by the API and the worker."""

    def __init__(self, root: Path) -> None:
        self._root = root

    async def write(self, key: str, data: bytes) -> None:
        await asyncio.to_thread(self._write, _checked(key), data)

    def _write(self, key: str, data: bytes) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        final = self._root / key
        partial = self._root / f"{key}{PARTIAL}"
        with partial.open("wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        partial.replace(final)
        if os.name == "posix":
            # Persist the rename itself.
            directory = os.open(self._root, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    async def read(self, key: str) -> bytes | None:
        path = self._root / _checked(key)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            return None

    async def delete(self, name: str) -> None:
        path = self._root / name
        if path.parent != self._root:
            raise ValueError(f"not a stored file: {name!r}")
        await asyncio.to_thread(path.unlink, missing_ok=True)

    async def files(self) -> list[StoredFile]:
        return await asyncio.to_thread(self._files)

    def _files(self) -> list[StoredFile]:
        if not self._root.is_dir():
            return []
        return [
            StoredFile(path.name, datetime.fromtimestamp(path.stat().st_mtime, tz=UTC))
            for path in self._root.iterdir()
            if path.is_file()
        ]
