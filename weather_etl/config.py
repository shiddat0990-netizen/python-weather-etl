"""Load and validate pipeline settings from config.toml."""
from __future__ import annotations

import datetime as dt
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class City:
    name: str
    country: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class Settings:
    cities: tuple[City, ...]
    default_start_date: dt.date
    lag_days: int
    raw_dir: Path
    target: str
    sqlserver_connection: str
    sqlite_path: Path


def load_settings(path: str | Path = "config.toml") -> Settings:
    path = Path(path)
    with path.open("rb") as f:
        cfg = tomllib.load(f)

    base = path.resolve().parent
    pipeline, database = cfg["pipeline"], cfg["database"]

    cities = tuple(City(**c) for c in cfg.get("cities", []))
    if not cities:
        raise ValueError("config: at least one [[cities]] entry is required")
    if len({c.name for c in cities}) != len(cities):
        raise ValueError("config: city names must be unique")

    target = database.get("target", "sqlite")
    if target not in ("sqlserver", "sqlite"):
        raise ValueError(f"config: unknown database target {target!r}")

    return Settings(
        cities=cities,
        default_start_date=dt.date.fromisoformat(pipeline["default_start_date"]),
        lag_days=int(pipeline.get("lag_days", 2)),
        raw_dir=base / pipeline.get("raw_dir", "data/raw"),
        target=target,
        sqlserver_connection=database.get("sqlserver_connection", ""),
        sqlite_path=base / database.get("sqlite_path", "data/weather.db"),
    )
