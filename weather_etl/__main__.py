"""
Command-line entry point.

    python -m weather_etl                       # incremental load into the configured target
    python -m weather_etl --target sqlite       # no SQL Server needed
    python -m weather_etl --full-refresh        # reload everything from default_start_date
    python -m weather_etl --start 2025-06-01    # reload from a given date
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import logging
import sys

from .config import load_settings
from .extract import OpenMeteoClient
from .load import SQLiteLoader, SqlServerLoader
from .pipeline import run


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="weather_etl", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default="config.toml", help="path to config.toml")
    p.add_argument("--target", choices=["sqlserver", "sqlite"], help="override the database target")
    p.add_argument("--full-refresh", action="store_true", help="ignore watermarks and reload all dates")
    p.add_argument("--start", type=dt.date.fromisoformat, help="reload from this date (YYYY-MM-DD)")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )

    settings = load_settings(args.config)
    if args.target:
        settings = dataclasses.replace(settings, target=args.target)

    loader = (SqlServerLoader(settings.sqlserver_connection) if settings.target == "sqlserver"
              else SQLiteLoader(settings.sqlite_path))
    try:
        results = run(settings, loader, OpenMeteoClient(),
                      full_refresh=args.full_refresh, start_override=args.start)
    finally:
        loader.close()

    print(f"\n{'city':<11}{'window':<25}{'fetched':>8}{'loaded':>8}{'rejected':>9}  status")
    for r in results:
        window = f"{r.start} -> {r.end}" if r.start else "-"
        print(f"{r.city:<11}{window:<25}{r.fetched:>8}{r.loaded:>8}{r.rejected:>9}  {r.status} {r.message}")

    return 1 if any(r.status == "failed" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
