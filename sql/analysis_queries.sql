/* Example analysis on the loaded data (SQL Server, database WeatherDW). */
USE WeatherDW;
GO

-- 1. Climate summary per city and year
SELECT city, YEAR(weather_date)                    AS [year],
       CAST(AVG(temp_mean_c) AS DECIMAL(4, 1))     AS avg_temp_c,
       MAX(temp_max_c)                             AS hottest_c,
       MIN(temp_min_c)                             AS coldest_c,
       SUM(precipitation_mm)                       AS total_rain_mm,
       SUM(CAST(is_rainy_day AS INT))              AS rainy_days,
       SUM(CAST(is_frost_day AS INT))              AS frost_days,
       SUM(CAST(is_hot_day   AS INT))              AS days_above_35c
FROM dbo.daily_weather
GROUP BY city, YEAR(weather_date)
ORDER BY city, [year];
GO

-- 2. Hottest day ever recorded in each city
SELECT city, weather_date, temp_max_c
FROM (
    SELECT city, weather_date, temp_max_c,
           ROW_NUMBER() OVER (PARTITION BY city ORDER BY temp_max_c DESC, weather_date) AS rn
    FROM dbo.daily_weather
) AS ranked
WHERE rn = 1
ORDER BY temp_max_c DESC;
GO

-- 3. Longest heatwave (consecutive days >= 35 C) per city: gaps-and-islands
WITH hot AS (
    SELECT city, weather_date,
           DATEADD(DAY, -ROW_NUMBER() OVER (PARTITION BY city ORDER BY weather_date), weather_date) AS island
    FROM dbo.daily_weather
    WHERE is_hot_day = 1
),
streaks AS (
    SELECT city, MIN(weather_date) AS from_date, MAX(weather_date) AS to_date, COUNT(*) AS days,
           ROW_NUMBER() OVER (PARTITION BY city ORDER BY COUNT(*) DESC, MIN(weather_date)) AS rn
    FROM hot
    GROUP BY city, island
)
SELECT city, from_date, to_date, days
FROM streaks
WHERE rn = 1
ORDER BY days DESC;
GO

-- 4. Pipeline health: last run per city
SELECT city, MAX(logged_at) AS last_run,
       SUM(rows_loaded) AS rows_loaded_total,
       SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_runs
FROM dbo.etl_run_log
GROUP BY city
ORDER BY city;
