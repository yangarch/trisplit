#!/usr/bin/env python3
"""Export canonical coaching inputs AFTER dbt_test, outside the web report root."""
from __future__ import annotations

import argparse
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from coach_contract import build_bundle, local_time, pool_length_m


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")
    temp.chmod(0o600)
    temp.replace(path)


def swim_pool_length(row: dict, raw_dir: Path, confirmed: dict) -> float | None:
    override = confirmed.get(str(row["activity_id"]))
    if override is not None:
        return pool_length_m(override)
    source_id = (row["raw"].get("_intervals") or {}).get("id")
    if not isinstance(source_id, str) or not re.fullmatch(r"i\d+", source_id):
        return None
    day = local_time(row["raw"])[:10]
    try:
        activity = json.loads((raw_dir / f"{day}_{source_id}.json").read_text())
    except FileNotFoundError:
        return None
    if activity.get("id") == source_id and activity.get("type") in ("Swim", "OpenWaterSwim"):
        return pool_length_m(activity.get("pool_length"))
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--since", default=os.environ.get("COACH_SINCE"))
    ap.add_argument("--out", default=os.environ.get("COACH_OUTBOX"))
    ap.add_argument("--quality-checked", action="store_true", help="Only after dbt test succeeds")
    ap.add_argument('--swim-sections', action='store_true',
                    default=os.environ.get('COACH_SWIM_SECTIONS_ENABLED', 'false').lower() == 'true',
                    help='Include verified bounded FIT section evidence (receiver must support it first)')
    ap.add_argument('--cycling-sections', action='store_true',
                    default=os.environ.get('COACH_CYCLING_SECTIONS_ENABLED', 'false').lower() == 'true',
                    help='Include bounded cycling sections and local GPS-matched comparisons')
    ap.add_argument('--cycling-training', action='store_true',
                    default=os.environ.get('COACH_CYCLING_TRAINING_ENABLED', 'false').lower() == 'true',
                    help='Include intensity distribution and high-output counts after receiver upgrade')
    args = ap.parse_args()
    if args.cycling_training and not args.cycling_sections:
        ap.error('--cycling-training requires --cycling-sections')
    if not args.quality_checked or not args.since or not args.out:
        ap.error("--quality-checked, --since and --out are required")
    since = datetime.strptime(args.since, "%Y-%m-%d").date()
    today = datetime.now(ZoneInfo("Asia/Seoul")).date()
    oldest = max(since, today - timedelta(days=14))
    history_since = oldest - timedelta(days=84)
    out = Path(args.out).resolve()
    # Explicit private location; never put the payloads under the served report directory.
    root = Path(os.environ.get("TC_ROOT", Path(__file__).resolve().parents[2])).resolve()
    if out.is_relative_to(root / "reports/web") or out.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Coach output must be outside the code repository and web root")
    overrides = root / "activities/swimming/pool-length-overrides.json"
    confirmed = json.loads(overrides.read_text()) if overrides.exists() else {}
    if not isinstance(confirmed, dict) or any(not k.isdecimal() or pool_length_m(v) is None for k, v in confirmed.items()):
        raise ValueError("Pool overrides must map canonical activity IDs to positive lengths in meters")
    session_file = root / "activities/swimming/session-type-overrides.json"
    session_types = json.loads(session_file.read_text()) if session_file.exists() else {}
    if not isinstance(session_types, dict) or any(not k.isdecimal() or v not in ("lesson", "free_swim")
                                               for k, v in session_types.items()):
        raise ValueError("Swim session overrides must map canonical IDs to lesson or free_swim")
    raw_dir = root / "activities/intervals/raw"
    section_lookup = None
    if args.swim_sections:
        from swim_section_history import SectionCache
        try:
            cache_state = json.loads((root / 'activities/intervals/state.json').read_text())
        except (OSError, ValueError):
            cache_state = {}
        section_lookup = SectionCache(root / 'activities/intervals', cache_state).get
    from spark_session import get_spark
    spark = get_spark("export-coach")
    spark.sparkContext.setLogLevel("ERROR")
    try:
        rows = [r.asDict(recursive=True) for r in spark.sql(f"""
          SELECT f.*, s.moving_time,s.elapsed_time,s.average_speed,s.max_speed,s.max_heartrate,s.device_name,
                 b._raw AS raw_json,p.ftp_watts,CAST(ftp.effective_date AS STRING) AS ftp_date,
                 d.power_dropout,s.device_watts,s.gear_id,
                 CAST(s.start_ts_utc AS DOUBLE) AS cycling_start_epoch_s
          FROM tc.gold.mart_activity_feed f
          JOIN tc.silver.activities s ON f.activity_id=s.activity_id
          JOIN tc.bronze.activities b ON f.activity_id=b.activity_id
          LEFT JOIN tc.gold.mart_ride_power p ON f.activity_id=p.activity_id
          LEFT JOIN (SELECT ftp_watts,max(effective_date) AS effective_date FROM tc.gold.ftp_log
                     WHERE is_current GROUP BY ftp_watts) ftp ON p.ftp_watts=ftp.ftp_watts
          LEFT JOIN tc.gold.mart_ride_durability d ON f.activity_id=d.activity_id
          WHERE f.sport IN ('cycling','running','swimming') AND NOT s.is_duplicate
            AND f.start_date_key >= DATE'{history_since.isoformat()}'
          ORDER BY f.start_ts_utc
        """).collect()]
        for r in rows:
            r["raw"] = json.loads(r.pop("raw_json"))
            if r["sport"] == "swimming":
                r["pool_length_m"] = swim_pool_length(r, raw_dir, confirmed)
                r["swim_session_type"] = session_types.get(str(r["activity_id"]))
        targets = [r for r in rows if oldest <= r["start_date_key"] <= today]
        by_id = defaultdict(list)
        if targets:
            ids = ",".join(str(int(r["activity_id"])) for r in targets)
            # No GPS selected, even in the in-memory handoff representation.
            for point in spark.sql(f"""SELECT activity_id,point_idx,time_offset_s,distance_m,speed_ms,heartrate,watts
              FROM tc.bronze.streams WHERE activity_id IN ({ids}) ORDER BY activity_id,point_idx""").collect():
                by_id[point["activity_id"]].append(point.asDict())
        cycling_sections = {}
        if args.cycling_sections:
            from cycling_section_history import from_spark
            cycling_sections = from_spark(spark, rows, targets, training=args.cycling_training)
        exported = datetime.now(timezone.utc).isoformat()
        files = []
        for row in targets:
            payload = build_bundle(row, row["raw"], rows, by_id[row["activity_id"]], run_id=args.run_id,
                                   exported_at=exported, swim_section_lookup=section_lookup,
                                   cycling_sections=cycling_sections.get(int(row["activity_id"])),
                                   cycling_history_sections=cycling_sections if args.cycling_training else None)
            name = f"{row['activity_id']}.json"
            atomic_json(out / name, payload)
            files.append(name)
        swims = spark.sql("""
          SELECT f.activity_id, substring(get_json_object(b._raw, '$.start_date_local'), 1, 19) AS start_local,
                 f.distance_km * 1000 AS distance, s.moving_time
          FROM tc.gold.mart_activity_feed f
          JOIN tc.silver.activities s ON f.activity_id=s.activity_id
          JOIN tc.bronze.activities b ON f.activity_id=b.activity_id
          WHERE f.sport='swimming' AND NOT s.is_duplicate
          ORDER BY f.activity_id
        """).collect()
        catalog = []
        for swim in swims:
            record = swim.asDict()
            try:
                if len(record['start_local'] or '') != 19:
                    continue
                datetime.fromisoformat(record['start_local'])
            except ValueError:
                continue
            catalog.append(record)
        atomic_json(out / "swim-catalog.json", catalog)
        atomic_json(out / "manifest.json", {"schema_version": 1, "pipeline_run": args.run_id, "files": files, "swim_catalog": True})
        print(f"[coach] exported {len(files)} canonical activities (no model call or notification)")
        return 0
    finally:
        spark.stop()


if __name__ == "__main__":
    raise SystemExit(main())
