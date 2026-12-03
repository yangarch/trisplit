"""Generate self-contained native platform entry points; never connects to a service."""
from __future__ import annotations

import inspect
import json
from pathlib import Path

from contract import FIELDS, compare_metrics
from queries import INVALID_INPUT, conflict_queries, merge_sql, views


def render_platforms(out: Path, scenarios):
    snow = out / "snowflake"
    snow.mkdir(exist_ok=True)
    databricks = out / "databricks"
    databricks.mkdir(exist_ok=True)
    columns = ", ".join(f"{name} " + ("VARCHAR" if name in {"activity_type", "start_date_key"}
                                     else "DOUBLE" if name in {"distance_m", "elev_m"} else "BIGINT")
                        for name in FIELDS)
    setup = f"""-- Dedicated lab namespace. Existing pipeline and personal production data are not accessed.
CREATE WAREHOUSE IF NOT EXISTS TRISPLIT_LAB_WH WAREHOUSE_SIZE='XSMALL' AUTO_SUSPEND=60 INITIALLY_SUSPENDED=TRUE;
USE WAREHOUSE TRISPLIT_LAB_WH;
CREATE DATABASE IF NOT EXISTS TRISPLIT_CLOUD_LAB;
USE DATABASE TRISPLIT_CLOUD_LAB;
CREATE SCHEMA IF NOT EXISTS LAB;
USE SCHEMA LAB;
CREATE FILE FORMAT IF NOT EXISTS LAB_CSV TYPE=CSV SKIP_HEADER=1 FIELD_OPTIONALLY_ENCLOSED_BY='"' NULL_IF=('') ERROR_ON_COLUMN_COUNT_MISMATCH=TRUE;
CREATE STAGE IF NOT EXISTS INPUT_STAGE FILE_FORMAT=LAB_CSV;
CREATE TABLE IF NOT EXISTS activities ({columns});
CREATE OR REPLACE TABLE batch ({columns});
CREATE OR REPLACE TABLE expected_metrics (check_name VARCHAR, entity VARCHAR, metric VARCHAR, value VARCHAR);
-- Upload generated/inputs/*.csv to INPUT_STAGE in Snowsight before the numbered batch scripts.
-- Run in order on a fresh LAB schema. Each batch may also be retried; old batches do not reset corrected data.
"""
    for name, query in views("snowflake").items():
        setup += f"CREATE OR REPLACE VIEW {name} AS\n{query};\n"
    (snow / "00_setup.sql").write_text(setup)
    (snow / "00_private_setup.sql").write_text(setup.replace("SCHEMA IF NOT EXISTS LAB;", "SCHEMA IF NOT EXISTS PRIVATE_SAMPLE;").replace("USE SCHEMA LAB;", "USE SCHEMA PRIVATE_SAMPLE;"))
    inside, stored = conflict_queries()
    date_guard = "TRY_TO_DATE(start_date_key, 'YYYY-MM-DD') IS NULL OR NOT REGEXP_LIKE(start_date_key, '[0-9]{4}-[0-9]{2}-[0-9]{2}')"
    input_guard = INVALID_INPUT + " OR " + date_guard + " OR NOT (distance_m BETWEEN 0 AND 1e15) OR (elev_m IS NOT NULL AND NOT (ABS(elev_m) <= 1e9))"
    checks = f"""DECLARE
 invalid_input EXCEPTION (-20001, 'Invalid activity input; target was not merged');
 conflicting_version EXCEPTION (-20002, 'Conflicting source version; target was not merged');
 duplicate_target EXCEPTION (-20003, 'Duplicate target ID; use a fresh lab schema');
BEGIN
 IF (EXISTS (SELECT 1 FROM batch WHERE {input_guard})) THEN RAISE invalid_input; END IF;
 IF (EXISTS (SELECT activity_id FROM activities GROUP BY activity_id HAVING COUNT(*) > 1)) THEN RAISE duplicate_target; END IF;
 IF (EXISTS ({inside})) THEN RAISE conflicting_version; END IF;
 IF (EXISTS ({stored})) THEN RAISE conflicting_version; END IF;
 {merge_sql()};
END;
"""
    comparison = """CREATE OR REPLACE VIEW metric_mismatches AS
SELECT COALESCE(e.check_name,a.check_name) AS check_name, COALESCE(e.entity,a.entity) AS entity,
 COALESCE(e.metric,a.metric) AS metric
FROM expected_metrics e FULL OUTER JOIN validation_metrics a
ON e.check_name=a.check_name AND e.entity=a.entity AND e.metric=a.metric
WHERE e.check_name IS NULL OR a.check_name IS NULL
 OR (e.value IS NULL AND a.value IS NOT NULL) OR (e.value IS NOT NULL AND a.value IS NULL)
 OR (e.value IS NOT NULL AND a.value IS NOT NULL AND (
   (e.metric IN ('first_date','last_date') AND e.value <> a.value)
   OR (e.metric NOT IN ('first_date','last_date') AND (
     TRY_TO_DOUBLE(e.value) IS NULL OR TRY_TO_DOUBLE(a.value) IS NULL
     OR ABS(TRY_TO_DOUBLE(e.value)-TRY_TO_DOUBLE(a.value)) > 0.000001 + ABS(TRY_TO_DOUBLE(e.value))*1e-10))));
DECLARE
 mismatch EXCEPTION (-20004, 'Metric mismatch or invalid expected metrics');
BEGIN
 IF (EXISTS (SELECT 1 FROM metric_mismatches)) THEN RAISE mismatch; END IF;
 IF (NOT EXISTS (SELECT 1 FROM expected_metrics)) THEN RAISE mismatch; END IF;
 IF (EXISTS (SELECT check_name,entity,metric FROM expected_metrics GROUP BY check_name,entity,metric HAVING COUNT(*)>1)) THEN RAISE mismatch; END IF;
END;
SELECT COUNT(*) AS metric_cells, 'matched' AS validation FROM validation_metrics;
-- Download this result as CSV; retain batch name and Query IDs from Query History separately.
SELECT check_name,entity,metric,value FROM validation_metrics ORDER BY check_name,entity,metric;
"""
    prefix = "USE WAREHOUSE TRISPLIT_LAB_WH;\nUSE DATABASE TRISPLIT_CLOUD_LAB;\nUSE SCHEMA LAB;\n"
    for scenario in scenarios + ["06_conflict"]:
        text = prefix + "TRUNCATE TABLE batch;\n"
        text += f"COPY INTO batch FROM @INPUT_STAGE FILES=('{scenario}.csv') FILE_FORMAT=(FORMAT_NAME=LAB_CSV) FORCE=TRUE ON_ERROR=ABORT_STATEMENT;\n"
        text += checks
        if scenario != "06_conflict":
            text += "TRUNCATE TABLE expected_metrics;\n"
            text += f"COPY INTO expected_metrics FROM @INPUT_STAGE FILES=('expected_{scenario}.csv') FILE_FORMAT=(FORMAT_NAME=LAB_CSV) FORCE=TRUE ON_ERROR=ABORT_STATEMENT;\n"
            text += comparison
        else:
            text = "-- Expected failure after 04/05: exception -20002; activities must remain unchanged.\n" + text
        (snow / f"{scenario}.sql").write_text(text)
    (snow / "07_custom.sql").write_text(prefix.replace("USE SCHEMA LAB;", "USE SCHEMA PRIVATE_SAMPLE;") + "TRUNCATE TABLE batch;\n"
        "COPY INTO batch FROM @INPUT_STAGE FILES=('activities.csv') FILE_FORMAT=(FORMAT_NAME=LAB_CSV) FORCE=TRUE ON_ERROR=ABORT_STATEMENT;\n"
        + checks + "TRUNCATE TABLE expected_metrics;\n"
        "COPY INTO expected_metrics FROM @INPUT_STAGE FILES=('expected.csv') FILE_FORMAT=(FORMAT_NAME=LAB_CSV) FORCE=TRUE ON_ERROR=ABORT_STATEMENT;\n"
        + comparison)
    view_definitions = json.dumps(views("databricks"), ensure_ascii=False, indent=2)
    notebook = '''# Databricks notebook source
# MAGIC %md
# MAGIC # trisplit cloud lab — isolated sample, no production collector
# MAGIC Run the setup cell once, upload generated/inputs/*.csv to the displayed Volume path,
# MAGIC then run the remaining cells. Use this notebook as a serverless Job with parameters.
# MAGIC Execute scenarios 01→05 in order; 06_conflict must fail before changing activities.

# COMMAND ----------
import csv
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

dbutils.widgets.text("catalog", spark.sql("SELECT current_catalog()").first()[0])
dbutils.widgets.text("schema", "trisplit_cloud_lab")
dbutils.widgets.text("scenario", "01_initial")
catalog = dbutils.widgets.get("catalog")
schema = dbutils.widgets.get("schema")
scenario = dbutils.widgets.get("scenario")
if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in (catalog, schema)):
    raise ValueError("Use simple catalog/schema identifiers")
if scenario not in SCENARIOS:
    raise ValueError("Unknown scenario")
if scenario == "custom" and schema == "trisplit_cloud_lab":
    raise ValueError("Set schema=trisplit_private_sample for custom data; keep synthetic and private runs separate")
spark.sql(f"USE CATALOG `{catalog}`")
spark.sql(f"CREATE SCHEMA IF NOT EXISTS `{schema}`")
spark.sql(f"USE SCHEMA `{schema}`")
spark.sql("CREATE VOLUME IF NOT EXISTS inputs")
volume = Path(f"/Volumes/{catalog}/{schema}/inputs")
print(f"Upload CSVs to {volume}")

# COMMAND ----------
input_name = "activities" if scenario == "custom" else scenario
expected_name = "expected" if scenario == "custom" else f"expected_{scenario}"
input_path = volume / f"{input_name}.csv"
if not input_path.exists():
    raise FileNotFoundError("Upload input CSVs to the Volume shown above, then rerun this cell")
schema_ddl = "activity_id BIGINT, source_version BIGINT, activity_type STRING, start_epoch BIGINT, start_date_key STRING, distance_m DOUBLE, moving_s BIGINT, elapsed_s BIGINT, elev_m DOUBLE"
batch = (spark.read.schema(schema_ddl).option("header", True).option("enforceSchema", False)
         .option("mode", "FAILFAST").option("nullValue", "").csv(str(input_path)))
batch.createOrReplaceTempView("batch")
spark.sql(f"CREATE TABLE IF NOT EXISTS activities ({schema_ddl}) USING DELTA")
if spark.sql("SELECT 1 FROM batch WHERE INVALID_INPUT OR try_cast(start_date_key AS DATE) IS NULL OR NOT (start_date_key RLIKE '^[0-9]{4}-[0-9]{2}-[0-9]{2}$') OR NOT (distance_m BETWEEN 0 AND 1e15) OR (elev_m IS NOT NULL AND NOT (ABS(elev_m) <= 1e9)) LIMIT 1").count():
    raise ValueError("Invalid batch; activities unchanged")
if spark.sql("SELECT activity_id FROM activities GROUP BY activity_id HAVING COUNT(*)>1 LIMIT 1").count():
    raise ValueError("Duplicate target activity IDs; use a fresh lab schema")
for query in CONFLICT_QUERIES:
    if spark.sql(query).limit(1).count():
        raise ValueError("Conflicting source version; activities unchanged")
spark.sql(MERGE_SQL)

# COMMAND ----------
# Full recomputation is intentional: late or corrected intervals can change prior groups.
VIEW_DEFINITIONS
for name, query in view_definitions.items():
    spark.sql(f"CREATE OR REPLACE VIEW {name} AS {query}")

# COMMAND ----------
COMPARE_FUNCTION

actual = [row.asDict() for row in spark.sql("SELECT * FROM validation_metrics ORDER BY check_name,entity,metric").collect()]
expected_path = volume / f"{expected_name}.csv"
with expected_path.open(newline="", encoding="utf-8-sig") as handle:
    expected = list(csv.DictReader(handle))
matched = compare_metrics(expected, actual)
output = io.StringIO()
writer = csv.DictWriter(output, fieldnames=("check_name", "entity", "metric", "value"))
writer.writeheader()
writer.writerows(actual)
(volume / f"actual_{scenario}.csv").write_text(output.getvalue())
evidence = dict(platform="databricks", scenario=scenario, metric_cells=matched,
                activity_rows=spark.table("activities").count(), validated=True,
                input_sha256=hashlib.sha256(input_path.read_bytes()).hexdigest(),
                recorded_at=datetime.now(timezone.utc).isoformat())
(volume / f"evidence_{scenario}.json").write_text(json.dumps(evidence, indent=2))
print(json.dumps(evidence, indent=2))
# Retain the Job Run URL separately. On any raised exception, do not claim validation success.
'''
    replacements = {
        "SCENARIOS": repr(scenarios + ["06_conflict", "custom"]),
        "INVALID_INPUT": " ".join(INVALID_INPUT.split()),
        "CONFLICT_QUERIES": repr(conflict_queries()),
        "MERGE_SQL": repr(merge_sql()),
        "VIEW_DEFINITIONS": "view_definitions = " + view_definitions,
        "COMPARE_FUNCTION": inspect.getsource(compare_metrics),
    }
    for key, value in replacements.items():
        notebook = notebook.replace(key, value)
    (databricks / "trisplit_lab.py").write_text(notebook)
