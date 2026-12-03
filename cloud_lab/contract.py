"""Small, dependency-free reference for the cloud lab; no collectors or credentials."""
from __future__ import annotations

import csv
import math
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

FIELDS = ("activity_id", "source_version", "activity_type", "start_epoch",
          "start_date_key", "distance_m", "moving_s", "elapsed_s", "elev_m")
INT_FIELDS = {"activity_id", "source_version", "start_epoch", "moving_s", "elapsed_s"}
NULLABLE = {"moving_s", "elev_m"}
METRIC_FIELDS = ("check_name", "entity", "metric", "value")
SPORTS = {
    "cycling": {"Ride", "VirtualRide", "EBikeRide", "GravelRide", "MountainBikeRide"},
    "running": {"Run", "TrailRun", "VirtualRun"},
    "swimming": {"Swim", "OpenWaterSwim"},
    "walking": {"Walk", "Hike"},
}


def sport(activity_type):
    return next((key for key, types in SPORTS.items() if activity_type in types), "other")


def validate(row):
    if set(row) != set(FIELDS):
        raise ValueError("Input must contain exactly the documented activity fields")
    result = {}
    for key in FIELDS:
        value = row[key]
        if value is None or value == "":
            if key not in NULLABLE:
                raise ValueError(f"Missing required field: {key}")
            result[key] = None
        elif key in INT_FIELDS:
            try:
                number = Decimal(str(value))
            except InvalidOperation as error:
                raise ValueError(f"Expected integer: {key}") from error
            if not number.is_finite() or number != number.to_integral_value():
                raise ValueError(f"Expected integer: {key}")
            if not -(2 ** 63) <= number < 2 ** 63:
                raise ValueError(f"Integer exceeds BIGINT range: {key}")
            result[key] = int(number)
        elif key in {"distance_m", "elev_m"}:
            result[key] = float(value)
            if not math.isfinite(result[key]):
                raise ValueError(f"Non-finite value: {key}")
        else:
            result[key] = str(value)
    if result["activity_id"] <= 0 or result["source_version"] <= 0:
        raise ValueError("IDs and source versions must be positive")
    if any(result[key] < 0 for key in ("start_epoch", "elapsed_s", "distance_m")):
        raise ValueError("Negative timestamp, elapsed time or distance")
    if result["moving_s"] is not None and not 0 <= result["moving_s"] <= result["elapsed_s"]:
        raise ValueError("Moving time must be between zero and elapsed time")
    if result["distance_m"] > 0 and result["elapsed_s"] == 0:
        raise ValueError("Positive distance requires positive elapsed time")
    if date.fromisoformat(result["start_date_key"]).isoformat() != result["start_date_key"]:
        raise ValueError("Date must use YYYY-MM-DD")
    return result


def read_rows(path):
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError("Unexpected CSV header")
        return [validate(row) for row in reader]


def write_csv(path, rows, fields=FIELDS):
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def merge(current, incoming):
    """Validate the whole batch before mutation; older versions never overwrite newer ones."""
    versions = {}
    for raw in incoming:
        row = validate(raw)
        key = (row["activity_id"], row["source_version"])
        if key in versions and versions[key] != row:
            raise ValueError("Conflicting payloads for the same ID and source version")
        previous = current.get(row["activity_id"])
        if previous and previous["source_version"] == row["source_version"] and previous != row:
            raise ValueError("Incoming payload conflicts with stored source version")
        versions[key] = row
    updated = {key: dict(row) for key, row in current.items()}
    for row in versions.values():
        previous = updated.get(row["activity_id"])
        if previous is None or row["source_version"] > previous["source_version"]:
            updated[row["activity_id"]] = row
    return updated


def classify(rows):
    """Independent oracle: connected components of pairwise interval intersections.

    SQL uses running window maxima instead. Small samples keep this O(n²) oracle cheap.
    Zero-distance rows never bridge otherwise separate groups.
    """
    rows = sorted((dict(row, sport=sport(row["activity_type"])) for row in rows),
                  key=lambda row: row["activity_id"])
    parent = list(range(len(rows)))

    def root(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for i, left in enumerate(rows):
        for j in range(i):
            right = rows[j]
            if (left["sport"] == right["sport"] and left["distance_m"] > 0
                    and right["distance_m"] > 0
                    and max(left["start_epoch"], right["start_epoch"])
                    < min(left["start_epoch"] + left["elapsed_s"],
                          right["start_epoch"] + right["elapsed_s"])):
                parent[root(i)] = root(j)
    groups = defaultdict(list)
    for i, row in enumerate(rows):
        groups[root(i)].append(row)
    for group in groups.values():
        primary = min(group, key=lambda row: (-row["elapsed_s"], row["activity_id"]))
        for row in group:
            row["is_duplicate"] = row["activity_id"] != primary["activity_id"]
            row["duplicate_of_activity_id"] = primary["activity_id"] if row["is_duplicate"] else None
    return rows


def reference(current):
    rows = classify(current.values())
    metrics = []

    def add(check, entity, metric, value):
        metrics.append(dict(check_name=check, entity=str(entity), metric=metric,
                            value=None if value is None else str(value)))

    totals, swims = defaultdict(list), defaultdict(list)
    for row in rows:
        add("silver", row["activity_id"], "is_duplicate", int(row["is_duplicate"]))
        add("silver", row["activity_id"], "duplicate_of_activity_id", row["duplicate_of_activity_id"])
        if row["is_duplicate"]:
            continue
        totals[row["sport"]].append(row)
        if row["sport"] == "swimming" and row["distance_m"] > 0:
            swims[row["start_date_key"][:7]].append(row)
    for key, group in totals.items():
        moving = [row["moving_s"] / 3600 for row in group if row["moving_s"] is not None]
        distance = sum(row["distance_m"] / 1000 for row in group)
        values = dict(activities=len(group), distance_km=distance,
                      moving_h=sum(moving) if moving else None,
                      elev_m=sum(row["elev_m"] or 0 for row in group),
                      avg_km_per_activity=distance / len(group),
                      first_date=min(row["start_date_key"] for row in group),
                      last_date=max(row["start_date_key"] for row in group))
        for name, value in values.items():
            add("sport_totals", key, name, value)
    for month, group in swims.items():
        eligible = [row for row in group if row["moving_s"] is not None
                    and row["moving_s"] < 0.95 * row["elapsed_s"]]
        pace = (100 * sum(row["moving_s"] for row in eligible)
                / sum(row["distance_m"] for row in eligible)) if eligible else None
        for name, value in dict(swims=len(group), swims_rest_separated=len(eligible),
                                distance_m=sum(row["distance_m"] for row in group),
                                pace_s_per_100m=pace).items():
            add("swim_monthly", month, name, value)
    return sorted(metrics, key=lambda row: tuple(row[key] for key in METRIC_FIELDS[:3]))


def compare_metrics(expected, actual):
    """Reject missing/extra/duplicate keys and NULL changes, with explicit numeric tolerance."""
    def indexed(rows):
        indexed_rows = {}
        for raw in rows:
            row = {str(key).lower(): value for key, value in raw.items()}
            if set(row) != {"check_name", "entity", "metric", "value"}:
                raise ValueError("Expected four validation_metrics columns")
            key = tuple(str(row[name]) for name in ("check_name", "entity", "metric"))
            if key in indexed_rows:
                raise ValueError(f"Duplicate metric key: {key}")
            indexed_rows[key] = row["value"]
        return indexed_rows
    left, right = indexed(expected), indexed(actual)
    errors = []
    for key in sorted(set(left) | set(right)):
        if key not in left or key not in right:
            errors.append(f"Missing or extra metric: {key}")
            continue
        a, b = left[key], right[key]
        a, b = (None if value is None or value == "" else str(value) for value in (a, b))
        if a is None or b is None:
            equal = a is b
        elif key[2] in {"first_date", "last_date"}:
            equal = a == b
        else:
            try:
                x, y = Decimal(a), Decimal(b)
                equal = (x.is_finite() and y.is_finite()
                         and abs(x - y) <= Decimal("0.000001") + abs(x) * Decimal("1e-10"))
            except InvalidOperation:
                equal = False
        if not equal:
            errors.append(f"Metric mismatch: {key}")
    if not left:
        errors.append("Empty expected metrics")
    if errors:
        raise ValueError("; ".join(errors[:12]))
    return len(left)
