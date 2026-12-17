"""End-to-end pipeline tests with a fake API client and an in-memory SQLite target."""
import datetime as dt

import pytest

from weather_etl.config import City, Settings
from weather_etl.load import SQLiteLoader
from weather_etl.pipeline import plan_window, run

TASHKENT = City("Tashkent", "Uzbekistan", 41.3, 69.24)
ALMATY = City("Almaty", "Kazakhstan", 43.24, 76.89)
TODAY = dt.date(2025, 1, 12)


class FakeClient:
    """Returns deterministic weather for any date range; can be told to fail for a city."""

    def __init__(self, fail_for: str | None = None):
        self.fail_for = fail_for
        self.calls: list[tuple[str, dt.date, dt.date]] = []

    def fetch_daily(self, city, start, end):
        self.calls.append((city.name, start, end))
        if city.name == self.fail_for:
            raise ConnectionError("API unavailable")
        days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
        return {"daily": {
            "time": [d.isoformat() for d in days],
            "temperature_2m_max": [5.0 + d.day for d in days],
            "temperature_2m_min": [-1.0 + d.day for d in days],
            "temperature_2m_mean": [2.0 + d.day for d in days],
            "precipitation_sum": [float(d.day % 3) for d in days],
            "wind_speed_10m_max": [10.0 for _ in days],
        }}


@pytest.fixture
def settings(tmp_path):
    return Settings(
        cities=(TASHKENT, ALMATY),
        default_start_date=dt.date(2025, 1, 1),
        lag_days=2,
        raw_dir=tmp_path / "raw",
        target="sqlite",
        sqlserver_connection="",
        sqlite_path=tmp_path / "weather.db",
    )


@pytest.fixture
def loader():
    db = SQLiteLoader(":memory:")
    yield db
    db.close()


def count_rows(loader, city=None):
    sql = "SELECT COUNT(*) FROM daily_weather" + (" WHERE city = ?" if city else "")
    return loader.conn.execute(sql, (city,) if city else ()).fetchone()[0]


def test_plan_window():
    end = dt.date(2025, 1, 10)
    default = dt.date(2025, 1, 1)
    assert plan_window(None, default, end) == (default, end)
    assert plan_window(dt.date(2025, 1, 5), default, end) == (dt.date(2025, 1, 6), end)
    assert plan_window(dt.date(2025, 1, 10), default, end) is None            # up to date
    assert plan_window(dt.date(2025, 1, 5), default, end, full_refresh=True) == (default, end)


def test_first_run_loads_full_history(settings, loader):
    results = run(settings, loader, FakeClient(), today=TODAY)
    assert [r.status for r in results] == ["success", "success"]
    assert count_rows(loader) == 2 * 10                      # Jan 1..10 for two cities
    assert loader.get_watermark("Tashkent") == dt.date(2025, 1, 10)
    assert (settings.raw_dir / "tashkent").exists()          # raw response archived


def test_second_run_is_incremental_and_idempotent(settings, loader):
    run(settings, loader, FakeClient(), today=TODAY)
    client = FakeClient()
    results = run(settings, loader, client, today=TODAY + dt.timedelta(days=3))
    assert client.calls[0][1:] == (dt.date(2025, 1, 11), dt.date(2025, 1, 13))   # only new days
    assert count_rows(loader) == 2 * 13
    assert all(r.loaded == 3 for r in results)

    # Re-running for the same day requests nothing and changes nothing.
    results = run(settings, loader, FakeClient(), today=TODAY + dt.timedelta(days=3))
    assert all(r.message == "already up to date" for r in results)
    assert count_rows(loader) == 2 * 13


def test_one_failing_city_does_not_stop_the_rest(settings, loader):
    results = run(settings, loader, FakeClient(fail_for="Tashkent"), today=TODAY)
    status = {r.city: r.status for r in results}
    assert status == {"Tashkent": "failed", "Almaty": "success"}
    assert count_rows(loader, "Tashkent") == 0
    assert count_rows(loader, "Almaty") == 10
    assert loader.get_watermark("Tashkent") is None          # will retry from scratch next time
    logged = loader.conn.execute("SELECT status FROM etl_run_log ORDER BY run_id").fetchall()
    assert [s for (s,) in logged] == ["failed", "success"]
