"""Observed intensity profile from the same validated, time-weighted cycling stream."""
from __future__ import annotations

from bisect import bisect_right
import math
import re

from scripts import cycling_sections as sections

# Match mart_power_zones; measured 0 W belongs to Z1.
ZONE_RATIOS = (.56, .76, .91, 1.06, 1.21, 1.51)
SPRINT_RATIO = 1.5
SPRINT_MIN_SECONDS = 5


def profile(timeline, ftp, *, name='', effort_count=None):
    if (timeline.power_provenance != 'recorded' or not sections.positive(ftp)
            or timeline.span <= 0):
        return None
    seconds = timeline.total('power_s', 0, timeline.span)
    if seconds <= 0:
        return None
    zones = [0.] * 7
    thresholds = [ratio*ftp for ratio in ZONE_RATIOS]
    for i, (a, b) in enumerate(zip(timeline.times, timeline.times[1:])):
        if timeline.rates['power_s'][i]:
            zone = bisect_right(thresholds, timeline.rates['power_ws'][i])
            zones[zone] += b-a

    # Detect disjoint runs of trailing five-second average power. The stricter
    # sprint-candidate threshold is separate from the existing 105% effort rule.
    candidates, count, previous_end = [], 0, 0
    start = None
    for end in range(5, math.floor(timeline.span)+2):
        high = (end <= timeline.span
                and timeline.power_eligible(end-5, end)
                and timeline.total('power_s', end-5, end) >= 5-1e-6
                and timeline.total('power_ws', end-5, end) / 5 >= ftp*SPRINT_RATIO)
        if high and start is None:
            start = end
        elif not high and start is not None:
            if end-start >= SPRINT_MIN_SECONDS:
                left = max(start-5, previous_end)
                right = end-1
                # Require complete coverage of the whole interval, not just
                # coverage of individual overlapping search windows.
                if timeline.total('power_s', left, right) >= right-left-1e-6:
                    count += 1
                    previous_end = right
                    if len(candidates) < sections.MAX_EFFORTS:
                        w = timeline.window(left, right)
                        candidates.append({
                            'start_seconds': left, 'end_seconds': right,
                            'average_watts': w['average_watts'],
                            'average_hr_bpm': w['average_heartrate'],
                        })
            start = None
    if effort_count is None:
        _, effort_count = sections.effort_windows(timeline, ftp)
    coverage = seconds / timeline.span
    # A name can identify a recorded race; intensity never proves intent.
    if re.search(r'(?:^|[-: ])race(?:[: -]|$)', name, re.I):
        kind = 'race'
    elif coverage >= .98 and sum(zones[:2])/seconds >= .8:
        kind = 'low_intensity'
    elif coverage >= .98:
        kind = 'mixed_intensity'
    else:
        kind = 'unclassified'
    return {
        'ftp_watts': ftp, 'observed_seconds': seconds, 'zone_seconds': zones,
        'work_kj': timeline.total('power_ws', 0, timeline.span)/1000,
        'ride_type': kind, 'effort_count': effort_count,
        'sprint_count': count, 'sprint_candidates': candidates,
    }
