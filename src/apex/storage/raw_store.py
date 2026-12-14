"""Raw response store: unmodified provider responses on disk, indexed in PostgreSQL.

Files live under ``<root>/<provider>/<endpoint>/`` and are named by request and
content hash, so a changed response is written to a new file and the original is
kept. Each fetch adds a ``meta.raw_artifact`` row; :meth:`RawStore.latest` serves the
newest one as a cache and verifies its SHA-256 before trusting it.

Large responses (telemetry) may be stored gzip-compressed (``.json.gz``). The
recorded SHA-256 and size are always those of the response bytes as received, so
compression never changes an artifact's identity; gzip is written without a
timestamp, so the same response always gives the same file.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import Engine, insert, select

from apex.domain.enums import Provider
from apex.storage.schema import raw_artifact


class RawStoreIntegrityError(RuntimeError):
    """A cached file is missing or no longer matches its recorded hash."""


@dataclass(frozen=True)
class StoredArtifact:
    """A raw response held by the store."""

    artifact_id: uuid.UUID
    storage_path: str
    sha256: str
    fetched_at: datetime
    http_status: int | None
    content: bytes


def _params_hash(params: dict[str, str]) -> str:
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _endpoint_dir(endpoint: str) -> str:
    stem = endpoint.removesuffix(".json").strip("/")
    safe = re.sub(r"[^A-Za-z0-9_./-]", "_", stem).replace("..", "_")
    return safe or "root"


class RawStore:
    """Stores and retrieves raw responses.

    Args:
        engine: Database engine (``meta`` schema).
        root: Directory for raw files (e.g. ``data/raw``).
    """

    def __init__(self, engine: Engine, root: Path) -> None:
        """Create the store; ``root`` is created on first write."""
        self._engine = engine
        self._root = root

    def latest(
        self, provider: Provider, endpoint: str, params: dict[str, str]
    ) -> StoredArtifact | None:
        """Return the newest stored response for a request, if any.

        Raises:
            RawStoreIntegrityError: If the file is missing or its hash differs.
        """
        query = (
            select(raw_artifact)
            .where(
                raw_artifact.c.provider == provider.value,
                raw_artifact.c.endpoint == endpoint,
                raw_artifact.c.request_params == params,
            )
            .order_by(raw_artifact.c.fetched_at.desc())
            .limit(1)
        )
        with self._engine.connect() as connection:
            row = connection.execute(query).mappings().first()
        if row is None:
            return None
        path = self._root / row["storage_path"]
        if not path.is_file():
            raise RawStoreIntegrityError(f"cached file {path} is missing")
        stored = path.read_bytes()
        try:
            content = gzip.decompress(stored) if path.suffix == ".gz" else stored
        except (OSError, EOFError) as exc:
            raise RawStoreIntegrityError(f"cached file {path} is not valid gzip") from exc
        if hashlib.sha256(content).hexdigest() != row["sha256"]:
            raise RawStoreIntegrityError(f"cached file {path} does not match its SHA-256")
        return StoredArtifact(
            artifact_id=row["artifact_id"],
            storage_path=row["storage_path"],
            sha256=row["sha256"],
            fetched_at=row["fetched_at"],
            http_status=row["http_status"],
            content=content,
        )

    def save(
        self,
        *,
        run_id: uuid.UUID,
        provider: Provider,
        endpoint: str,
        params: dict[str, str],
        content: bytes,
        fetched_at: datetime,
        http_status: int,
        licence_note: str | None,
        compress: bool = False,
    ) -> StoredArtifact:
        """Write a response to disk (if new) and record it.

        Args:
            run_id: Run that fetched the response.
            provider: Provider of the response.
            endpoint: Request path.
            params: Request parameters.
            content: Response body as received.
            fetched_at: When it was received.
            http_status: HTTP status.
            licence_note: Licence terms recorded with the artifact.
            compress: Store the file gzip-compressed.

        Returns:
            The stored artifact.
        """
        sha = hashlib.sha256(content).hexdigest()
        relative = (
            Path(provider.value)
            / _endpoint_dir(endpoint)
            / f"{_params_hash(params)[:16]}-{sha[:16]}.json{'.gz' if compress else ''}"
        )
        path = self._root / relative
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.name + ".tmp")
            temporary.write_bytes(gzip.compress(content, mtime=0) if compress else content)
            temporary.replace(path)
        artifact_id = uuid.uuid4()
        storage_path = relative.as_posix()
        with self._engine.begin() as connection:
            connection.execute(
                insert(raw_artifact).values(
                    artifact_id=artifact_id,
                    run_id=run_id,
                    provider=provider.value,
                    endpoint=endpoint,
                    request_params=params,
                    storage_path=storage_path,
                    sha256=sha,
                    size_bytes=len(content),
                    fetched_at=fetched_at,
                    http_status=http_status,
                    licence_note=licence_note,
                )
            )
        return StoredArtifact(
            artifact_id=artifact_id,
            storage_path=storage_path,
            sha256=sha,
            fetched_at=fetched_at,
            http_status=http_status,
            content=content,
        )
