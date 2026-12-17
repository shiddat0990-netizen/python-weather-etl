"""
Load: idempotent upserts into SQL Server (production) or SQLite (local / tests).

Both loaders expose the same small interface, so the pipeline does not care
which database it writes to:

    ensure_schema()                -> create tables if missing
    get_watermark(city)            -> last loaded date or None
    upsert(df)                     -> rows inserted or updated
    set_watermark(city, date)
    log_run(result)
"""
from __future__ import annotations

import datetime as dt
import math
import sqlite3
from pathlib import Path
from typing import Protocol

import pandas as pd

from .transform import OUTPUT_COLUMNS


class Loader(Protocol):
    def ensure_schema(self) -> None: ...
    def get_watermark(self, city: str) -> dt.date | None: ...
    def upsert(self, df: pd.DataFrame) -> int: ...
    def set_watermark(self, city: str, last_date: dt.date) -> None: ...
    def log_run(self, result) -> None: ...
    def close(self) -> None: ...


def _py(value):
    """Convert numpy / pandas scalars and NaN into plain Python values for DB drivers."""
    if value is None:
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def to_records(df: pd.DataFrame) -> list[tuple]:
    return [tuple(_py(v) for v in row) for row in df[OUTPUT_COLUMNS].itertuples(index=False, name=None)]


# --------------------------------------------------------------------------- #
# SQL Server
# --------------------------------------------------------------------------- #
SQLSERVER_DDL = """
IF OBJECT_ID(N'dbo.daily_weather') IS NULL
CREATE TABLE dbo.daily_weather
(
    city             NVARCHAR(50)  NOT NULL,
    country          NVARCHAR(50)  NOT NULL,
    weather_date     DATE          NOT NULL,
    temp_max_c       DECIMAL(4, 1) NULL,
    temp_min_c       DECIMAL(4, 1) NULL,
    temp_mean_c      DECIMAL(4, 1) NULL,
    precipitation_mm DECIMAL(6, 1) NULL,
    wind_max_kmh     DECIMAL(5, 1) NULL,
    temp_range_c     DECIMAL(4, 1) NULL,
    is_rainy_day     BIT           NOT NULL,
    is_frost_day     BIT           NOT NULL,
    is_hot_day       BIT           NOT NULL,
    loaded_at        DATETIME2(0)  NOT NULL DEFAULT SYSDATETIME(),
    updated_at       DATETIME2(0)  NULL,
    CONSTRAINT pk_daily_weather PRIMARY KEY (city, weather_date)
);

IF OBJECT_ID(N'dbo.etl_watermark') IS NULL
CREATE TABLE dbo.etl_watermark
(
    city             NVARCHAR(50) NOT NULL PRIMARY KEY,
    last_loaded_date DATE         NOT NULL,
    updated_at       DATETIME2(0) NOT NULL DEFAULT SYSDATETIME()
);

IF OBJECT_ID(N'dbo.etl_run_log') IS NULL
CREATE TABLE dbo.etl_run_log
(
    run_id        INT IDENTITY(1,1) PRIMARY KEY,
    logged_at     DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME(),
    city          NVARCHAR(50)   NOT NULL,
    start_date    DATE           NULL,
    end_date      DATE           NULL,
    rows_fetched  INT            NOT NULL,
    rows_loaded   INT            NOT NULL,
    rows_rejected INT            NOT NULL,
    status        VARCHAR(10)    NOT NULL,
    message       NVARCHAR(1000) NULL
);
"""

SQLSERVER_MERGE = """
MERGE dbo.daily_weather WITH (HOLDLOCK) AS tgt
USING #stage AS src
    ON tgt.city = src.city AND tgt.weather_date = src.weather_date
WHEN MATCHED AND EXISTS (
        SELECT src.temp_max_c, src.temp_min_c, src.temp_mean_c, src.precipitation_mm, src.wind_max_kmh
        EXCEPT
        SELECT tgt.temp_max_c, tgt.temp_min_c, tgt.temp_mean_c, tgt.precipitation_mm, tgt.wind_max_kmh)
    THEN UPDATE SET temp_max_c = src.temp_max_c, temp_min_c = src.temp_min_c,
                    temp_mean_c = src.temp_mean_c, precipitation_mm = src.precipitation_mm,
                    wind_max_kmh = src.wind_max_kmh, temp_range_c = src.temp_range_c,
                    is_rainy_day = src.is_rainy_day, is_frost_day = src.is_frost_day,
                    is_hot_day = src.is_hot_day, updated_at = SYSDATETIME()
WHEN NOT MATCHED BY TARGET
    THEN INSERT (city, country, weather_date, temp_max_c, temp_min_c, temp_mean_c, precipitation_mm,
                 wind_max_kmh, temp_range_c, is_rainy_day, is_frost_day, is_hot_day)
         VALUES (src.city, src.country, src.weather_date, src.temp_max_c, src.temp_min_c, src.temp_mean_c,
                 src.precipitation_mm, src.wind_max_kmh, src.temp_range_c, src.is_rainy_day,
                 src.is_frost_day, src.is_hot_day);
"""


class SqlServerLoader:
    def __init__(self, connection_string: str) -> None:
        import pyodbc  # imported lazily so SQLite users do not need the driver

        self._pyodbc = pyodbc
        self.connection_string = connection_string
        self._create_database_if_missing()
        self.conn = pyodbc.connect(connection_string, autocommit=False)

    def _create_database_if_missing(self) -> None:
        parts = dict(p.split("=", 1) for p in self.connection_string.split(";") if "=" in p)
        db_key = next((k for k in parts if k.upper() == "DATABASE"), None)
        if not db_key:
            return
        master = self.connection_string.replace(f"{db_key}={parts[db_key]}", f"{db_key}=master")
        with self._pyodbc.connect(master, autocommit=True) as cn:
            cn.execute(
                "DECLARE @n SYSNAME = ?; IF DB_ID(@n) IS NULL "
                "BEGIN DECLARE @s NVARCHAR(400) = N'CREATE DATABASE ' + QUOTENAME(@n); EXEC (@s); END",
                parts[db_key],
            )

    def ensure_schema(self) -> None:
        self.conn.execute(SQLSERVER_DDL)
        self.conn.commit()

    def get_watermark(self, city: str) -> dt.date | None:
        row = self.conn.execute(
            "SELECT last_loaded_date FROM dbo.etl_watermark WHERE city = ?", city
        ).fetchone()
        return row[0] if row else None

    def upsert(self, df: pd.DataFrame) -> int:
        if df.empty:
            return 0
        cur = self.conn.cursor()
        try:
            cur.execute("""
                DROP TABLE IF EXISTS #stage;
                CREATE TABLE #stage (
                    city NVARCHAR(50), country NVARCHAR(50), weather_date DATE,
                    temp_max_c DECIMAL(4,1), temp_min_c DECIMAL(4,1), temp_mean_c DECIMAL(4,1),
                    precipitation_mm DECIMAL(6,1), wind_max_kmh DECIMAL(5,1), temp_range_c DECIMAL(4,1),
                    is_rainy_day BIT, is_frost_day BIT, is_hot_day BIT);
            """)
            cur.fast_executemany = True
            cur.executemany(
                f"INSERT INTO #stage ({', '.join(OUTPUT_COLUMNS)}) VALUES ({', '.join('?' * len(OUTPUT_COLUMNS))})",
                to_records(df),
            )
            cur.execute(SQLSERVER_MERGE)
            affected = cur.rowcount
            self.conn.commit()
            return affected
        except Exception:
            self.conn.rollback()
            raise
        finally:
            cur.close()

    def set_watermark(self, city: str, last_date: dt.date) -> None:
        self.conn.execute("""
            MERGE dbo.etl_watermark AS tgt
            USING (SELECT ? AS city, ? AS last_loaded_date) AS src ON tgt.city = src.city
            WHEN MATCHED AND src.last_loaded_date > tgt.last_loaded_date
                THEN UPDATE SET last_loaded_date = src.last_loaded_date, updated_at = SYSDATETIME()
            WHEN NOT MATCHED THEN INSERT (city, last_loaded_date) VALUES (src.city, src.last_loaded_date);
        """, city, last_date)
        self.conn.commit()

    def log_run(self, r) -> None:
        self.conn.execute(
            "INSERT dbo.etl_run_log (city, start_date, end_date, rows_fetched, rows_loaded, rows_rejected, status, message) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            r.city, r.start, r.end, r.fetched, r.loaded, r.rejected, r.status, (r.message or "")[:1000],
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


# --------------------------------------------------------------------------- #
# SQLite
# --------------------------------------------------------------------------- #
SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS daily_weather (
    city TEXT NOT NULL, country TEXT NOT NULL, weather_date TEXT NOT NULL,
    temp_max_c REAL, temp_min_c REAL, temp_mean_c REAL, precipitation_mm REAL, wind_max_kmh REAL,
    temp_range_c REAL, is_rainy_day INTEGER NOT NULL, is_frost_day INTEGER NOT NULL,
    is_hot_day INTEGER NOT NULL,
    loaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT,
    PRIMARY KEY (city, weather_date)
);
CREATE TABLE IF NOT EXISTS etl_watermark (
    city TEXT PRIMARY KEY, last_loaded_date TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS etl_run_log (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT, logged_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    city TEXT NOT NULL, start_date TEXT, end_date TEXT, rows_fetched INTEGER NOT NULL,
    rows_loaded INTEGER NOT NULL, rows_rejected INTEGER NOT NULL, status TEXT NOT NULL, message TEXT
);
"""


class SQLiteLoader:
    def __init__(self, path: str | Path) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))

    def ensure_schema(self) -> None:
        self.conn.executescript(SQLITE_DDL)

    def get_watermark(self, city: str) -> dt.date | None:
        row = self.conn.execute(
            "SELECT last_loaded_date FROM etl_watermark WHERE city = ?", (city,)
        ).fetchone()
        return dt.date.fromisoformat(row[0]) if row else None

    def upsert(self, df: pd.DataFrame) -> int:
        if df.empty:
            return 0
        records = [
            tuple(v.isoformat() if isinstance(v, dt.date) else (int(v) if isinstance(v, bool) else v) for v in rec)
            for rec in to_records(df)
        ]
        cols = ", ".join(OUTPUT_COLUMNS)
        updates = ", ".join(f"{c} = excluded.{c}" for c in OUTPUT_COLUMNS[3:])
        with self.conn:
            before = self.conn.total_changes
            self.conn.executemany(
                f"INSERT INTO daily_weather ({cols}) VALUES ({', '.join('?' * len(OUTPUT_COLUMNS))}) "
                f"ON CONFLICT (city, weather_date) DO UPDATE SET {updates}, updated_at = CURRENT_TIMESTAMP",
                records,
            )
            return self.conn.total_changes - before

    def set_watermark(self, city: str, last_date: dt.date) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO etl_watermark (city, last_loaded_date) VALUES (?, ?) "
                "ON CONFLICT (city) DO UPDATE SET last_loaded_date = MAX(last_loaded_date, excluded.last_loaded_date), "
                "updated_at = CURRENT_TIMESTAMP",
                (city, last_date.isoformat()),
            )

    def log_run(self, r) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO etl_run_log (city, start_date, end_date, rows_fetched, rows_loaded, rows_rejected, status, message) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (r.city, r.start and r.start.isoformat(), r.end and r.end.isoformat(),
                 r.fetched, r.loaded, r.rejected, r.status, r.message),
            )

    def close(self) -> None:
        self.conn.close()
