"""Orchestration: incremental extract -> transform -> load for every configured city."""
from __future__ import annotations

import datetime as dt
import logging
import time
from dataclasses import dataclass

from .config import Settings
from .extract import OpenMeteoClient, save_raw
from .load import Loader
from .transform import clean, to_dataframe

log = logging.getLogger(__name__)


@dataclass
class CityResult:
    city: str
    start: dt.date | None = None
    end: dt.date | None = None
    fetched: int = 0
    loaded: int = 0
    rejected: int = 0
    status: str = "skipped"         # success | skipped | failed
    message: str = ""
    seconds: float = 0.0


def plan_window(
    watermark: dt.date | None,
    default_start: dt.date,
    end: dt.date,
    full_refresh: bool = False,
    start_override: dt.date | None = None,
) -> tuple[dt.date, dt.date] | None:
    """Decide which dates to request. Returns None when the city is already up to date."""
    if start_override:
        start = start_override
    elif watermark and not full_refresh:
        start = watermark + dt.timedelta(days=1)
    else:
        start = default_start
    return (start, end) if start <= end else None


def run(
    settings: Settings,
    loader: Loader,
    client: OpenMeteoClient,
    *,
    full_refresh: bool = False,
    start_override: dt.date | None = None,
    today: dt.date | None = None,
) -> list[CityResult]:
    today = today or dt.date.today()
    end = today - dt.timedelta(days=settings.lag_days)
    loader.ensure_schema()
    results: list[CityResult] = []

    for city in settings.cities:
        res = CityResult(city=city.name)
        t0 = time.perf_counter()
        try:
            window = plan_window(loader.get_watermark(city.name), settings.default_start_date,
                                 end, full_refresh, start_override)
            if window is None:
                res.message = "already up to date"
                log.info("%-10s up to date", city.name)
                continue

            res.start, res.end = window
            log.info("%-10s extracting %s -> %s", city.name, res.start, res.end)
            payload = client.fetch_daily(city, res.start, res.end)
            save_raw(payload, settings.raw_dir, city, res.start, res.end)

            raw_df = to_dataframe(payload, city)
            good, bad = clean(raw_df)
            res.fetched, res.rejected = len(raw_df), len(bad)
            for _, row in bad.iterrows():
                log.warning("%-10s rejected %s: %s", city.name, row["weather_date"], row["reject_reason"])

            res.loaded = loader.upsert(good)
            if not good.empty:
                loader.set_watermark(city.name, max(good["weather_date"]))
            res.status = "success"
            log.info("%-10s fetched=%d loaded=%d rejected=%d", city.name, res.fetched, res.loaded, res.rejected)
        except Exception as exc:  # one failing city must not stop the others
            res.status, res.message = "failed", f"{type(exc).__name__}: {exc}"
            log.error("%-10s FAILED: %s", city.name, res.message)
        finally:
            res.seconds = round(time.perf_counter() - t0, 2)
            results.append(res)
            try:
                loader.log_run(res)
            except Exception as exc:
                log.error("could not write run log for %s: %s", city.name, exc)

    return results
