#!/usr/bin/env python3
"""Local stroke/distance candidates and HR evidence. No PB or workout-intent claims."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import swim_fit

VERSION = 1
STROKES = {'freestyle', 'backstroke', 'breaststroke', 'butterfly'}
TARGETS = (25, 50)
BOUNDARY_TOLERANCE_S = 1.0
HR_MIN_COVERAGE = 0.9
PEER_MIN_COUNT = 4
SHORT_MEDIAN_RATIO = 0.5
REPETITION_MAX_GAP_S = 300


def numeric(row, key):
    return swim_fit.number(row.get(key))


def usable_time(row):
    start, elapsed, timer = (numeric(row, k) for k in ('start_offset_s', 'elapsed_s', 'timer_s'))
    return (start is not None and start >= 0 and elapsed is not None and elapsed > 0
            and timer is not None and timer > 0)


def hr_summary(records, start, elapsed):
    result = swim_fit.heart_rate(records, start, elapsed)
    result['usable_for_comparison'] = (result['coverage_ratio'] is not None
                                       and result['coverage_ratio'] >= HR_MIN_COVERAGE)
    return result


def contiguous(left, right):
    a, b = left.get('message_index'), right.get('message_index')
    return (a is not None and b == a + 1 and usable_time(left) and usable_time(right)
            and abs(right['start_offset_s'] - left['end_offset_s']) < BOUNDARY_TOLERANCE_S)


def summarize(parsed):
    if parsed.get('parser_version') != swim_fit.VERSION:
        raise swim_fit.SwimFitError('Reprocess FIT with the current parser before building section evidence')
    lengths, laps, records = (parsed.get(key, []) for key in ('lengths', 'laps', 'records'))
    counts = Counter(l.get('message_index') for l in lengths)
    lap_counts = Counter(l.get('message_index') for l in laps)
    lap_by_id = {l['message_index']: l for l in laps if l.get('message_index') is not None
                 and lap_counts[l['message_index']] == 1}
    flags_by_index, peer_checks = {}, {}
    baselines = defaultdict(list)
    for length in lengths:
        idx = length.get('message_index')
        if (length.get('length_type') == 'active' and length.get('swim_stroke') in STROKES
                and numeric(length, 'distance_m') in TARGETS and usable_time(length)
                and idx is not None and counts[idx] == 1):
            baselines[(length['swim_stroke'], length['distance_m'])].append(length['timer_s'])
    for length in lengths:
        key = (length.get('swim_stroke'), length.get('distance_m'))
        peers = baselines.get(key, [])
        if usable_time(length) and peers:
            reference = median(peers)
            peer_checks[length.get('message_index')] = {'length_index': length.get('message_index'),
                'peer_count': len(peers), 'median_timer_s': reference,
                'timer_to_median_ratio': length['timer_s'] / reference,
                'check_available': len(peers) >= PEER_MIN_COUNT}
            if len(peers) >= PEER_MIN_COUNT and length['timer_s'] < reference * SHORT_MEDIAN_RATIO:
                flags_by_index[length.get('message_index')] = ['short_relative_to_session_peers']

    candidates, excluded = [], []
    active = []
    for length in lengths:
        if length.get('length_type') != 'active':
            continue
        idx = length.get('message_index')
        reasons = []
        if idx is None or counts[idx] != 1:
            reasons.append('invalid_length_index')
        if not usable_time(length):
            reasons.append('invalid_timing')
        if length.get('swim_stroke') not in STROKES:
            reasons.append('unknown_or_mixed_stroke')
        if numeric(length, 'distance_m') not in TARGETS:
            reasons.append('unsupported_or_missing_distance')
        if reasons:
            excluded.append({'length_index': idx, 'reasons': reasons})
        else:
            active.append(length)

    def candidate(parts):
        first, last = parts[0], parts[-1]
        distance = sum(p['distance_m'] for p in parts)
        parents = {p.get('parent_lap_index') for p in parts}
        lap = lap_by_id.get(first.get('parent_lap_index')) if len(parents) == 1 else None
        flags = set()
        for part in parts:
            flags.update(f for f in part.get('quality_flags', []) if f != 'subsecond_boundary_overlap')
            flags.update(flags_by_index.get(part['message_index'], []))
        if lap is not None:
            linked = [p for p in lengths if p.get('parent_lap_index') == lap['message_index']]
            if (linked and len(linked) == lap.get('num_lengths')
                    and all(numeric(p, 'distance_m') is not None and p['distance_m'] > 0 for p in linked)
                    and numeric(lap, 'distance_m') is not None
                    and abs(sum(p['distance_m'] for p in linked) - lap['distance_m']) > 0.001):
                flags.add('lap_length_distance_disagreement')
            if lap.get('swim_stroke') in STROKES and lap['swim_stroke'] != first['swim_stroke']:
                flags.add('lap_stroke_disagreement')
        whole_lap = (lap is not None and lap.get('num_lengths') == len(parts)
                     and lap.get('first_length_index') == first['message_index'])
        if whole_lap:
            flags.update(lap.get('quality_flags', []))
            if lap.get('swim_stroke') != first['swim_stroke']:
                flags.add('lap_stroke_disagreement')
            if not usable_time(lap):
                flags.add('native_lap_timing_unavailable')
        native = (lap is not None and lap.get('num_lengths') == len(parts)
                  and lap.get('first_length_index') == first['message_index']
                  and numeric(lap, 'distance_m') == distance
                  and lap.get('swim_stroke') == first['swim_stroke'] and usable_time(lap))
        start = first['start_offset_s']
        elapsed = last['end_offset_s'] - start
        timer = sum(p['timer_s'] for p in parts)
        basis = 'length_timer_sum' if len(parts) > 1 else 'length_timer'
        if native:
            flags.update(lap.get('quality_flags', []))
            # Native Lap timing is only usable if it describes the same physical window.
            if (abs(lap['start_offset_s'] - start) < BOUNDARY_TOLERANCE_S
                    and abs(lap['end_offset_s'] - last['end_offset_s']) < BOUNDARY_TOLERANCE_S
                    and abs(lap['timer_s'] - timer) < BOUNDARY_TOLERANCE_S):
                start, elapsed, timer = (lap[k] for k in ('start_offset_s', 'elapsed_s', 'timer_s'))
                basis = 'native_lap_timer'
            else:
                native = False
                flags.add('lap_length_timing_disagreement')
        if abs(timer - elapsed) >= BOUNDARY_TOLERANCE_S:
            flags.add('timer_elapsed_difference')
        ids = [p['message_index'] for p in parts]
        cid = 'lengths-' + '-'.join(map(str, ids)) + f'-{int(distance)}m'
        row = {'id': cid, 'swim_stroke': first['swim_stroke'], 'distance_m': distance,
               'length_indices': ids, 'parent_lap_index': next(iter(parents)) if len(parents) == 1 else None,
               'native_lap': native, 'timing_basis': basis, 'start_offset_s': start,
               'end_offset_s': start + elapsed, 'elapsed_s': elapsed, 'timer_s': timer,
               'stroke_count': sum(p['total_strokes'] for p in parts) if all(p.get('total_strokes') is not None for p in parts) else None,
               'distance_origins': sorted({p.get('distance_origin', 'unavailable') for p in parts}),
               'peer_checks': [peer_checks[p['message_index']] for p in parts if p['message_index'] in peer_checks],
               'review_reasons': sorted(flags), 'status': 'review' if flags else 'candidate',
               'heart_rate': hr_summary(records, start, elapsed)}
        candidates.append(row)

    active.sort(key=lambda l: (l['start_offset_s'], l['message_index']))
    all_by_index = {l['message_index']: l for l in lengths if l.get('message_index') is not None
                    and counts[l['message_index']] == 1}
    for length in active:
        candidate([length])
        if length['distance_m'] == 25:
            following = all_by_index.get(length['message_index'] + 1)
            if (following is not None and following.get('length_type') == 'active'
                    and following.get('swim_stroke') == length['swim_stroke']
                    and numeric(following, 'distance_m') == 25 and contiguous(length, following)
                    and length.get('parent_lap_index') is not None
                    and length.get('parent_lap_index') == following.get('parent_lap_index')):
                candidate([length, following])

    candidates.sort(key=lambda c: (c['start_offset_s'], c['distance_m'], c['id']))
    grouped = defaultdict(list)
    for row in candidates:
        grouped[(row['swim_stroke'], row['distance_m'])].append(row)
    groups = []
    for (style, distance), rows in sorted(grouped.items()):
        ranked = sorted(rows, key=lambda c: (c['timer_s'], c['start_offset_s'], c['id']))
        eligible = [c for c in ranked if c['status'] == 'candidate']
        groups.append({'swim_stroke': style, 'distance_m': distance, 'candidate_count': len(rows),
                       'review_count': sum(c['status'] == 'review' for c in rows),
                       'fastest_observed_id': ranked[0]['id'],
                       'fastest_unflagged_id': eligible[0]['id'] if eligible else None})

    # Only complete native laps count as recorded repetitions; rolling windows overlap.
    native_by_lap = {c['parent_lap_index']: c for c in candidates if c['native_lap'] and c['status'] == 'candidate'}
    blocks, current = [], []
    def finish():
        if len(current) >= 2:
            blocks.append({'swim_stroke': current[0]['swim_stroke'], 'distance_m': current[0]['distance_m'],
                           'candidate_ids': [c['id'] for c in current], 'count': len(current),
                           'timer_s_series': [c['timer_s'] for c in current],
                           'gap_s_series': [max(0, b['start_offset_s'] - a['end_offset_s']) for a, b in zip(current, current[1:])],
                           'first_last_timer_delta_s': current[-1]['timer_s'] - current[0]['timer_s']})
    ordered_laps = sorted(laps, key=lambda l: (numeric(l, 'start_offset_s') is None, numeric(l, 'start_offset_s') or 0))
    for lap in ordered_laps:
        if numeric(lap, 'distance_m') in (None, 0):
            continue  # Gap is activity-unknown, not automatically a rest.
        row = native_by_lap.get(lap.get('message_index'))
        if row is None:
            finish()
            current = []
            continue
        gap = row['start_offset_s'] - current[-1]['end_offset_s'] if current else None
        if current and ((row['swim_stroke'], row['distance_m']) != (current[-1]['swim_stroke'], current[-1]['distance_m'])
                        or gap < 0 or gap > REPETITION_MAX_GAP_S):
            finish()
            current = []
        current.append(row)
    finish()

    unmeasured = []
    source_rows, kind = (lengths, 'length') if lengths else (laps, 'lap')
    for row in source_rows:
        if numeric(row, 'distance_m') not in (None, 0):
            continue
        start, elapsed = numeric(row, 'start_offset_s'), numeric(row, 'elapsed_s')
        if start is None or start < 0 or elapsed is None or elapsed <= 0:
            continue
        unmeasured.append({'source_kind': kind, 'source_index': row.get('message_index'),
                           'distance_m': row.get('distance_m'), 'physical_activity': 'unknown',
                           'start_offset_s': start, 'elapsed_s': elapsed, 'end_offset_s': start + elapsed,
                           'quality_flags': list(row.get('quality_flags', [])),
                           'heart_rate': hr_summary(records, start, elapsed)})
    return {'version': VERSION, 'stroke_source': 'device_classification',
            'measurement_context': {'pool_length_m': parsed.get('session', {}).get('pool_length_m'),
                                    'start_utc': parsed.get('session', {}).get('start_utc'),
                                    'parser_version': parsed['parser_version'], 'time_origin': 'fit_session'},
            'candidates': candidates, 'stroke_distance_groups': groups, 'recorded_repetition_blocks': blocks,
            'distance_unmeasured': unmeasured, 'excluded_lengths': excluded,
            'availability': 'available' if lengths else 'missing_length_metadata',
            'policy': {'boundary_tolerance_s': BOUNDARY_TOLERANCE_S, 'hr_min_coverage': HR_MIN_COVERAGE,
                       'short_peer_min_count': PEER_MIN_COUNT, 'short_median_ratio': SHORT_MEDIAN_RATIO,
                       'repetition_max_gap_s': REPETITION_MAX_GAP_S}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fit', type=Path)
    parser.add_argument('--out', type=Path, help='Private JSON output (new file only); otherwise stdout')
    args = parser.parse_args(argv)
    try:
        parsed = swim_fit.parse_fit(args.fit)
        result = {'source': parsed['source'], 'section_evidence': summarize(parsed)}
        output = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + '\n'
        if args.out:
            fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as handle:
                handle.write(output)
        else:
            print(output, end='')
    except (OSError, swim_fit.SwimFitError) as exc:
        parser.exit(2, f'{exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
