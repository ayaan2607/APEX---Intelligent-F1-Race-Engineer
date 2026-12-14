"""Processed Parquet datasets: atomic, deterministic writes with SHA-256 checks.

Files are laid out Hive-style under ``<root>`` (e.g. ``data/processed``), for example
``telemetry/kind=car_data/season=2024/session_id=2024-01-R/data.parquet``, so Polars
can scan a season lazily and prune by partition. A file is written to a temporary
name and renamed into place, so a crash never leaves a half-written file under the
final name. The same frame always gives the same bytes (fixed compression and no
timestamps in the metadata), so a rebuilt file can be compared with its recorded
hash.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import polars as pl

COMPRESSION: Final = "zstd"
COMPRESSION_LEVEL = 3


class ParquetIntegrityError(RuntimeError):
    """A file is missing, unreadable, or does not match its recorded hash."""


@dataclass(frozen=True)
class WrittenFile:
    """A file written by :class:`ParquetStore`."""

    relative_path: str
    sha256: str
    size_bytes: int
    row_count: int


def file_sha256(path: Path) -> str:
    """SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class ParquetStore:
    """Writes and verifies Parquet files under a root directory.

    Args:
        root: Root of processed datasets.
    """

    def __init__(self, root: Path) -> None:
        """Create the store; directories are created on first write."""
        self._root = root

    def path(self, relative: str) -> Path:
        """Absolute path of a stored file."""
        return self._root / relative

    def write(self, frame: pl.DataFrame, relative: str) -> WrittenFile:
        """Write ``frame`` atomically and confirm it reads back.

        Raises:
            ParquetIntegrityError: If the written file does not read back with the
                same number of rows.
        """
        target = self._root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        frame.write_parquet(
            temporary,
            compression=COMPRESSION,
            compression_level=COMPRESSION_LEVEL,
            statistics=True,
        )
        rows = pl.scan_parquet(temporary).select(pl.len()).collect().item()
        if rows != frame.height:
            temporary.unlink(missing_ok=True)
            raise ParquetIntegrityError(f"{relative}: wrote {frame.height} rows, read {rows}")
        temporary.replace(target)
        return WrittenFile(
            relative_path=relative,
            sha256=file_sha256(target),
            size_bytes=target.stat().st_size,
            row_count=frame.height,
        )

    def verify(self, relative: str, sha256: str) -> None:
        """Check a stored file against its recorded hash.

        Raises:
            ParquetIntegrityError: If the file is missing or its hash differs.
        """
        target = self._root / relative
        if not target.is_file():
            raise ParquetIntegrityError(f"{relative} is missing")
        if file_sha256(target) != sha256:
            raise ParquetIntegrityError(f"{relative} does not match its recorded SHA-256")

    def read(self, relative: str) -> pl.DataFrame:
        """Read a stored file."""
        return pl.read_parquet(self._root / relative)


__all__ = ["ParquetIntegrityError", "ParquetStore", "WrittenFile", "file_sha256"]
