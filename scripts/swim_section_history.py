"""Verified local caches -> bounded, GPS-free section comparisons for the coach."""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import swim_fit, swim_sections
from ingest.intervals import swim_files

VERSION = 1
REVIEW_REASONS = {'short_relative_to_session_peers', 'overlapping_lengths', 'missing_parent_lap',
                  'ambiguous_parent_lap', 'duplicate_length_index', 'duplicate_lap_index',
                  'broken_length_linkage', 'missing_length_linkage', 'invalid_timer', 'missing_timer',
                  'lap_length_distance_disagreement', 'lap_stroke_disagreement',
                  'native_lap_timing_unavailable', 'lap_length_timing_disagreement',
                  'timer_elapsed_difference', 'measurement_review_required'}
BASES = {'length_timer', 'length_timer_sum', 'native_lap_timer'}
DISTANCE_BASES = {'source': 'source', 'pool_length_inferred': 'pool_length_inferred'}


def wall(row):
    text = str(row['raw'].get('start_date_local') or '')[:19]
    if len(text) != 19:
        raise ValueError('Missing local time')
    return datetime.fromisoformat(text)


def context(row):
    source = (row.get('raw', {}).get('_intervals') or {}).get('source')
    device = row.get('device_name')
    pool = swim_fit.number(row.get('pool_length_m'))
    status = row.get('swim_measurement_status')
    session = row.get('swim_session_type')
    if (row.get('sport') != 'swimming' or not isinstance(source, str)
            or re.fullmatch(r'[A-Za-z0-9_-]{1,64}', source) is None
            or not isinstance(device, str) or not device.strip() or len(device) > 500
            or pool is None or pool <= 0 or status not in ('rest_separated', 'rest_included')
            or not isinstance(row.get('swim_rest_included'), bool)
            or session not in (None, 'lesson', 'free_swim')):
        return None
    return {'pool_length_m': pool, 'device_name': device, 'collection_source': source,
            'measurement_status': status, 'rest_included': row['swim_rest_included'],
            'session_type': session}


class SectionCache:
    """One export snapshot; cache/hash each canonical activity at most once."""
    def __init__(self, base, state):
        self.base, self.state, self.memo = Path(base), state, {}

    def get(self, row):
        aid = int(row['activity_id'])
        if aid in self.memo:
            return self.memo[aid]
        self.memo[aid] = None
        try:
            source_id = (row['raw'].get('_intervals') or {}).get('id')
            if (not isinstance(source_id, str) or not re.fullmatch(r'i[0-9]+', source_id)
                    or 10**12 + int(source_id[1:]) != aid):
                return None
            entry = self.state.get('swim_fit_files', {}).get(source_id, {})
            if (entry.get('status') != 'ready' or entry.get('parser_version') != swim_fit.VERSION
                    or entry.get('evidence_version') != swim_sections.VERSION):
                return None
            original, sidecar = swim_files.paths(self.base, {'id': source_id, 'start_date_local': wall(row).isoformat()})
            if (entry.get('original_stamp') != swim_files.stamp(original)
                    or entry.get('sidecar_stamp') != swim_files.stamp(sidecar)):
                return None
            data = json.loads(sidecar.read_text())
            digest = hashlib.sha256(original.read_bytes()).hexdigest()
            if (data.get('activity_id') != aid or data.get('intervals_id') != source_id
                    or data.get('parser_version') != swim_fit.VERSION
                    or data.get('source', {}).get('sha256') != digest or entry.get('source_sha256') != digest
                    or entry.get('original_stamp') != swim_files.stamp(original)
                    or entry.get('sidecar_stamp') != swim_files.stamp(sidecar)):
                return None
            evidence = data['section_evidence']
            if any(not isinstance(evidence.get(k), list) or any(not isinstance(r, dict) for r in evidence[k])
                   for k in ('candidates', 'recorded_repetition_blocks', 'distance_unmeasured')):
                return None
            clock = evidence['measurement_context']
            utc_start, api_start = swim_fit.utc(clock.get('start_utc')), swim_fit.utc(row['raw'].get('start_date'))
            if (evidence.get('version') != swim_sections.VERSION or clock.get('parser_version') != swim_fit.VERSION
                    or clock.get('pool_length_m') != row.get('pool_length_m')
                    or clock.get('time_origin') != 'fit_session' or utc_start is None or api_start is None
                    or abs((utc_start - api_start).total_seconds()) > 2):
                return None
            self.memo[aid] = evidence
        except (OSError, ValueError, KeyError, TypeError, AttributeError, swim_files.SwimFileError):
            pass  # Missing/stale optional evidence retains the original activity analysis.
        return self.memo[aid]


def hr_fields(row):
    hr = row.get('heart_rate') or {}
    if not isinstance(hr, dict):
        hr = {}
    coverage = swim_fit.number(hr.get('coverage_ratio'))
    coverage = coverage if coverage is not None and 0 <= coverage <= 1 else 0
    usable = coverage >= 0.9
    return {'average_hr_bpm': swim_fit.valid_hr(hr.get('average_bpm')) if usable else None,
            'max_hr_bpm': swim_fit.valid_hr(hr.get('max_bpm')) if usable else None, 'hr_coverage': coverage}


def window(row, elapsed):
    start, end = swim_fit.number(row.get('start_offset_s')), swim_fit.number(row.get('end_offset_s'))
    return start is not None and end is not None and 0 <= start < end <= elapsed + 2


def project_candidates(evidence, elapsed):
    result = {}
    for row in evidence.get('candidates', []):
        cid = row.get('id')
        timer = swim_fit.number(row.get('timer_s'))
        origins = row.get('distance_origins', [])
        if not isinstance(origins, list) or any(not isinstance(o, str) for o in origins):
            continue
        origins = set(origins)
        if (not isinstance(cid, str) or len(cid) > 80
                or not re.fullmatch(r'lengths-[0-9]+(?:-[0-9]+)?-(?:25|50)m', cid)
                or row.get('swim_stroke') not in swim_sections.STROKES
                or row.get('distance_m') not in (25, 50) or row.get('timing_basis') not in BASES
                or timer is None or not 0 < timer <= elapsed + 2 or not window(row, elapsed)
                or not origins or not origins.issubset(DISTANCE_BASES)
                or row.get('status') not in ('candidate', 'review')):
            continue
        reasons = row.get('review_reasons') or []
        if not isinstance(reasons, list):
            continue
        reasons = sorted({r if isinstance(r, str) and r in REVIEW_REASONS else 'measurement_review_required' for r in reasons})
        if row['status'] == 'review' and not reasons:
            reasons = ['measurement_review_required']
        start, end = swim_fit.number(row['start_offset_s']), swim_fit.number(row['end_offset_s'])
        if abs(timer - (end - start)) >= 1 and not reasons:
            reasons = ['timer_elapsed_difference']
        record = {'id': cid, 'swim_stroke': row['swim_stroke'], 'distance_m': row['distance_m'],
                  'timing_basis': row['timing_basis'],
                  'distance_basis': next(iter(origins)) if len(origins) == 1 else 'source_and_pool_length',
                  'start_seconds': start, 'end_seconds': end,
                  'timer_seconds': timer, **hr_fields(row)}
        if cid in result:
            return {}  # Ambiguous references must not enter the contract.
        result[cid] = (record, reasons, row.get('native_lap') is True)
    return result


def build_sections(row, history, lookup):
    current_context = context(row)
    elapsed = swim_fit.number(row.get('elapsed_time'))
    if current_context is None or elapsed is None or elapsed <= 0:
        return None
    evidence = lookup(row)
    if evidence is None:
        return None
    projected = project_candidates(evidence, elapsed)
    groups, reviews = {}, {}
    for record, reasons, _ in sorted(projected.values(), key=lambda item: (item[0]['timer_seconds'], item[0]['id'])):
        key = (record['swim_stroke'], record['distance_m'])
        if reasons:
            reviews.setdefault(key, {'record': record, 'reasons': reasons})
        else:
            groups.setdefault(key, record)
    selected = [groups[k] for k in sorted(groups)][:8]
    when = wall(row)
    previous_rows = {}
    for previous in history:
        try:
            previous_when = wall(previous)
            pid = int(previous['activity_id'])
            if (pid != int(row['activity_id']) and when - timedelta(days=84) <= previous_when < when
                    and context(previous) == current_context):
                previous_rows[pid] = previous
        except (ValueError, KeyError, TypeError):
            continue
    historical = []
    for previous in sorted(previous_rows.values(), key=lambda r: (wall(r), int(r['activity_id'])), reverse=True):
        old = lookup(previous)
        old_elapsed = swim_fit.number(previous.get('elapsed_time'))
        if old is not None and old_elapsed is not None and old_elapsed > 0:
            historical.append((previous, project_candidates(old, old_elapsed)))
    comparisons = []
    for current in selected:
        matches = []
        for previous, candidates in historical:
            eligible = [c for c, reasons, _ in candidates.values() if not reasons
                        and all(c[k] == current[k] for k in ('swim_stroke', 'distance_m', 'timing_basis', 'distance_basis'))]
            if eligible:
                matches.append((previous, min(eligible, key=lambda c: (c['timer_seconds'], c['id']))))
        if matches:
            previous, old = matches[0]  # Latest compatible activity, not historical personal best.
            comparisons.append({'current_id': current['id'], 'previous_activity_id': int(previous['activity_id']),
                                'previous_date': wall(previous).isoformat(), 'previous_record': old,
                                'matching_activity_count': len(matches)})
    repetitions = []
    for block in evidence.get('recorded_repetition_blocks', []):
        ids = block.get('candidate_ids', [])
        if (not isinstance(ids, list) or not 2 <= len(ids) <= 8 or any(not isinstance(cid, str) for cid in ids)
                or len(set(ids)) != len(ids) or not all(cid in projected for cid in ids)):
            continue
        values = [projected[cid] for cid in ids]
        if any(reasons or not native for _, reasons, native in values):
            continue
        records = [item[0] for item in values]
        if (any((c['swim_stroke'], c['distance_m']) != (records[0]['swim_stroke'], records[0]['distance_m']) for c in records)
                or any(b['start_seconds'] < a['end_seconds'] for a, b in zip(records, records[1:]))):
            continue
        repetitions.append({'records': records})
        if len(repetitions) == 3:
            break
    unmeasured = []
    for r in evidence.get('distance_unmeasured', []):
        if (window(r, elapsed) and r.get('source_kind') in ('length', 'lap')
                and swim_fit.index(r.get('source_index')) is not None and r.get('distance_m') in (None, 0)):
            unmeasured.append({'id': f"{r['source_kind']}-{r['source_index']}", 'distance_m': r.get('distance_m'),
                               'start_seconds': swim_fit.number(r['start_offset_s']),
                               'end_seconds': swim_fit.number(r['end_offset_s']), **hr_fields(r)})
    unmeasured.sort(key=lambda r: (-(r['end_seconds'] - r['start_seconds']), r['start_seconds']))
    if not selected and not reviews and not unmeasured:
        return None
    return {'version': VERSION, 'history_days': 84, 'context': current_context,
            'context_limit': 'menu_equipment_start_unconfirmed', 'records': selected,
            'reviews': [reviews[k] for k in sorted(reviews)][:4], 'comparisons': comparisons,
            'repetitions': repetitions, 'unmeasured': unmeasured[:4]}
