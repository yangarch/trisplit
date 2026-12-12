"""Bounded power summaries computed locally, without exporting raw streams."""
from __future__ import annotations

import math


def cycling_evidence(points: list[dict], elapsed: float, ftp: float | None) -> dict:
    """Thirty-second bins preserve gaps and measured zero power.

    Sustained blocks are observations above 80% of the configured FTP anchor.
    They are not inferred workout targets or proof of interval completion.
    """
    resolution = 30
    bins = [dict(watts_sum=0.0, watts_seconds=0.0, hr_sum=0.0, hr_seconds=0.0)
            for _ in range(math.ceil(elapsed / resolution))]
    for prev, cur in zip(points, points[1:]):
        start, end = prev.get("time_offset_s"), cur.get("time_offset_s")
        watts, hr = prev.get("watts"), prev.get("heartrate")
        if not all(isinstance(t, (int, float)) and math.isfinite(t) for t in (start, end)):
            continue
        if not 0 < end - start <= 5:
            continue
        start, end = max(0, start), min(elapsed, end)
        while start < end:
            index = int(start // resolution)
            stop = min(end, (index + 1) * resolution)
            dt = stop - start
            bucket = bins[index]
            if isinstance(watts, (int, float)) and math.isfinite(watts) and watts >= 0:
                bucket["watts_sum"] += watts * dt
                bucket["watts_seconds"] += dt
            if isinstance(hr, (int, float)) and math.isfinite(hr) and hr > 0:
                bucket["hr_sum"] += hr * dt
                bucket["hr_seconds"] += dt
            start = stop

    def window(first: int, stop: int) -> dict:
        part = bins[first:stop]
        watts_seconds = sum(b["watts_seconds"] for b in part)
        hr_seconds = sum(b["hr_seconds"] for b in part)
        duration = min(elapsed, stop * resolution) - first * resolution
        return {
            "start_seconds": first * resolution,
            "end_seconds": min(elapsed, stop * resolution),
            "power_seconds": watts_seconds,
            "power_coverage": watts_seconds / duration if duration else 0,
            "average_watts": sum(b["watts_sum"] for b in part) / watts_seconds if watts_seconds else None,
            "heartrate_seconds": hr_seconds,
            "average_heartrate": sum(b["hr_sum"] for b in part) / hr_seconds if hr_seconds else None,
        }

    threshold = ftp * 0.8 if ftp and ftp > 0 else None
    blocks = []
    first = None
    for index in range(len(bins) + 1):
        bucket = bins[index] if index < len(bins) else None
        qualifies = (bucket is not None and threshold is not None
                     and bucket["watts_seconds"] >= resolution * 0.8
                     and bucket["watts_sum"] / bucket["watts_seconds"] >= threshold)
        if qualifies and first is None:
            first = index
        if not qualifies and first is not None:
            if (index - first) * resolution >= 180:
                blocks.append(window(first, index))
            first = None
    # Preserve the longest observed blocks and then present them chronologically.
    blocks = sorted(sorted(blocks, key=lambda b: b["power_seconds"], reverse=True)[:32],
                    key=lambda b: b["start_seconds"])
    width = max(10, math.ceil(len(bins) / 12))
    return {
        "resolution_seconds": resolution,
        "block_threshold_watts": threshold,
        "sustained_blocks": blocks,
        "time_windows": [window(i, min(len(bins), i + width)) for i in range(0, len(bins), width)],
    }
