"""Quality report for stored session timing data.

The report checks what is stored, per session, without changing anything:

* coverage: rows per table (laps, results, stints, pit stops, weather, messages);
* laps per driver versus the classified number of laps (race and sprint); a final
  lap without a lap time is an unfinished lap (e.g. a retirement) and not counted;
* laps whose lap time differs from the sum of its sectors by more than 1 ms;
* stints that leave a gap or overlap with the previous stint;
* pit stops in a race with no pit-out lap on the following lap (where the source
  flags pit-out laps);
* error-level issues recorded for the session by the latest timing run.

Expected coverage depends on the source (decision F1): OpenF1 seasons (from 2023)
have laps, results, weather and race control for every session; Jolpica seasons
have race laps and race, sprint and qualifying results only.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import Engine, text

from apex.ingestion import jolpica_timing, openf1_timing

SECTOR_TOLERANCE_S = 0.001


@dataclass
class SessionQuality:
    """Findings for one session."""

    session_id: str
    lifecycle: str
    counts: dict[str, int] = field(default_factory=dict)
    lap_count_mismatches: int = 0
    sector_sum_mismatches: int = 0
    stint_discontinuities: int = 0
    pit_without_out_lap: int = 0
    run_errors: int = 0
    session_type: str = ""
    openf1_source: bool = True

    @property
    def problems(self) -> list[str]:
        """Human-readable list of findings (empty when clean)."""
        found = []
        if self.lifecycle == "unconfirmed" and self.expected_tables:
            found.append("not confirmed: no timing data")
        for table in self.expected_tables:
            if self.lifecycle == "completed" and self.counts.get(table, 0) == 0:
                found.append("no laps" if table == "lap" else f"no {table}")
        if self.lap_count_mismatches:
            found.append(f"{self.lap_count_mismatches} drivers: laps != classified laps")
        if self.sector_sum_mismatches:
            found.append(f"{self.sector_sum_mismatches} laps: sectors != lap time")
        if self.stint_discontinuities:
            found.append(f"{self.stint_discontinuities} stint gaps/overlaps")
        if self.pit_without_out_lap:
            found.append(f"{self.pit_without_out_lap} pit stops without pit-out lap")
        if self.run_errors:
            found.append(f"{self.run_errors} errors in latest run")
        return found

    @property
    def expected_tables(self) -> tuple[str, ...]:
        """Tables the session's source provides."""
        if self.openf1_source:
            return ("lap", "session_result", "weather_sample", "race_control_message")
        if self.session_type == "R":
            return ("lap", "session_result")
        if self.session_type in ("Q", "S"):
            return ("session_result",)
        return ()


_COUNTS = """
SELECT s.session_id, s.lifecycle, s.session_type,
  (SELECT count(*) FROM timing.lap x WHERE x.session_id = s.session_id) AS lap,
  (SELECT count(*) FROM timing.session_result x WHERE x.session_id = s.session_id)
    AS session_result,
  (SELECT count(*) FROM timing.stint x WHERE x.session_id = s.session_id) AS stint,
  (SELECT count(*) FROM timing.pit_stop x WHERE x.session_id = s.session_id) AS pit_stop,
  (SELECT count(*) FROM timing.weather_sample x WHERE x.session_id = s.session_id)
    AS weather_sample,
  (SELECT count(*) FROM timing.race_control_message x WHERE x.session_id = s.session_id)
    AS race_control_message
FROM ref.session s JOIN ref.event e ON e.event_id = s.event_id
WHERE e.year = :year
ORDER BY s.start_utc NULLS LAST, s.session_id
"""

_LAP_COUNTS = """
SELECT r.session_id, count(*) FROM timing.session_result r
JOIN ref.session s ON s.session_id = r.session_id
JOIN ref.event e ON e.event_id = s.event_id
WHERE e.year = :year AND s.session_type IN ('R', 'S') AND r.number_of_laps IS NOT NULL
  AND EXISTS (SELECT 1 FROM timing.lap x WHERE x.session_id = r.session_id)
  AND r.number_of_laps <> (
    SELECT count(*) FROM timing.lap l
    WHERE l.session_id = r.session_id AND l.driver_id = r.driver_id
      AND NOT (l.lap_time_s IS NULL AND l.lap_number = (
        SELECT max(m.lap_number) FROM timing.lap m
        WHERE m.session_id = r.session_id AND m.driver_id = r.driver_id)))
GROUP BY r.session_id
"""

_SECTORS = """
SELECT l.session_id, count(*) FROM timing.lap l
JOIN ref.session s ON s.session_id = l.session_id
JOIN ref.event e ON e.event_id = s.event_id
WHERE e.year = :year AND l.lap_time_s IS NOT NULL AND l.sector1_s IS NOT NULL
  AND l.sector2_s IS NOT NULL AND l.sector3_s IS NOT NULL
  AND abs(l.sector1_s + l.sector2_s + l.sector3_s - l.lap_time_s) > :tolerance
GROUP BY l.session_id
"""

_STINTS = """
SELECT session_id, count(*) FROM (
  SELECT t.session_id, t.lap_start,
    lag(t.lap_end) OVER (PARTITION BY t.session_id, t.driver_id ORDER BY t.stint_number)
      AS previous_end
  FROM timing.stint t
  JOIN ref.session s ON s.session_id = t.session_id
  JOIN ref.event e ON e.event_id = s.event_id
  WHERE e.year = :year
) x
WHERE previous_end IS NOT NULL AND lap_start IS NOT NULL AND lap_start <> previous_end + 1
GROUP BY session_id
"""

_PITS = """
SELECT p.session_id, count(*) FROM timing.pit_stop p
JOIN ref.session s ON s.session_id = p.session_id
JOIN ref.event e ON e.event_id = s.event_id
WHERE e.year = :year AND s.session_type IN ('R', 'S') AND p.lap_number IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM timing.lap l
    WHERE l.session_id = p.session_id AND l.driver_id = p.driver_id
      AND l.lap_number = p.lap_number + 1 AND l.is_pit_out_lap)
  AND EXISTS (
    SELECT 1 FROM timing.lap l
    WHERE l.session_id = p.session_id AND l.driver_id = p.driver_id
      AND l.lap_number = p.lap_number + 1 AND l.is_pit_out_lap IS NOT NULL)
GROUP BY p.session_id
"""

_RUN_ERRORS = """
SELECT i.entity_key ->> 'session_id', count(*) FROM meta.data_quality_issue i
WHERE i.severity = 'error' AND i.run_id = (
  SELECT run_id FROM meta.ingestion_run WHERE pipeline = :pipeline
  ORDER BY started_at DESC LIMIT 1)
  AND i.entity_key ? 'session_id'
GROUP BY 1
"""


def timing_quality(engine: Engine, year: int) -> list[SessionQuality]:
    """Compute the quality report for one season."""
    params = {"year": year}
    openf1_source = year >= jolpica_timing.OPENF1_FIRST_YEAR
    pipeline = openf1_timing.PIPELINE if openf1_source else jolpica_timing.PIPELINE
    with engine.connect() as connection:
        sessions = {
            row.session_id: SessionQuality(
                session_id=row.session_id,
                lifecycle=row.lifecycle,
                session_type=row.session_type,
                openf1_source=openf1_source,
                counts={
                    name: int(getattr(row, name))
                    for name in (
                        "lap",
                        "session_result",
                        "stint",
                        "pit_stop",
                        "weather_sample",
                        "race_control_message",
                    )
                },
            )
            for row in connection.execute(text(_COUNTS), params)
        }
        checks = (
            (_LAP_COUNTS, "lap_count_mismatches", params),
            (_SECTORS, "sector_sum_mismatches", {**params, "tolerance": SECTOR_TOLERANCE_S}),
            (_STINTS, "stint_discontinuities", params),
            (_PITS, "pit_without_out_lap", params),
            (_RUN_ERRORS, "run_errors", {"pipeline": pipeline}),
        )
        for query, attribute, query_params in checks:
            for session_id, count in connection.execute(text(query), query_params):
                if session_id in sessions:
                    setattr(sessions[session_id], attribute, int(str(count)))
    return list(sessions.values())


def format_report(year: int, rows: list[SessionQuality]) -> str:
    """Render the report as plain text."""
    header = (
        f"{'session':<14}{'lifecycle':<13}{'laps':>6}{'results':>8}{'stints':>7}"
        f"{'pits':>6}{'weather':>8}{'rc msgs':>8}  findings"
    )
    lines = [f"Timing data quality, season {year}", header, "-" * len(header)]
    for row in rows:
        c = row.counts
        problems = "; ".join(row.problems) or "ok"
        lines.append(
            f"{row.session_id:<14}{row.lifecycle:<13}{c['lap']:>6}{c['session_result']:>8}"
            f"{c['stint']:>7}{c['pit_stop']:>6}{c['weather_sample']:>8}"
            f"{c['race_control_message']:>8}  {problems}"
        )
    flagged = sum(1 for row in rows if row.problems)
    lines.append(f"{len(rows)} sessions, {flagged} with findings")
    return "\n".join(lines)
