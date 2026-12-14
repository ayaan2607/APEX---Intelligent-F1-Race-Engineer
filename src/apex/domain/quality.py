"""Data-quality findings produced while translating or validating source data."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import Field

from apex.domain.base import DomainModel


class Severity(StrEnum):
    """How serious a finding is. ``ERROR`` means a record could not be stored."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class QualityIssue(DomainModel):
    """One finding about source data.

    Attributes:
        entity_type: Kind of record (e.g. ``driver``, ``event``).
        entity_key: Identifying fields of the record, as reported by the source.
        rule: Short machine-readable rule name.
        severity: Seriousness.
        detail: Human-readable explanation, including original source values.
    """

    entity_type: str = Field(min_length=1)
    entity_key: dict[str, Any]
    rule: str = Field(min_length=1)
    severity: Severity
    detail: str = Field(min_length=1)
