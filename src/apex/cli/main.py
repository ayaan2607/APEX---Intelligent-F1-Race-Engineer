"""The ``apex`` command line.

Usage::

    apex ingest jolpica --seasons 2018-2026 [--refresh]
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

from apex import __version__
from apex.core.clock import SystemClock
from apex.core.rate_limit import RateLimit, RateLimiter, system_sleep
from apex.core.settings import ConfigurationError, Settings
from apex.domain.lineage import parse_lineage
from apex.domain.rules import load_season_rules
from apex.ingestion.jolpica_reference import JolpicaIngestConfig, ingest_jolpica_reference
from apex.sources.http import PoliteHttpClient
from apex.storage.db import assert_schema_current, create_engine_from_settings

CONFIG_DIR = Path("config")
USER_AGENT = f"APEX-F1-Research/{__version__}"
"""Identifies the client as Jolpica requires; deliberately contains no personal data."""


def parse_seasons(text: str) -> tuple[int, ...]:
    """Parse ``2024``, ``2018-2026`` or ``2019,2021-2022`` into sorted unique years.

    Raises:
        argparse.ArgumentTypeError: If the text is not a valid season list.
    """
    years: set[int] = set()
    try:
        for part in text.split(","):
            if "-" in part:
                first, last = (int(p) for p in part.split("-", 1))
                if last < first:
                    raise ValueError
                years.update(range(first, last + 1))
            else:
                years.add(int(part))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid season list {text!r}") from exc
    if not years or min(years) < 1950 or max(years) > 2100:
        raise argparse.ArgumentTypeError("seasons must be between 1950 and 2100")
    return tuple(sorted(years))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="apex", description="APEX command line")
    parser.add_argument("--version", action="version", version=f"apex {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="load data from a provider")
    providers = ingest.add_subparsers(dest="provider", required=True)
    jolpica = providers.add_parser("jolpica", help="reference data from the Jolpica F1 API")
    jolpica.add_argument("--seasons", type=parse_seasons, required=True)
    jolpica.add_argument("--refresh", action="store_true", help="ignore cached responses")
    jolpica.add_argument(
        "--max-age-hours",
        type=float,
        default=24.0,
        help="cache lifetime for the current season (default 24)",
    )
    return parser


def _ingest_jolpica(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        clock = SystemClock()
        limiter = RateLimiter(
            [
                RateLimit(settings.jolpica_requests_per_second, timedelta(seconds=1)),
                RateLimit(settings.jolpica_requests_per_hour, timedelta(hours=1)),
            ],
            clock,
            system_sleep,
        )
        http = PoliteHttpClient(
            base_url=settings.jolpica_base_url,
            user_agent=USER_AGENT,
            limiter=limiter,
            clock=clock,
        )
        try:
            summary = ingest_jolpica_reference(
                engine=engine,
                http=http,
                raw_root=settings.data_dir / "raw",
                config=JolpicaIngestConfig(
                    seasons=args.seasons,
                    refresh=args.refresh,
                    current_season_max_age=timedelta(hours=args.max_age_hours),
                ),
                clock=clock,
                lineage=parse_lineage(
                    (CONFIG_DIR / "reference" / "team_lineage.toml").read_text(encoding="utf-8")
                ),
                rules=load_season_rules(CONFIG_DIR / "regulations"),
            )
        finally:
            http.close()
    finally:
        engine.dispose()
    print(f"run {summary.run_id}: {summary.status}")
    for key in sorted(summary.stats):
        print(f"  {key}: {summary.stats[key]}")
    for severity in sorted(summary.issues):
        print(f"  quality issues ({severity}): {summary.issues[severity]}")
    return 0 if summary.status == "succeeded" else 1


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line.

    Returns:
        Process exit code: 0 on success, 1 on a partial or failed run, 2 on bad
        configuration.
    """
    args = _build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings()
    try:
        if args.command == "ingest" and args.provider == "jolpica":
            return _ingest_jolpica(args, settings)
    except ConfigurationError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    raise AssertionError("unreachable")  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
