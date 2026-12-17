"""Transform: flatten the API response, validate it and derive analytics columns."""
from __future__ import annotations

import pandas as pd

from .config import City

COLUMN_MAP = {
    "time": "weather_date",
    "temperature_2m_max": "temp_max_c",
    "temperature_2m_min": "temp_min_c",
    "temperature_2m_mean": "temp_mean_c",
    "precipitation_sum": "precipitation_mm",
    "wind_speed_10m_max": "wind_max_kmh",
}
MEASURES = ["temp_max_c", "temp_min_c", "temp_mean_c", "precipitation_mm", "wind_max_kmh"]

OUTPUT_COLUMNS = [
    "city", "country", "weather_date", *MEASURES,
    "temp_range_c", "is_rainy_day", "is_frost_day", "is_hot_day",
]

RAINY_DAY_MM = 1.0      # WMO convention for a "rain day"
HOT_DAY_C = 35.0


def to_dataframe(payload: dict, city: City) -> pd.DataFrame:
    """Turn the column-oriented 'daily' block into one row per day."""
    daily = payload["daily"]
    df = pd.DataFrame({src: daily.get(src) for src in COLUMN_MAP}).rename(columns=COLUMN_MAP)
    df.insert(0, "city", city.name)
    df.insert(1, "country", city.country)
    return df


def clean(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Validate and enrich daily weather rows.

    Returns (clean_rows, rejected_rows). Rejected rows carry a `reject_reason`.
    Days where every measure is still NULL (not yet published) are dropped
    silently, because they will be picked up by a later incremental run.
    """
    df = df.copy()
    df["weather_date"] = pd.to_datetime(df["weather_date"], errors="coerce").dt.date
    for col in MEASURES:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df[df[MEASURES].notna().any(axis=1)]

    reasons = pd.Series("", index=df.index, dtype="object")
    reasons[df["weather_date"].isna()] = "invalid date"
    reasons[(reasons == "") & (df["temp_min_c"] > df["temp_max_c"])] = "temp_min greater than temp_max"
    out_of_range = df["temp_max_c"].notna() & ~df["temp_max_c"].between(-60, 60)
    reasons[(reasons == "") & out_of_range] = "temperature out of range"
    reasons[(reasons == "") & (df["precipitation_mm"] < 0)] = "negative precipitation"

    rejected = df[reasons != ""].assign(reject_reason=reasons[reasons != ""])
    good = df[reasons == ""]

    good = good.drop_duplicates(subset=["city", "weather_date"], keep="last")
    good = good.assign(
        temp_range_c=(good["temp_max_c"] - good["temp_min_c"]).round(1),
        is_rainy_day=good["precipitation_mm"].fillna(0) >= RAINY_DAY_MM,
        is_frost_day=good["temp_min_c"] < 0,
        is_hot_day=good["temp_max_c"] >= HOT_DAY_C,
    )
    return good[OUTPUT_COLUMNS].reset_index(drop=True), rejected.reset_index(drop=True)
