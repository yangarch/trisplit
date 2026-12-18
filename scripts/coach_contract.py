"""Pure, GPS-free handoff from the validated lakehouse to the coaching app."""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta

from coach_evidence import cycling_evidence

SPORTS = {"cycling", "running", "swimming"}
LAP_FIELDS = ("id", "name", "distance", "moving_time", "elapsed_time", "average_speed",
              "max_speed", "average_heartrate", "lap_index")


def finite(value):
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else None


def pool_length_m(value):
    length = finite(value) if not isinstance(value, bool) else None
    return length if length is not None and length > 0 else None


def power_unreliable(row: dict) -> bool:
    return bool(row.get("power_dropout")) or row.get("device_watts") is False


def local_time(raw: dict) -> str:
    # Strava-style local timestamps carry a misleading Z; preserve wall time.
    text = str(raw.get("start_date_local") or "")[:19]
    datetime.fromisoformat(text)
    return text


def summarize_streams(points: list[dict], elapsed: float) -> dict:
    """Time-weighted observed halves. Never bridge gaps >5s or impute 0W."""
    observed = 0.0
    sums = {f"{half}_{key}": [0.0, 0.0] for half in ("first", "second") for key in ("watts", "heartrate", "speed_ms")}
    for prev, cur in zip(points, points[1:]):
        start, end = finite(prev.get("time_offset_s")), finite(cur.get("time_offset_s"))
        if start is None or end is None or not 0 < end - start <= 5:
            continue
        observed += end - start
        for half, low, high in (("first", 0, elapsed / 2), ("second", elapsed / 2, elapsed)):
            dt = max(0, min(end, high) - max(start, low))
            for key in ("watts", "heartrate", "speed_ms"):
                v = finite(prev.get(key))
                # Speeds/HR during stops are not an effort comparison. 0W is real.
                if dt and v is not None and (key == "watts" or (prev.get("speed_ms") or 0) > 0.5):
                    pair = sums[f"{half}_{key}"]
                    pair[0] += v * dt
                    pair[1] += dt
    result = {"recorded_seconds": observed, "elapsed_seconds": elapsed,
              "time_coverage": min(1, observed / elapsed) if elapsed > 0 else None}
    for key, (total, duration) in sums.items():
        result[key] = total / duration if duration else None
        result[f"{key}_seconds"] = duration
    return result


def build_bundle(row: dict, raw: dict, history: list[dict], points: list[dict], *, run_id: str, exported_at: str,
                 swim_section_lookup=None, cycling_sections=None, cycling_history_sections=None) -> dict:
    """row/history are canonical non-duplicate Gold+Silver rows, not raw candidates."""
    sport = row["sport"]
    if sport not in SPORTS or int(raw["id"]) != int(row["activity_id"]):
        raise ValueError("Activity does not match canonical row")
    when = local_time(raw)
    activity = {
        "id": int(row["activity_id"]), "name": str(row.get("name") or sport), "sport": sport,
        "type": row["type"], "sport_type": row["type"],
        "distance": float(row["distance_km"]) * 1000,
        "moving_time": float(row["moving_time"]), "elapsed_time": float(row["elapsed_time"]),
        "average_speed": finite(row.get("average_speed")),
        "max_speed": finite(row.get("max_speed")),
        "average_heartrate": finite(row.get("average_heartrate")), "max_heartrate": finite(row.get("max_heartrate")),
        "start_date_local": when, "is_indoor": bool(row["is_indoor"]),
        "device_name": row.get("device_name"), "total_elevation_gain": finite(row.get("elev_m")),
    }
    earliest = (datetime.fromisoformat(when) - timedelta(days=84)).isoformat()
    recent = []
    for r in history:
        date = local_time(r["raw"])
        if r["sport"] not in SPORTS or not earliest <= date < when or r["activity_id"] == activity["id"]:
            continue
        recent.append({
            "id": int(r["activity_id"]), "sport": r["sport"], "date": date,
            "distance": float(r["distance_km"]) * 1000, "moving_time": float(r["moving_time"]),
            "average_speed": finite(r.get("average_speed")), "average_heartrate": finite(r.get("average_heartrate")),
            "is_indoor": bool(r["is_indoor"]), "swim_rest_included": bool(r.get("swim_rest_included")),
            **({"swim_measurement_status": r["swim_measurement_status"]}
               if r["sport"] == "swimming" and r.get("swim_measurement_status") else {}),
            "type": r["type"],
            "name": str(r.get("name") or r["sport"])[:500],
            "elapsed_time": finite(r.get("elapsed_time")),
            "device_name": r.get("device_name"),
            "np_computed": finite(r.get("np_computed"))
            if r["sport"] == "cycling" and r.get("device_watts") is True and not power_unreliable(r) else None,
            "pool_length_m": pool_length_m(r.get("pool_length_m")) if r["sport"] == "swimming" else None,
            "swim_session_type": r.get("swim_session_type") if r["sport"] == "swimming" else None,
        })
    recent.sort(key=lambda r: (r["date"], r["id"]), reverse=True)
    if len(recent) > 600:
        raise ValueError("Historical context exceeds contract limit")
    points = sorted(points, key=lambda p: p["point_idx"])
    streams = {}
    if sport == "swimming" and points:
        for output, key in (("time", "time_offset_s"), ("distance", "distance_m"),
                            ("velocity_smooth", "speed_ms"), ("heartrate", "heartrate")):
            values = [finite(p.get(key)) for p in points]
            if any(v is not None for v in values):
                streams[output] = values
    laps = [{k: lap[k] for k in LAP_FIELDS if k in lap} for lap in raw.get("laps", [])] if sport == "swimming" else []
    limitations = ["Training intent, symptoms, weather and recovery are not supplied.",
                   "History covers the preceding 84 days; volume windows use only the last 28 days, strictly before this activity."]
    if sport == "swimming":
        if row.get("swim_measurement_status") in ("unverified", "invalid"):
            limitations.append("Recorded swim measurement basis requires review; do not compare pace or infer active swim time.")
        limitations.append("Device type may be mislabeled. Pool setting is unknown if pool_length_m is null.")
        if not row.get("swim_session_type"):
            limitations.append("Lesson/free-swim is unconfirmed.")
        if len(laps) <= 1:
            limitations.append("Recorded rest laps unavailable; reconstruction requires complete monotonic streams.")
    if not points:
        limitations.append("No recorded stream points available.")
    if cycling_sections is not None:
        training = 'training' in cycling_sections
        history_by_id = {int(r['activity_id']): r for r in history}
        for recent_row in recent:
            original = history_by_id.get(recent_row['id'])
            src = ((original or {}).get('raw', {}).get('_intervals') or {}).get('source')
            if recent_row['sport'] == 'cycling' and isinstance(src, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', src):
                recent_row['collection_source'] = src
            if training and recent_row['sport'] == 'cycling' and original and not power_unreliable(original):
                # Daily load comparisons use the same explicit FTP basis.
                prior_ftp = finite(original.get('ftp_watts'))
                current_ftp = finite(row.get('ftp_watts'))
                if current_ftp and prior_ftp == current_ftp and original.get('device_watts') is True:
                    for field in ('tss', 'intensity_factor'):
                        v = finite(original.get(field))
                        if v is not None and v >= 0:
                            recent_row[field] = v
                    same_day = recent_row['date'][:10] == when[:10]
                    if same_day and cycling_history_sections is not None:
                        previous_sections = cycling_history_sections.get(recent_row['id'], {})
                        peak = next((p for p in previous_sections.get('sections', [])
                                     if p['id'] == 'peak-1200s'), None)
                        if peak and peak['average_watts'] is not None and previous_sections.get('context', {}).get('power_provenance') == 'recorded':
                            recent_row['peak_20m_watts'] = peak['average_watts']
                            ref = next((p for p in previous_sections.get('power_references', [])
                                        if p['current_id'] == 'peak-1200s'), None)
                            if ref and ref['record']['average_watts'] is not None:
                                recent_row['prior_best_20m_watts'] = ref['record']['average_watts']


    bad_power = power_unreliable(row)
    if sport == "cycling" and bad_power:
        limitations.append("Power dropout flagged or power is estimated; power-derived metrics and half-power comparisons withheld.")
    summary = summarize_streams(points, activity["elapsed_time"])
    if bad_power:
        for key in list(summary):
            if "watts" in key:
                summary[key] = None
    bundle = {
        "schema_version": 1, "activity": activity,
        "history_days": 84,
        "metrics": {**{k: None if bad_power and k != "ftp_watts" else finite(row.get(k))
                       for k in ("np_computed", "intensity_factor", "tss", "ftp_watts")},
                    "ftp_date": str(row["ftp_date"]) if row.get("ftp_date") else None,
                    "swim_rest_included": bool(row.get("swim_rest_included")),
                    **({"swim_measurement_status": row["swim_measurement_status"]}
                       if sport == "swimming" and row.get("swim_measurement_status") else {}),
                    "pool_length_m": pool_length_m(row.get("pool_length_m")) if sport == "swimming" else None,
                    "swim_session_type": row.get("swim_session_type") if sport == "swimming" else None},
        "laps": laps, "streams": streams, "recent": recent,
        "stream_summary": summary,
        "provenance": {"pipeline_run": run_id, "exported_at": exported_at,
                       "quality_checked": True, "source": "trisplit-gold", "limitations": limitations},
    }
    if sport == "cycling" and row.get("device_watts") is True and not bad_power:
        bundle["cycling"] = cycling_evidence(points, activity["elapsed_time"], finite(row.get("ftp_watts")))
    if sport == 'swimming' and swim_section_lookup is not None:
        from swim_section_history import build_sections
        # Use only rows that survived the same strict historical contract filter.
        ids = {r['id'] for r in recent}
        sections = build_sections(row, [r for r in history if int(r['activity_id']) in ids], swim_section_lookup)
        if sections is not None:
            bundle['swim_sections'] = sections
    if sport == 'cycling' and cycling_sections is not None:
        bundle['cycling_sections'] = cycling_sections
    return bundle
