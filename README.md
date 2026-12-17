# Weather ETL Pipeline (Python → SQL Server)

An **incremental, idempotent ETL pipeline** in Python. It pulls daily weather history for six Central Asian cities from the free [Open-Meteo](https://open-meteo.com) archive API, validates and enriches it with **pandas**, and upserts it into **SQL Server** (or SQLite for local runs), keeping a watermark so each run fetches only new days.

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![pandas](https://img.shields.io/badge/pandas-150458?logo=pandas&logoColor=white)
![SQL Server](https://img.shields.io/badge/SQL%20Server-CC2927?logo=microsoftsqlserver&logoColor=white)
![pytest](https://img.shields.io/badge/tests-pytest-0A9EDC?logo=pytest&logoColor=white)

---

## Architecture

```mermaid
flowchart LR
    API[Open-Meteo<br/>archive API] -->|requests + retry/backoff| E[Extract]
    E -->|raw JSON| RAW[(data/raw<br/>landing zone)]
    E --> T[Transform<br/>pandas: flatten, validate, derive]
    T -->|rejected rows| LOG[warnings + run log]
    T --> L[Load<br/>staging table + MERGE]
    L --> DB[(SQL Server<br/>WeatherDW)]
    WM[(etl_watermark)] -->|last loaded date| E
    L -->|advance| WM
```

| Step | What it does |
|---|---|
| **Plan** | Reads the per-city **watermark** and requests only `last_loaded_date + 1` up to `today - lag_days`. Supports `--full-refresh` and `--start` backfills. |
| **Extract** | `requests` session with **automatic retries and exponential backoff** on 429/5xx. Every raw response is archived as JSON, so loads can be replayed. |
| **Transform** | Flattens the column-oriented API payload, coerces types, drops days not yet published, **rejects invalid rows** (min > max, out-of-range temperatures, negative rain) with a reason, removes duplicates and derives `temp_range_c`, `is_rainy_day`, `is_frost_day`, `is_hot_day`. |
| **Load** | Bulk inserts into a `#stage` temp table (`fast_executemany`), then a single **`MERGE`** that inserts new days and updates only changed ones. Runs in a transaction. |
| **Observe** | Structured logging, a summary table in the console and one row per city in `etl_run_log`. **A failing city does not stop the others.** |

## Quick start

```powershell
git clone https://github.com/shiddat0990-netizen/python-weather-etl.git
cd python-weather-etl
pip install -r requirements.txt

python -m weather_etl --target sqlite     # no database server needed
python -m weather_etl                     # SQL Server, connection string in config.toml
```

Other options:

```powershell
python -m weather_etl --full-refresh      # ignore watermarks, reload from default_start_date
python -m weather_etl --start 2025-06-01  # backfill from a date
python -m weather_etl -v                  # debug logging (shows API calls)
```

The SQL Server target creates the `WeatherDW` database and its tables on first run. Cities, start date and connection string are in [`config.toml`](config.toml).

## Example run

First run loads full history; the next run on the same day has nothing to do:

```
city       window                    fetched  loaded rejected  status
Tashkent   2023-01-01 -> 2026-12-15     1445    1445        0  success
Samarkand  2023-01-01 -> 2026-12-15     1445    1445        0  success
Bukhara    2023-01-01 -> 2026-12-15     1445    1445        0  success
...

city       window                    fetched  loaded rejected  status
Tashkent   -                               0       0        0  skipped already up to date
...
```

## Analysis

[`sql/analysis_queries.sql`](sql/analysis_queries.sql) answers a few questions on the loaded data, including a **gaps-and-islands** query for the longest heatwave per city:

```
city      from_date   to_date     days_at_or_above_35C
Bukhara   2023-06-26  2023-08-12  48
Dushanbe  2024-07-20  2024-08-17  29
Tashkent  2024-07-20  2024-08-16  28
```

## Tests

```powershell
python -m pytest -q
```

The tests use a **fake API client** and an **in-memory SQLite** database, so they run offline in a couple of seconds. They cover:

- column mapping, derived flags, rejection rules, de-duplication
- the first run loading full history
- the second run being **incremental** (only new dates requested) and **idempotent** (re-running changes nothing)
- one city failing while the others still load, with the failure written to the run log

## Project structure

```
├── weather_etl/
│   ├── __main__.py     # CLI (argparse) and summary output
│   ├── config.py       # typed settings from config.toml
│   ├── extract.py      # API client with retries, raw archive
│   ├── transform.py    # pandas cleaning and enrichment
│   ├── load.py         # SQL Server (MERGE) and SQLite (UPSERT) loaders
│   └── pipeline.py     # watermark planning and orchestration
├── tests/              # pytest suite, offline
├── sql/analysis_queries.sql
├── config.toml
└── requirements.txt
```

## Skills demonstrated

REST API ingestion · retry and backoff · pandas data cleaning · data validation with reject handling · incremental loading with watermarks · idempotent upserts (`MERGE`, `ON CONFLICT`) · bulk loading with pyodbc · loader abstraction (SQL Server / SQLite) · logging and run auditing · unit and integration testing with pytest
