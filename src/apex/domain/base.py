"""Base class for immutable domain models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class DomainModel(BaseModel):
    """Immutable, strictly validated domain model.

    Unknown fields are rejected so typos and provider-specific fields cannot leak
    into the domain unnoticed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True)
