"""Shared SELECTs use portable SQL; storage and orchestration stay platform-specific."""
from contract import FIELDS, SPORTS


def silver_sql():
    cases = " ".join("WHEN activity_type IN (" + ",".join(repr(t) for t in sorted(types))
                     + f") THEN '{name}'" for name, types in SPORTS.items())
    columns = ", ".join(FIELDS)
    return f"""WITH normalised AS (
 SELECT {columns}, CASE {cases} ELSE 'other' END AS sport
 FROM activities
), preceding AS (
 SELECT *, MAX(start_epoch + elapsed_s) OVER (
   PARTITION BY sport ORDER BY start_epoch, activity_id
   ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS previous_end
 FROM normalised WHERE distance_m > 0
), grouped AS (
 SELECT *, SUM(CASE WHEN previous_end IS NULL OR start_epoch >= previous_end THEN 1 ELSE 0 END)
 OVER (PARTITION BY sport ORDER BY start_epoch, activity_id ROWS UNBOUNDED PRECEDING) AS session_id
 FROM preceding
), ranked AS (
 SELECT *, ROW_NUMBER() OVER (PARTITION BY sport, session_id ORDER BY elapsed_s DESC, activity_id) AS position,
 FIRST_VALUE(activity_id) OVER (PARTITION BY sport, session_id ORDER BY elapsed_s DESC, activity_id) AS primary_id
 FROM grouped
)
SELECT {columns}, sport, CASE WHEN position > 1 THEN 1 ELSE 0 END AS is_duplicate,
 CASE WHEN position > 1 THEN primary_id ELSE NULL END AS duplicate_of_activity_id FROM ranked
UNION ALL
SELECT {columns}, sport, 0 AS is_duplicate, CAST(NULL AS BIGINT) AS duplicate_of_activity_id
FROM normalised WHERE distance_m = 0"""


SPORT_TOTALS = """SELECT sport, COUNT(*) AS activities,
 SUM(distance_m / 1000.0) AS distance_km,
 SUM(moving_s / 3600.0) AS moving_h, SUM(COALESCE(elev_m, 0)) AS elev_m,
 AVG(distance_m / 1000.0) AS avg_km_per_activity,
 MIN(start_date_key) AS first_date, MAX(start_date_key) AS last_date
FROM silver_activities WHERE is_duplicate = 0 GROUP BY sport"""

SWIM_MONTHLY = """SELECT SUBSTR(start_date_key, 1, 7) AS month,
 COUNT(*) AS swims,
 SUM(CASE WHEN moving_s < 0.95 * elapsed_s THEN 1 ELSE 0 END) AS swims_rest_separated,
 SUM(distance_m) AS distance_m,
 100.0 * SUM(CASE WHEN moving_s < 0.95 * elapsed_s THEN moving_s END)
 / NULLIF(SUM(CASE WHEN moving_s < 0.95 * elapsed_s THEN distance_m END), 0) AS pace_s_per_100m
FROM silver_activities WHERE is_duplicate = 0 AND sport = 'swimming' AND distance_m > 0
GROUP BY SUBSTR(start_date_key, 1, 7)"""


def metric_sql(dialect):
    dtype = {"snowflake": "VARCHAR", "databricks": "STRING", "sqlite": "TEXT"}[dialect]
    queries = []
    for table, check, entity, names in [
        ("silver_activities", "silver", "activity_id", ["is_duplicate", "duplicate_of_activity_id"]),
        ("mart_sport_totals", "sport_totals", "sport", ["activities", "distance_km", "moving_h", "elev_m",
                                                         "avg_km_per_activity", "first_date", "last_date"]),
        ("mart_swim_monthly", "swim_monthly", "month", ["swims", "swims_rest_separated", "distance_m", "pace_s_per_100m"]),
    ]:
        for name in names:
            queries.append(f"SELECT '{check}' AS check_name, CAST({entity} AS {dtype}) AS entity, "
                           f"'{name}' AS metric, CAST({name} AS {dtype}) AS value FROM {table}")
    return "\nUNION ALL\n".join(queries)


def views(dialect):
    return {"silver_activities": silver_sql(), "mart_sport_totals": SPORT_TOTALS,
            "mart_swim_monthly": SWIM_MONTHLY, "validation_metrics": metric_sql(dialect)}


INVALID_INPUT = """activity_id IS NULL OR activity_id <= 0 OR source_version IS NULL OR source_version <= 0
 OR activity_type IS NULL OR start_epoch IS NULL OR start_epoch < 0 OR start_date_key IS NULL
 OR distance_m IS NULL OR distance_m < 0 OR elapsed_s IS NULL OR elapsed_s < 0
 OR (moving_s IS NOT NULL AND (moving_s < 0 OR moving_s > elapsed_s))
 OR (distance_m > 0 AND elapsed_s = 0)"""


def conflict_queries():
    columns = ", ".join(FIELDS)
    # DISTINCT collapses identical input retries before counting payloads per version.
    inside = f"SELECT activity_id, source_version FROM (SELECT DISTINCT {columns} FROM batch) d GROUP BY activity_id, source_version HAVING COUNT(*) > 1"
    differs = " OR ".join(f"NOT (s.{name} = t.{name} OR (s.{name} IS NULL AND t.{name} IS NULL))"
                          f" OR (s.{name} IS NULL AND t.{name} IS NOT NULL)"
                          f" OR (s.{name} IS NOT NULL AND t.{name} IS NULL)" for name in FIELDS[2:])
    stored = ("SELECT s.activity_id FROM batch s JOIN activities t ON s.activity_id=t.activity_id "
              "AND s.source_version=t.source_version WHERE " + differs)
    return inside, stored


def merge_sql():
    columns = ", ".join(FIELDS)
    updates = ", ".join(f"{name}=s.{name}" for name in FIELDS[1:])
    values = ", ".join(f"s.{name}" for name in FIELDS)
    return f"""MERGE INTO activities t USING (
 SELECT {columns} FROM (
 SELECT *, ROW_NUMBER() OVER (PARTITION BY activity_id ORDER BY source_version DESC) AS latest
 FROM (SELECT DISTINCT {columns} FROM batch) unique_versions) ranked WHERE latest=1
) s ON t.activity_id=s.activity_id
WHEN MATCHED AND s.source_version > t.source_version THEN UPDATE SET {updates}
WHEN NOT MATCHED THEN INSERT ({columns}) VALUES ({values})"""
