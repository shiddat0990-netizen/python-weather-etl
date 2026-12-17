import datetime as dt

from weather_etl.config import City
from weather_etl.transform import clean, to_dataframe

CITY = City("Tashkent", "Uzbekistan", 41.3, 69.24)


def payload(**overrides):
    daily = {
        "time": ["2025-01-01", "2025-01-02", "2025-01-03"],
        "temperature_2m_max": [5.0, 8.2, 36.5],
        "temperature_2m_min": [-2.0, 1.0, 20.0],
        "temperature_2m_mean": [1.5, 4.0, 28.0],
        "precipitation_sum": [0.0, 3.4, 0.2],
        "wind_speed_10m_max": [10.0, 12.5, 8.0],
    }
    daily.update(overrides)
    return {"daily": daily}


def test_to_dataframe_maps_columns_and_adds_city():
    df = to_dataframe(payload(), CITY)
    assert len(df) == 3
    assert {"city", "country", "weather_date", "temp_max_c", "precipitation_mm"} <= set(df.columns)
    assert (df["city"] == "Tashkent").all()


def test_clean_derives_flags():
    good, bad = clean(to_dataframe(payload(), CITY))
    assert bad.empty
    assert good["weather_date"].tolist() == [dt.date(2025, 1, 1), dt.date(2025, 1, 2), dt.date(2025, 1, 3)]
    assert good["temp_range_c"].tolist() == [7.0, 7.2, 16.5]
    assert good["is_frost_day"].tolist() == [True, False, False]
    assert good["is_rainy_day"].tolist() == [False, True, False]
    assert good["is_hot_day"].tolist() == [False, False, True]


def test_clean_rejects_invalid_rows():
    p = payload(temperature_2m_min=[-2.0, 9.0, 20.0],          # day 2: min > max
                precipitation_sum=[0.0, 3.4, -1.0])             # day 3: negative rain
    good, bad = clean(to_dataframe(p, CITY))
    assert len(good) == 1
    assert sorted(bad["reject_reason"]) == ["negative precipitation", "temp_min greater than temp_max"]


def test_clean_drops_days_not_yet_published():
    p = payload(temperature_2m_max=[5.0, None, None], temperature_2m_min=[-2.0, None, None],
                temperature_2m_mean=[1.5, None, None], precipitation_sum=[0.0, None, None],
                wind_speed_10m_max=[10.0, None, None])
    good, bad = clean(to_dataframe(p, CITY))
    assert len(good) == 1 and bad.empty


def test_clean_removes_duplicate_days_keeping_last():
    p = {"daily": {"time": ["2025-01-01", "2025-01-01"],
                   "temperature_2m_max": [5.0, 6.0], "temperature_2m_min": [0.0, 0.5],
                   "temperature_2m_mean": [2.0, 3.0], "precipitation_sum": [0.0, 0.0],
                   "wind_speed_10m_max": [5.0, 5.0]}}
    good, _ = clean(to_dataframe(p, CITY))
    assert len(good) == 1
    assert good.loc[0, "temp_max_c"] == 6.0
