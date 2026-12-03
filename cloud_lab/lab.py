#!/usr/bin/env python3
"""Prepare portable cloud experiments and compare exported metrics. Python stdlib only."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from contract import FIELDS, METRIC_FIELDS, compare_metrics, merge, reference, validate, write_csv
from render import render_platforms
from queries import views

HERE = Path(__file__).resolve().parent


def synthetic_batches():
    epoch = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())

    def row(aid, day, offset=0, activity_type="Ride", distance=10000, moving=1200,
            elapsed=1800, elev=100):
        return validate(dict(activity_id=aid, source_version=1, activity_type=activity_type,
                             start_epoch=epoch + day * 86400 + offset,
                             start_date_key=(datetime(2026, 1, 1) + timedelta(days=day)).date().isoformat(),
                             distance_m=distance, moving_s=moving, elapsed_s=elapsed, elev_m=elev))

    initial = [
        # Transitive overlap: 1 overlaps 2, 2 overlaps 3; 1 and 3 do not intersect.
        row(1, 0, elapsed=1000, moving=900), row(2, 0, 900, elapsed=1000, moving=900),
        row(3, 0, 1800, elapsed=1200, moving=1000),
        # Zero-distance data inside a session must not break that session.
        row(4, 0, 500, distance=0, moving=0, elapsed=100, elev=None),
        row(5, 1, activity_type="Run", distance=5000),
        row(6, 2, activity_type="Swim", distance=1000, moving=1000, elapsed=2400, elev=0),
        row(7, 3, activity_type="OpenWaterSwim", distance=2000, moving=3000, elapsed=3000, elev=None),
        # All-rest-included month => NULL pace, not zero or an invented estimate.
        row(8, 31, activity_type="Swim", distance=1000, moving=2000, elapsed=2000),
        row(9, 5, activity_type="Walk", distance=2000, moving=None, elapsed=2000),
        row(10, 6, activity_type="Yoga", distance=0, moving=0, elapsed=1000),
    ]
    late = [row(11, 2, 7200, activity_type="Swim", distance=500, moving=400, elapsed=900)]
    correction = [dict(initial[4], source_version=2, distance_m=5500),
                  # Correcting a timestamp must recompute earlier overlap groups.
                  dict(initial[1], source_version=2, start_epoch=epoch + 4000)]
    return [("01_initial", initial), ("02_replay", initial + [initial[0]]),
            ("03_late", late), ("04_correction", correction), ("05_stale_replay", initial)]


def local_sql_metrics(current):
    """Run SELECTs in SQLite, not a Snowflake/Spark emulator or cloud execution."""
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE activities (activity_id INTEGER, source_version INTEGER, activity_type TEXT, "
                   "start_epoch INTEGER, start_date_key TEXT, distance_m REAL, moving_s INTEGER, elapsed_s INTEGER, elev_m REAL)")
        db.executemany("INSERT INTO activities VALUES (?,?,?,?,?,?,?,?,?)",
                       [tuple(row[key] for key in FIELDS) for row in current.values()])
        for name, query in views("sqlite").items():
            db.execute(f"CREATE VIEW {name} AS {query}")
        return [dict(row) for row in db.execute("SELECT * FROM validation_metrics")]


def local_check(batches):
    current, checks = {}, []
    previous = None
    for name, batch in batches:
        current = merge(current, batch)
        expected = reference(current)
        count = compare_metrics(expected, local_sql_metrics(current))
        if name == "02_replay":
            compare_metrics(previous, expected)
        checks.append(dict(scenario=name, activity_rows=len(current), metric_cells=count))
        previous = expected
    # Stale input cannot undo either correction.
    if current[5]["distance_m"] != 5500 or current[2]["source_version"] != 2:
        raise AssertionError("Stale replay reverted corrected data")
    conflict = [dict(current[5], distance_m=1)]
    try:
        merge(current, conflict)
    except ValueError:
        pass
    else:
        raise AssertionError("Conflicting source version was accepted")
    return dict(execution="local_sqlite_and_python", cloud_executed=False,
                scenarios=checks, conflicting_version_rejected=True)


def prepare(out):
    out.mkdir(parents=True, exist_ok=True)
    data = out / "inputs"
    data.mkdir(exist_ok=True)
    batches = synthetic_batches()
    current, manifest = {}, []
    for name, batch in batches:
        write_csv(data / f"{name}.csv", batch)
        current = merge(current, batch)
        expected = reference(current)
        write_csv(data / f"expected_{name}.csv", expected, METRIC_FIELDS)
        manifest.append(dict(scenario=name, input_rows=len(batch), state_rows=len(current),
                             expected_metric_cells=len(expected),
                             input_sha256=hashlib.sha256((data / f"{name}.csv").read_bytes()).hexdigest()))
    write_csv(data / "06_conflict.csv", [dict(current[5], distance_m=1)])
    (out / "manifest.json").write_text(json.dumps(dict(dataset="synthetic", batches=manifest), indent=2) + "\n")
    report = local_check(batches)
    (out / "local_check.json").write_text(json.dumps(report, indent=2) + "\n")
    render_platforms(out, [name for name, _ in batches])
    print(json.dumps(dict(output=str(out), **report), indent=2))


def export_raw(raw_dirs, out, limit):
    """Opt-in local subset export. No network, source writes, GPS, names or health fields."""
    if out.resolve().is_relative_to(HERE.parent):
        raise ValueError("Real-data exports must be outside the public trisplit repository")
    candidates = {}
    for directory in raw_dirs:
        for path in sorted(directory.glob("*.json")):
            raw = json.loads(path.read_text())
            if not isinstance(raw, dict) or "id" not in raw:
                raise ValueError("Expected one normalised activity object per JSON file")
            aid = int(raw["id"])
            if aid in candidates and raw != candidates[aid]:
                raise ValueError("Conflicting duplicate IDs across raw directories; select a single canonical source")
            candidates[aid] = raw
    chosen = sorted(candidates.values(), key=lambda raw: (raw["start_date"], int(raw["id"])))[:limit]
    if not chosen:
        raise ValueError("No activity records found")
    first = datetime.fromisoformat(chosen[0]["start_date"].replace("Z", "+00:00"))
    shift = datetime(2026, 1, 1, tzinfo=timezone.utc).date() - first.date()
    rows = []
    for index, raw in enumerate(chosen, 1):
        start = datetime.fromisoformat(raw["start_date"].replace("Z", "+00:00"))
        if start.utcoffset() is None:
            raise ValueError("UTC start_date must include a timezone")
        local_date = datetime.fromisoformat(raw["start_date_local"].replace("Z", "+00:00")).date()
        rows.append(validate(dict(activity_id=index, source_version=1, activity_type=raw["type"],
                                  start_epoch=int((start + shift).timestamp()),
                                  start_date_key=(local_date + shift).isoformat(), distance_m=raw["distance"],
                                  moving_s=raw.get("moving_time"), elapsed_s=raw["elapsed_time"],
                                  elev_m=raw.get("total_elevation_gain"))))
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "activities.csv", rows)
    write_csv(out / "expected.csv", reference(merge({}, rows)), METRIC_FIELDS)
    (out / "README.txt").write_text("Private local export. IDs remapped and dates shifted; still personal activity data.\n"
                                    "No upload performed. Subset-only dedup: boundary overlaps outside the subset are excluded.\n"
                                    "source_version=1 is a lab snapshot version, not a provider update timestamp.\n")
    print(json.dumps(dict(rows=len(rows), output=str(out), uploaded=False)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--out", type=Path, default=HERE / "generated")
    sub.add_parser("local-check")
    p = sub.add_parser("check")
    p.add_argument("--expected", type=Path, required=True)
    p.add_argument("--actual", type=Path, required=True)
    p = sub.add_parser("export-raw")
    p.add_argument("--raw-dir", type=Path, action="append", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--limit", type=int, default=300, choices=range(1, 501), metavar="1..500")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.out)
        elif args.command == "local-check":
            print(json.dumps(local_check(synthetic_batches()), indent=2))
        elif args.command == "export-raw":
            export_raw(args.raw_dir, args.out, args.limit)
        else:
            with args.expected.open(newline="", encoding="utf-8-sig") as left, args.actual.open(newline="", encoding="utf-8-sig") as right:
                count = compare_metrics(list(csv.DictReader(left)), list(csv.DictReader(right)))
            print(json.dumps(dict(metric_cells=count, matched=True,
                                  note="Export comparison only; platform execution provenance must be recorded separately")))
    except (ValueError, KeyError, OSError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
