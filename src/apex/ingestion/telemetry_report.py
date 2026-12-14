"""Per-session telemetry manifest report (``apex report telemetry``)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, select

from apex.storage import schema


@dataclass(frozen=True)
class ManifestLine:
    """One session and stream as recorded in the manifest."""

    session_id: str
    kind: str
    status: str
    windows_planned: int
    windows_cached: int
    windows_failed: int
    rows: int | None
    drivers: int | None
    drivers_expected: int | None
    size_bytes: int | None
    attempts: int
    findings: str


def _findings(validation: dict[str, Any], last_error: str | None) -> str:
    if last_error:
        return last_error[:80]
    parts = []
    if validation.get("drivers_missing"):
        parts.append(f"missing {','.join(validation['drivers_missing'])}")
    if validation.get("unmapped_car_numbers"):
        parts.append(f"unmapped cars {validation['unmapped_car_numbers']}")
    if validation.get("conflicting_samples_dropped"):
        parts.append(f"{validation['conflicting_samples_dropped']} conflicts")
    if validation.get("out_of_range"):
        parts.append(f"out of range {validation['out_of_range']}")
    laps = validation.get("laps")
    if laps:
        parts.append(f"laps {laps['aggregated']}/{laps['laps']}")
    return "; ".join(parts) or "ok"


def manifest_lines(engine: Engine, season: int) -> list[ManifestLine]:
    """Manifest entries of a season, ordered by session and stream."""
    t, s, e = schema.telemetry_manifest, schema.session, schema.event
    query = (
        select(t)
        .join(s, s.c.session_id == t.c.session_id)
        .join(e, e.c.event_id == s.c.event_id)
        .where(e.c.year == season)
        .order_by(s.c.start_utc, t.c.session_id, t.c.kind)
    )
    with engine.connect() as connection:
        rows = connection.execute(query).mappings().all()
    return [
        ManifestLine(
            session_id=row["session_id"],
            kind=row["kind"],
            status=row["status"],
            windows_planned=row["windows_planned"],
            windows_cached=row["windows_cached"],
            windows_failed=row["windows_failed"],
            rows=row["row_count"],
            drivers=row["driver_count"],
            drivers_expected=row["drivers_expected"],
            size_bytes=row["parquet_size_bytes"],
            attempts=row["attempts"],
            findings=_findings(row["validation"] or {}, row["last_error"]),
        )
        for row in rows
    ]


def format_manifest(season: int, lines: list[ManifestLine]) -> str:
    """Plain-text table of a season's manifest."""
    header = (
        f"{'session':<13} {'kind':<9} {'status':<9} {'windows':>9} {'failed':>6} "
        f"{'rows':>9} {'drivers':>7} {'MB':>6} {'tries':>5}  findings"
    )
    out = [f"Telemetry manifest {season}", header, "-" * len(header)]
    for line in lines:
        drivers = f"{line.drivers}/{line.drivers_expected}" if line.drivers is not None else "-"
        size = f"{line.size_bytes / 1e6:.1f}" if line.size_bytes is not None else "-"
        out.append(
            f"{line.session_id:<13} {line.kind:<9} {line.status:<9} "
            f"{line.windows_cached:>4}/{line.windows_planned:<4} {line.windows_failed:>6} "
            f"{line.rows if line.rows is not None else '-':>9} {drivers:>7} {size:>6} "
            f"{line.attempts:>5}  {line.findings}"
        )
    complete = sum(line.status == "complete" for line in lines)
    out.append(f"{len(lines)} streams, {complete} complete")
    return "\n".join(out)


__all__ = ["ManifestLine", "format_manifest", "manifest_lines"]
