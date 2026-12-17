"""Ingestion run tracking.

A :class:`RunRecorder` writes the ``meta.ingestion_run`` row when a run starts and
finalises it on exit: ``failed`` on an exception, ``partial`` when any error-level
quality issue was recorded, otherwise ``succeeded``. Run and issue rows are written
in their own transactions so they survive a failure of the data transaction.
"""

from __future__ import annotations

import logging
import os
import subprocess
import uuid
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from sqlalchemy import Engine, insert, update

from apex import __version__
from apex.core.clock import Clock
from apex.domain.quality import QualityIssue, Severity
from apex.storage.schema import RunStatus, data_quality_issue, ingestion_run

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]


def code_version() -> str:
    """Return the git commit of the running code (``-dirty`` if modified).

    Inside an image it is the commit the image was built from (``APEX_CODE_VERSION``). Falls
    back to the package version when neither is available.
    """
    if built_from := os.environ.get("APEX_CODE_VERSION"):
        return built_from
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return f"apex-{__version__}"
    return f"{commit}-dirty" if dirty else commit


class RunRecorder:
    """Context manager recording one ingestion run.

    Args:
        engine: Database engine.
        pipeline: Pipeline name.
        params: Run parameters (no secrets).
        clock: Clock for timestamps.
    """

    def __init__(
        self, engine: Engine, pipeline: str, params: dict[str, Any], clock: Clock
    ) -> None:
        """Prepare a run; nothing is written until the context is entered."""
        self.run_id = uuid.uuid4()
        self.stats: Counter[str] = Counter()
        self.issue_counts: Counter[str] = Counter()
        self.status: RunStatus | None = None
        self._engine = engine
        self._pipeline = pipeline
        self._params = params
        self._clock = clock

    def __enter__(self) -> Self:
        """Insert the ``running`` run row."""
        with self._engine.begin() as connection:
            connection.execute(
                insert(ingestion_run).values(
                    run_id=self.run_id,
                    pipeline=self._pipeline,
                    code_version=code_version(),
                    params=self._params,
                    started_at=self._clock.now(),
                    status=RunStatus.RUNNING.value,
                )
            )
        return self

    def record_issues(self, issues: Iterable[QualityIssue]) -> None:
        """Persist quality issues for this run."""
        issues_list = list(issues)
        rows = [
            {
                "issue_id": uuid.uuid4(),
                "run_id": self.run_id,
                "entity_type": issue.entity_type,
                "entity_key": issue.entity_key,
                "rule": issue.rule,
                "severity": issue.severity.value,
                "detail": issue.detail,
                "detected_at": self._clock.now(),
            }
            for issue in issues_list
        ]
        if not rows:
            return
        with self._engine.begin() as connection:
            connection.execute(insert(data_quality_issue), rows)
        for issue in issues_list:
            self.issue_counts[issue.severity.value] += 1

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Finalise the run row; exceptions propagate."""
        if exc is not None:
            self.status = RunStatus.FAILED
        elif self.issue_counts[Severity.ERROR.value]:
            self.status = RunStatus.PARTIAL
        else:
            self.status = RunStatus.SUCCEEDED
        stats = {**self.stats, **{f"issues_{k}": v for k, v in self.issue_counts.items()}}
        with self._engine.begin() as connection:
            connection.execute(
                update(ingestion_run)
                .where(ingestion_run.c.run_id == self.run_id)
                .values(
                    finished_at=self._clock.now(),
                    status=self.status.value,
                    error=f"{type(exc).__name__}: {exc}" if exc is not None else None,
                    stats=stats,
                )
            )
        logger.info("run %s finished: %s %s", self.run_id, self.status.value, stats)
