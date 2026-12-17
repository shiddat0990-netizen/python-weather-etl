"""Extract: download daily weather history from the Open-Meteo archive API."""
from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import City

log = logging.getLogger(__name__)

DAILY_VARIABLES = (
    "temperature_2m_max",
    "temperature_2m_min",
    "temperature_2m_mean",
    "precipitation_sum",
    "wind_speed_10m_max",
)


class OpenMeteoClient:
    """Small client for https://open-meteo.com (free, no API key)."""

    BASE_URL = "https://archive-api.open-meteo.com/v1/archive"

    def __init__(self, timeout: int = 30, max_retries: int = 4) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        retry = Retry(
            total=max_retries,
            backoff_factor=1.5,                     # 0s, 1.5s, 3s, 6s ...
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET",),
        )
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.headers["User-Agent"] = "weather-etl-portfolio/1.0"

    def fetch_daily(self, city: City, start: dt.date, end: dt.date) -> dict:
        params = {
            "latitude": city.latitude,
            "longitude": city.longitude,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "daily": ",".join(DAILY_VARIABLES),
            "timezone": "auto",
        }
        log.debug("GET %s %s", self.BASE_URL, params)
        resp = self.session.get(self.BASE_URL, params=params, timeout=self.timeout)
        resp.raise_for_status()
        payload = resp.json()
        if "daily" not in payload or "time" not in payload["daily"]:
            raise ValueError(f"Unexpected API response for {city.name}: {str(payload)[:200]}")
        return payload


def save_raw(payload: dict, raw_dir: Path, city: City, start: dt.date, end: dt.date) -> Path:
    """Keep the untouched API response, so any load can be replayed or audited."""
    folder = raw_dir / city.name.lower()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{start:%Y%m%d}_{end:%Y%m%d}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path
