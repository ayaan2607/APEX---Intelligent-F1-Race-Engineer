"""Deterministic identifiers and slugs.

``deterministic_uuid`` gives the same UUID for the same logical key every time it is
computed, on any machine. That makes ingestion and replay idempotent: re-processing
a source record yields the same ID, so duplicates are detectable.

Keys are encoded as a JSON array of normalised parts, so different part lists can
never encode to the same string (``("a|b", "c")`` differs from ``("a", "b|c")``).
"""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from datetime import datetime
from enum import Enum
from typing import Annotated

from pydantic import StringConstraints

from apex.core.time import format_utc

APEX_NAMESPACE = uuid.UUID("412167e2-5ff3-4dc8-980b-a22630a7f7b1")
"""UUIDv5 namespace for all APEX deterministic IDs. Never change it: every stored ID
derived from it would change."""

SLUG_PATTERN = r"^[a-z0-9]+(?:_[a-z0-9]+)*$"
"""Lower-case ASCII words separated by single underscores, e.g. ``max_verstappen``."""

Slug = Annotated[str, StringConstraints(pattern=SLUG_PATTERN)]

KeyPart = str | int | bool | datetime | Enum | uuid.UUID | None


def _normalise_part(part: KeyPart) -> str | int | bool | None:
    # Enum first: StrEnum/IntEnum members are also str/int instances.
    if isinstance(part, Enum):
        return _normalise_part(part.value)
    if part is None or isinstance(part, bool | str | int):
        return part
    if isinstance(part, datetime):
        return format_utc(part)
    if isinstance(part, uuid.UUID):
        return str(part)
    raise TypeError(
        f"unsupported key part type {type(part).__name__}; floats are not allowed in keys"
    )


def canonical_key(*parts: KeyPart) -> str:
    """Encode key parts as a canonical, unambiguous string.

    Datetimes are converted to UTC first, so the same instant expressed in different
    offsets yields the same key. Floats are rejected because their text form is not
    a stable identity.

    Args:
        *parts: Key components.

    Returns:
        A compact JSON array string.

    Raises:
        TypeError: If a part has an unsupported type.
        ValueError: If no parts are given or a datetime is naive.
    """
    if not parts:
        raise ValueError("a key needs at least one part")
    normalised = [_normalise_part(p) for p in parts]
    return json.dumps(normalised, ensure_ascii=False, separators=(",", ":"))


def deterministic_uuid(*parts: KeyPart) -> uuid.UUID:
    """Return the UUIDv5 of ``canonical_key(*parts)`` in the APEX namespace.

    Args:
        *parts: Key components (see :func:`canonical_key`).

    Returns:
        A deterministic UUID.
    """
    return uuid.uuid5(APEX_NAMESPACE, canonical_key(*parts))


def slugify(text: str) -> str:
    """Convert free text to an APEX slug.

    Accents are folded to ASCII and runs of other characters become one underscore,
    e.g. ``"Sergio Pérez"`` → ``"sergio_perez"``.

    Args:
        text: Input text.

    Returns:
        A string matching :data:`SLUG_PATTERN`.

    Raises:
        ValueError: If nothing alphanumeric remains.
    """
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "_", folded.lower()).strip("_")
    if not slug:
        raise ValueError(f"cannot build a slug from {text!r}")
    return slug
