"""Observed, derived and unknown values.

Race-state fields are never bare values. Each one says whether it was **observed**
from a source, **derived** by an APEX rule, or is **unknown** with a reason.
Predictions are not values of this kind: they live in model outputs.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from apex.core.time import UtcDatetime
from apex.domain.base import DomainModel
from apex.domain.enums import Provider, UnknownReason


class Observed[T](DomainModel):
    """A value reported by a source.

    Attributes:
        value: The observed value.
        source: Provider that reported it.
        as_of_utc: When the value became known.
    """

    kind: Literal["observed"] = "observed"
    value: T
    source: Provider
    as_of_utc: UtcDatetime


class Derived[T](DomainModel):
    """A value computed by a named, versioned APEX rule from other values.

    Attributes:
        value: The derived value.
        rule: Name of the derivation rule.
        rule_version: Version of the rule (bumped when its logic changes).
        as_of_utc: Latest ``as_of_utc`` among the inputs.
    """

    kind: Literal["derived"] = "derived"
    value: T
    rule: str = Field(min_length=1)
    rule_version: int = Field(ge=1)
    as_of_utc: UtcDatetime


class Unknown(DomainModel):
    """An explicitly unknown value.

    Attributes:
        reason: Why it is unknown.
        detail: Optional free-text detail.
    """

    kind: Literal["unknown"] = "unknown"
    reason: UnknownReason
    detail: str | None = None


type FieldValue[T] = Annotated[Observed[T] | Derived[T] | Unknown, Field(discriminator="kind")]
"""A race-state field: observed, derived, or unknown with a reason."""
