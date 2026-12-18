"""Building blocks shared by ingestion pipelines.

* :class:`CachingFetcher` serves responses from the raw store when they are still
  fresh and otherwise fetches, saves the raw bytes, and only then returns them.
* Small helpers turn models into rows and validation failures or value changes
  into quality issues.
* :class:`KeyedRows` deduplicates rows by primary key, and
  :func:`count_stale_rows` counts stored rows a provider no longer returns.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import Connection, Table, select

from apex.core.clock import Clock
from apex.domain.enums import Provider
from apex.domain.quality import QualityIssue, Severity
from apex.ingestion.runs import RunRecorder
from apex.sources.http import PoliteHttpClient, RawResponse
from apex.storage.raw_store import RawStore, RawStoreIntegrityError
from apex.storage.repositories.reference import UpsertResult

logger = logging.getLogger(__name__)

IsFresh = Callable[[str, dict[str, str], datetime], bool]
"""``(endpoint, params, fetched_at) -> bool``: may a cached response be reused?"""

Validate = Callable[[str, dict[str, str], RawResponse], None]
"""``(endpoint, params, response)``: checks a response before it is cached; raises
``ValueError`` if it is unusable."""

ToRequest = Callable[[str, dict[str, str]], tuple[str, dict[str, str]]]
"""Maps cache-key ``(endpoint, params)`` to the actual HTTP ``(path, params)``."""


class ResponseValidationError(RuntimeError):
    """Every attempt returned a response that failed validation; nothing was cached."""


class CachingFetcher:
    """Fetches through the raw store.

    Args:
        http: Rate-limited HTTP client.
        store: Raw store.
        recorder: Run being recorded (for stats and issues).
        clock: Clock.
        provider: Provider the responses come from.
        licence_note: Stored with every raw artifact.
        is_fresh: Cache policy.
        refresh: Ignore the cache (mutable, e.g. to retry a season).
        accept_status: Non-2xx statuses that are valid answers for this provider.
        validate: Optional check run on every response, fetched or cached. A fetched
            response that fails it is not stored and the request is retried; a
            cached one that fails it is reported and fetched again.
        validation_attempts: Requests made before giving up on invalid responses.
        compress: Store raw responses gzip-compressed.
        to_request: Optional mapping from cache key to the HTTP request, for APIs
            whose query syntax is not plain parameters.
    """

    def __init__(
        self,
        *,
        http: PoliteHttpClient,
        store: RawStore,
        recorder: RunRecorder,
        clock: Clock,
        provider: Provider,
        licence_note: str,
        is_fresh: IsFresh,
        refresh: bool = False,
        accept_status: frozenset[int] = frozenset(),
        validate: Validate | None = None,
        validation_attempts: int = 3,
        compress: bool = False,
        to_request: ToRequest | None = None,
    ) -> None:
        """Create the fetcher."""
        self._http = http
        self._store = store
        self._recorder = recorder
        self._clock = clock
        self._provider = provider
        self._licence_note = licence_note
        self._is_fresh = is_fresh
        self._accept_status = accept_status
        self._validate = validate
        self._validation_attempts = max(1, validation_attempts)
        self._compress = compress
        self._to_request = to_request
        self.refresh = refresh

    def __call__(self, path: str, params: dict[str, str]) -> RawResponse:
        """Return the response for ``path`` and ``params``."""
        if not self.refresh:
            cached = None
            try:
                cached = self._store.latest(self._provider, path, params)
            except RawStoreIntegrityError as exc:
                self._recorder.record_issues(
                    [
                        QualityIssue(
                            entity_type="raw_artifact",
                            entity_key={"endpoint": path, "params": params},
                            rule="cache_integrity",
                            severity=Severity.WARNING,
                            detail=f"{exc}; re-fetching",
                        )
                    ]
                )
            if cached is not None and self._is_fresh(path, params, cached.fetched_at):
                response = RawResponse(
                    url=path,
                    status=cached.http_status or 200,
                    content=cached.content,
                    fetched_at=cached.fetched_at,
                    params=params,
                )
                problem = self._problem(path, params, response)
                if problem is None:
                    self._recorder.stats["cache_hits"] += 1
                    return response
                self._report(
                    path, params, "cache_invalid", f"cached response {problem}; re-fetching"
                )
        return self._fetch(path, params)

    def _problem(self, path: str, params: dict[str, str], response: RawResponse) -> str | None:
        if self._validate is None:
            return None
        try:
            self._validate(path, params, response)
        except ValueError as exc:
            return f"failed validation: {exc}"
        return None

    def _report(self, path: str, params: dict[str, str], rule: str, detail: str) -> None:
        self._recorder.record_issues(
            [
                QualityIssue(
                    entity_type="raw_artifact",
                    entity_key={"endpoint": path, "params": params},
                    rule=rule,
                    severity=Severity.WARNING,
                    detail=detail,
                )
            ]
        )

    def _fetch(self, path: str, params: dict[str, str]) -> RawResponse:
        problem = None
        request_path, request_params = (
            self._to_request(path, params) if self._to_request else (path, params)
        )
        for attempt in range(1, self._validation_attempts + 1):
            response = self._http.get(
                request_path, request_params, accept_status=self._accept_status
            )
            self._recorder.stats["http_requests"] += 1
            problem = self._problem(path, params, response)
            if problem is None:
                self._store.save(
                    run_id=self._recorder.run_id,
                    provider=self._provider,
                    endpoint=path,
                    params=params,
                    content=response.content,
                    fetched_at=response.fetched_at,
                    http_status=response.status,
                    licence_note=self._licence_note,
                    compress=self._compress,
                )
                return response
            self._recorder.stats["invalid_responses"] += 1
            logger.warning("%s %s: response %s (attempt %d)", path, params, problem, attempt)
            if attempt < self._validation_attempts:
                self._http.pause(self._http.retry_policy.backoff(attempt))
        raise ResponseValidationError(
            f"{path} {params}: {self._validation_attempts} responses {problem}; not cached"
        )


def model_row(model: BaseModel, *, exclude: Iterable[str] = ()) -> dict[str, Any]:
    """Model fields as a DB row, enums as their values."""
    data = model.model_dump(exclude=set(exclude))
    return {k: v.value if isinstance(v, Enum) else v for k, v in data.items()}


def _plain(value: Any) -> Any:
    """``value`` in a form JSON can hold (times as ISO text)."""
    return value.isoformat() if isinstance(value, datetime) else value


def invalid_record_issue(
    entity_type: str,
    record: dict[str, Any],
    exc: ValueError,
    key_fields: Iterable[str],
) -> QualityIssue:
    """An error-level issue for a record that failed validation and was not stored."""
    snippet = json.dumps(record, default=str)[:500]
    if isinstance(exc, ValidationError):
        errors = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
    else:
        errors = str(exc)
    return QualityIssue(
        entity_type=entity_type,
        entity_key={k: _plain(record.get(k)) for k in key_fields},
        rule="invalid_record",
        severity=Severity.ERROR,
        detail=f"record not stored ({errors}); source: {snippet}",
    )


def validate_records[M: BaseModel](
    model: type[M],
    records: Iterable[dict[str, Any]],
    entity_type: str,
    key_fields: Iterable[str],
) -> tuple[list[M], list[QualityIssue]]:
    """Validate records, turning each failure into an issue."""
    keys = tuple(key_fields)
    valid: list[M] = []
    issues: list[QualityIssue] = []
    for record in records:
        try:
            valid.append(model.model_validate(record))
        except ValidationError as exc:
            issues.append(invalid_record_issue(entity_type, record, exc, keys))
    return valid, issues


def change_issues(result: UpsertResult) -> list[QualityIssue]:
    """One info-level issue per changed column."""
    return [
        QualityIssue(
            entity_type=change.table,
            entity_key={k: str(v) for k, v in change.key.items()},
            rule="value_changed",
            severity=Severity.INFO,
            detail=f"{change.column}: {change.old!r} -> {change.new!r} (raw files keep both)",
        )
        for change in result.changes
    ]


@dataclass
class KeyedRows:
    """Rows for one table, deduplicated by primary key.

    Attributes:
        duplicates: Rows identical to one already added (dropped).
        conflicts: Rows sharing a key with different values (the first is kept).
    """

    table: Table
    rows: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)
    duplicates: int = 0
    conflicts: int = 0

    def add(self, row: dict[str, Any]) -> None:
        """Add a row unless its key is already present."""
        key = tuple(row[c.name] for c in self.table.primary_key.columns)
        if key not in self.rows:
            self.rows[key] = row
        elif self.rows[key] == row:
            self.duplicates += 1
        else:
            self.conflicts += 1


def count_stale_rows(connection: Connection, table: Table, session_id: str, keys: set[Any]) -> int:
    """Count rows stored for a session whose keys are not in ``keys`` (kept, reported)."""
    pk = list(table.primary_key.columns)
    stored = connection.execute(select(*pk).where(table.c.session_id == session_id)).all()
    return sum(1 for row in stored if tuple(row) not in keys)
