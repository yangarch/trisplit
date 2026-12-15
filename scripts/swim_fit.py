#!/usr/bin/env python3
"""Local swimming FIT inspection. No collection, model calls or notifications.

Binary decoding is optional; normalize_messages accepts synthetic decoded data.
Only allowlisted fields reach the result (no GPS, serial numbers or raw paths).
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path


VERSION = 1
HR_METHOD = 'previous_sample_time_weighted_gap5s_v1'
STROKES = {'freestyle', 'backstroke', 'breaststroke', 'butterfly', 'drill', 'mixed'}
FIELDS = {
    'session': {'start_time', 'sport', 'sub_sport', 'pool_length', 'pool_length_unit',
                'total_elapsed_time', 'total_timer_time'},
    'length': {'message_index', 'start_time', 'total_elapsed_time', 'total_timer_time',
               'length_type', 'swim_stroke', 'total_strokes', 'total_distance'},
    'lap': {'message_index', 'start_time', 'total_elapsed_time', 'total_timer_time',
            'first_length_index', 'num_lengths', 'total_distance', 'swim_stroke',
            'avg_heart_rate', 'max_heart_rate'},
    'record': {'timestamp', 'heart_rate'},
}


class SwimFitError(ValueError):
    """Unsupported or invalid input; callers may retain existing activity analysis."""


def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def index(value):
    value = number(value)
    return int(value) if value is not None and value >= 0 and value.is_integer() else None


def utc(value):
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def offset(value, start):
    dt = utc(value)
    return (dt - start).total_seconds() if dt is not None and start is not None else None


def stroke(value):
    return value if isinstance(value, str) and value in STROKES else 'unknown'


def valid_hr(value):
    value = number(value)
    return value if value is not None and value > 0 else None


def heart_rate(records, start, elapsed):
    """Half-open window; keep invalid HR anchors so missing values break coverage."""
    result = {'method': HR_METHOD, 'average_bpm': None, 'max_bpm': None,
              'covered_s': 0.0, 'coverage_ratio': None}
    if start is None or elapsed is None or elapsed <= 0:
        return result
    end = start + elapsed
    grouped = defaultdict(list)
    for row in records:
        t = number(row.get('time_offset_s'))
        if t is not None:
            grouped[t].append(valid_hr(row.get('heartrate_bpm')))
    # Conflicting duplicates must not produce overlapping or order-dependent coverage.
    points = [(t, values[0] if len(set(values)) == 1 else None)
              for t, values in sorted(grouped.items())]
    maxima = [hr for t, hr in points if start <= t < end and hr is not None]
    result['max_bpm'] = max(maxima) if maxima else None
    weighted = covered = 0.0
    for (t, hr), (following, _) in zip(points, points[1:]):
        if hr is None or following - t > 5:
            continue
        duration = max(0.0, min(end, following) - max(start, t))
        covered += duration
        weighted += duration * hr
    result.update(covered_s=min(covered, elapsed), coverage_ratio=min(1.0, covered / elapsed),
                  average_bpm=weighted / covered if covered else None)
    return result


def segment(raw, session_start):
    start = offset(raw.get('start_time'), session_start)
    elapsed, timer = number(raw.get('total_elapsed_time')), number(raw.get('total_timer_time'))
    distance = number(raw.get('total_distance'))
    flags = []
    if start is None or start < 0:
        flags.append('invalid_or_missing_start')
    if elapsed is None or elapsed <= 0:
        flags.append('invalid_or_missing_elapsed')
    if timer is None:
        flags.append('missing_timer')
    elif timer < 0 or (elapsed is not None and timer > elapsed):
        flags.append('invalid_timer')
    if raw.get('total_distance') is not None and (distance is None or distance < 0):
        flags.append('invalid_distance')
    if index(raw.get('message_index')) is None:
        flags.append('missing_message_index')
    if stroke(raw.get('swim_stroke')) == 'unknown':
        flags.append('unknown_stroke')
    return {'message_index': index(raw.get('message_index')), 'start_offset_s': start,
            'end_offset_s': start + elapsed if start is not None and elapsed is not None and elapsed > 0 else None,
            'elapsed_s': elapsed, 'timer_s': timer, 'distance_m': distance,
            'distance_origin': 'source' if distance is not None else 'unavailable',
            'swim_stroke': stroke(raw.get('swim_stroke')),
            'source_swim_stroke': raw.get('swim_stroke'), 'quality_flags': flags}


def normalize_messages(data):
    """Normalize one session, preserving missing fields and source classifications."""
    session = data.get('session')
    if not isinstance(session, dict):
        raise SwimFitError('Exactly one session is required')
    if session.get('sport') not in (None, 'swimming'):
        raise SwimFitError('Only swimming sessions are supported')
    start = utc(session.get('start_time'))
    pool = number(session.get('pool_length'))
    if pool is not None and pool <= 0:
        pool = None
    flags = []
    if start is None:
        flags.append('missing_session_start')
    if pool is None:
        flags.append('missing_pool_length')
    records = [{'time_offset_s': offset(r.get('timestamp'), start),
                'heartrate_bpm': valid_hr(r.get('heart_rate'))}
               for r in data.get('records', [])]
    records.sort(key=lambda r: (r['time_offset_s'] is None, r['time_offset_s'] or 0))
    times = [r['time_offset_s'] for r in records if r['time_offset_s'] is not None]
    if len(set(times)) != len(times):
        flags.append('duplicate_record_timestamp')
    if any(r['time_offset_s'] is None for r in records):
        flags.append('missing_record_timestamp')
    lengths, laps = [], []
    for raw in data.get('lengths', []):
        length = segment(raw, start)
        kind = raw.get('length_type')
        length.update(length_type=kind if kind in ('active', 'idle') else 'unknown',
                      source_length_type=kind, total_strokes=number(raw.get('total_strokes')),
                      parent_lap_index=None, physical_activity='unknown')
        # Explicit zero or invalid source values must never be replaced with pool length.
        if raw.get('total_distance') is None and length['length_type'] == 'active' and pool is not None:
            length.update(distance_m=pool, distance_origin='pool_length_inferred')
        lengths.append(length)
    for raw in data.get('laps', []):
        lap = segment(raw, start)
        lap.update(first_length_index=index(raw.get('first_length_index')),
                   num_lengths=index(raw.get('num_lengths')),
                   native_average_hr_bpm=valid_hr(raw.get('avg_heart_rate')),
                   native_max_hr_bpm=valid_hr(raw.get('max_heart_rate')))
        laps.append(lap)
    length_counts = Counter(l['message_index'] for l in lengths if l['message_index'] is not None)
    lap_counts = Counter(l['message_index'] for l in laps if l['message_index'] is not None)
    for lap in laps:
        first, count = lap['first_length_index'], lap['num_lengths']
        if first is None or count is None:
            lap['quality_flags'].append('missing_length_linkage')
        else:
            # Avoid constructing a huge range for malformed metadata.
            contained = [l for l in lengths if l['message_index'] is not None
                         and first <= l['message_index'] < first + count]
            if len(contained) != count or any(length_counts[l['message_index']] != 1 for l in contained):
                lap['quality_flags'].append('broken_length_linkage')
        if lap_counts[lap['message_index']] > 1:
            lap['quality_flags'].append('duplicate_lap_index')
    for length in lengths:
        idx = length['message_index']
        parents = [lap for lap in laps if idx is not None and lap['first_length_index'] is not None
                   and lap['num_lengths'] is not None
                   and lap['first_length_index'] <= idx < lap['first_length_index'] + lap['num_lengths']]
        if idx is not None and length_counts[idx] > 1:
            length['quality_flags'].append('duplicate_length_index')
        if len(parents) == 1 and not any(f in parents[0]['quality_flags'] for f in
                                        ('broken_length_linkage', 'duplicate_lap_index', 'missing_message_index')):
            length['parent_lap_index'] = parents[0]['message_index']
        else:
            length['quality_flags'].append('ambiguous_parent_lap' if parents else 'missing_parent_lap')
    ordered = sorted((l for l in lengths if l['start_offset_s'] is not None), key=lambda l: l['start_offset_s'])
    for i, length in enumerate(ordered):
        for previous in ordered[:i]:
            if previous['end_offset_s'] is not None and previous['end_offset_s'] > length['start_offset_s']:
                overlap = previous['end_offset_s'] - length['start_offset_s']
                # FIT start_time has one-second resolution while duration retains milliseconds.
                flag = 'subsecond_boundary_overlap' if overlap < 1 else 'overlapping_lengths'
                for row in (previous, length):
                    row['max_boundary_overlap_s'] = max(row.get('max_boundary_overlap_s', 0), overlap)
                    if flag not in row['quality_flags']:
                        row['quality_flags'].append(flag)
    for row in lengths + laps:
        row['heart_rate'] = heart_rate(records, row['start_offset_s'], row['elapsed_s'])
    if not lengths:
        flags.append('missing_length_metadata')
    return {'schema_version': VERSION, 'parser_version': VERSION,
            'session': {'start_utc': start.isoformat() if start else None,
                        'pool_length_m': pool, 'source_pool_length_unit': session.get('pool_length_unit'),
                        'sport': session.get('sport'), 'sub_sport': session.get('sub_sport'),
                        'elapsed_s': number(session.get('total_elapsed_time')),
                        'timer_s': number(session.get('total_timer_time'))},
            'lengths': lengths, 'laps': laps, 'records': records,
            'distance_unmeasured_lengths': [i for i, l in enumerate(lengths)
                                           if l['distance_m'] is None or l['distance_m'] == 0],
            'quality_flags': flags}


def decode_fit(content):
    """Decode a complete CRC-checked file, retaining only allowed swimming fields."""
    if len(content) < 12 or content[8:12] != b'.FIT':
        raise SwimFitError('Not an uncompressed FIT file')
    try:
        from fitparse import FitFile, FitParseError
    except ImportError as exc:
        raise SwimFitError('Install the optional decoder: pip install -r requirements-fit.txt') from exc
    decoded = {'sessions': [], 'lengths': [], 'laps': [], 'records': []}
    targets = {'session': 'sessions', 'length': 'lengths', 'lap': 'laps', 'record': 'records'}
    try:
        with FitFile(io.BytesIO(content), check_crc=True) as fit:
            for message in fit.get_messages():
                if message.name in FIELDS:
                    values = message.get_values()
                    decoded[targets[message.name]].append({k: values[k] for k in FIELDS[message.name] if k in values})
    except FitParseError as exc:
        raise SwimFitError('Invalid FIT structure or CRC') from exc
    if len(decoded['sessions']) != 1:
        raise SwimFitError('Exactly one FIT session is supported; multi-session files require separate handling')
    decoded['session'] = decoded.pop('sessions')[0]
    return decoded


def parse_fit(path):
    content = Path(path).read_bytes()
    result = normalize_messages(decode_fit(content))
    result['source'] = {'format': 'fit', 'sha256': hashlib.sha256(content).hexdigest(), 'decoder': 'fitparse'}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('fit', type=Path)
    parser.add_argument('--out', type=Path, help='Private JSON output; defaults to stdout. Existing output is not overwritten.')
    args = parser.parse_args(argv)
    try:
        result = parse_fit(args.fit)
        output = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + '\n'
        if args.out:
            # Exclusive creation prevents overwriting either original files or prior evidence.
            import os
            fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as handle:
                handle.write(output)
        else:
            print(output, end='')
    except (OSError, SwimFitError) as exc:
        parser.exit(2, f'{exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
