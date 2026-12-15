import copy
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from swim_fit import SwimFitError, decode_fit, heart_rate, main, normalize_messages

FIXTURE = json.loads((ROOT / 'docs/examples/swim-sections.synthetic.json').read_text())
START = datetime(2000, 1, 1, tzinfo=timezone.utc)


def when(seconds):
    return (START + timedelta(seconds=seconds)).isoformat()


def length(idx=0, start=0, elapsed=25, **extra):
    return dict(message_index=idx, start_time=when(start), total_elapsed_time=elapsed,
                total_timer_time=elapsed, length_type='active', swim_stroke='freestyle', **extra)


def session(lengths=None, laps=None, records=None, **extra):
    return {'session': {'start_time': when(0), 'sport': 'swimming', 'pool_length': 25, **extra},
            'lengths': lengths or [], 'laps': laps or [], 'records': records or []}


def fit_bytes(session_count=1):
    """Small entirely synthetic FIT. Definition/data messages, then standard CRC16."""
    def message(local, global_id, fields, values):
        definition = bytes([0x40 | local, 0, 0]) + struct.pack('<HB', global_id, len(fields))
        return definition + b''.join(bytes(f) for f in fields) + bytes([local]) + values

    # FIT epoch is 1989-12-31. These timestamps are unrelated to any real activity.
    session_message = message(0, 18, [(2, 4, 0x86), (5, 1, 0), (44, 2, 0x84)], struct.pack('<IBH', 1000000000, 5, 2500))
    payload = session_message * session_count
    payload += message(1, 101, [(254, 2, 0x84), (2, 4, 0x86), (3, 4, 0x86),
                                (4, 4, 0x86), (7, 1, 0), (12, 1, 0)],
                       struct.pack('<HIIIBB', 7, 1000000000, 22250, 22250, 0, 1))
    payload += message(2, 20, [(253, 4, 0x86), (3, 1, 2)], struct.pack('<IB', 1000000000, 120))
    payload += bytes([2]) + struct.pack('<IB', 1000000005, 140)
    header = struct.pack('<BBHI4s', 12, 0x10, 100, len(payload), b'.FIT')
    content = header + payload
    crc = 0
    for byte in content:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return content + struct.pack('<H', crc)


class SwimNormalizationTests(unittest.TestCase):
    def test_fractional_time_constant_timestamp_and_index_linkage(self):
        case = copy.deepcopy(FIXTURE['cases'][0])
        result = normalize_messages(case)
        expected = case['expected']
        self.assertEqual([l['start_offset_s'] for l in result['lengths']], expected['length_offsets_s'])
        self.assertEqual([l['end_offset_s'] for l in result['lengths']], expected['length_end_offsets_s'])
        self.assertEqual([l['parent_lap_index'] for l in result['lengths']], [2, 2])
        self.assertEqual([l['distance_m'] for l in result['lengths']], [25, 25])
        self.assertEqual(result['lengths'][0]['distance_origin'], 'pool_length_inferred')
        self.assertEqual(result['laps'][0]['timer_s'], 46)

    def test_idle_null_and_explicit_zero_preserved(self):
        a = length(0)
        a['length_type'] = 'idle'
        b = length(1, start=25, total_distance=0)
        result = normalize_messages(session([a, b]))
        self.assertEqual([l['distance_m'] for l in result['lengths']], [None, 0])
        self.assertEqual([l['physical_activity'] for l in result['lengths']], ['unknown', 'unknown'])
        self.assertEqual(result['distance_unmeasured_lengths'], [0, 1])

    def test_missing_pool_stroke_and_unknown_enum_are_not_filled(self):
        a = length()
        a['swim_stroke'] = 99
        result = normalize_messages(session([a], pool_length=None))
        self.assertEqual(result['lengths'][0]['swim_stroke'], 'unknown')
        self.assertEqual(result['lengths'][0]['source_swim_stroke'], 99)
        self.assertIsNone(result['lengths'][0]['distance_m'])
        self.assertIn('missing_pool_length', result['quality_flags'])

    def test_pool_display_units_do_not_convert_fit_meters_again(self):
        result = normalize_messages(session([length()], pool_length=22.86, pool_length_unit='statute'))
        self.assertEqual(result['lengths'][0]['distance_m'], 22.86)

    def test_timer_and_elapsed_are_distinct_and_missing_elapsed_stays_missing(self):
        a = length()
        a['total_timer_time'] = 20.125
        b = length(1, 25)
        b.pop('total_elapsed_time')
        result = normalize_messages(session([a, b]))
        self.assertEqual(result['lengths'][0]['timer_s'], 20.125)
        self.assertEqual(result['lengths'][0]['elapsed_s'], 25)
        self.assertIsNone(result['lengths'][1]['end_offset_s'])
        self.assertIn('invalid_or_missing_elapsed', result['lengths'][1]['quality_flags'])

    def test_invalid_duration_and_negative_distance_flagged_not_replaced(self):
        a = length(elapsed=0, total_distance=-1)
        result = normalize_messages(session([a]))['lengths'][0]
        self.assertEqual(result['distance_m'], -1)
        self.assertIn('invalid_distance', result['quality_flags'])
        self.assertIsNone(result['heart_rate']['average_bpm'])

    def test_duplicate_missing_and_overlapping_lap_links(self):
        lap = {'message_index': 4, 'first_length_index': 0, 'num_lengths': 2}
        result = normalize_messages(session([length(0), length(0)], [lap]))
        self.assertIn('broken_length_linkage', result['laps'][0]['quality_flags'])
        self.assertIsNone(result['lengths'][0]['parent_lap_index'])
        self.assertIn('duplicate_length_index', result['lengths'][1]['quality_flags'])
        lap['num_lengths'] = 1
        result = normalize_messages(session([length()], [lap, {**lap, 'message_index': 5}]))
        self.assertIn('ambiguous_parent_lap', result['lengths'][0]['quality_flags'])

    def test_overlap_and_mixed_classifications_preserved(self):
        a, b = length(), length(1, start=20)
        b['swim_stroke'] = 'breaststroke'
        lap = {'message_index': 1, 'first_length_index': 0, 'num_lengths': 2, 'swim_stroke': 'mixed'}
        result = normalize_messages(session([a, b], [lap]))
        self.assertEqual(result['laps'][0]['swim_stroke'], 'mixed')
        self.assertEqual(result['lengths'][1]['swim_stroke'], 'breaststroke')
        self.assertTrue(all('overlapping_lengths' in l['quality_flags'] for l in result['lengths']))
        self.assertNotIn('best_records', result)

    def test_subsecond_overlap_is_preserved_as_boundary_precision(self):
        result = normalize_messages(session([length(0, elapsed=25.25), length(1, start=25)]))
        self.assertIn('subsecond_boundary_overlap', result['lengths'][0]['quality_flags'])
        self.assertNotIn('overlapping_lengths', result['lengths'][0]['quality_flags'])
        self.assertEqual(result['lengths'][1]['max_boundary_overlap_s'], 0.25)
        self.assertEqual(result['lengths'][0]['elapsed_s'], 25.25)

    def test_no_lengths_remains_usable_with_hr_and_missing_start_is_not_invented(self):
        result = normalize_messages(session(records=[{'timestamp': when(0), 'heart_rate': 140}]))
        self.assertIn('missing_length_metadata', result['quality_flags'])
        self.assertEqual(result['records'][0]['heartrate_bpm'], 140)
        result = normalize_messages(session([length()], start_time=None))
        self.assertIsNone(result['lengths'][0]['start_offset_s'])

    def test_non_swim_and_missing_session_rejected(self):
        for data in ({}, session(sport='cycling')):
            with self.assertRaises(SwimFitError):
                normalize_messages(data)

    def test_unknown_distance_hr_and_native_average_kept_separate(self):
        a = length()
        a['length_type'] = 'idle'
        lap = {'message_index': 1, 'first_length_index': 0, 'num_lengths': 1,
               'start_time': when(0), 'total_elapsed_time': 5, 'avg_heart_rate': 150}
        result = normalize_messages(session([a], [lap], [
            {'timestamp': when(0), 'heart_rate': 120}, {'timestamp': when(5), 'heart_rate': 140}]))
        self.assertIsNone(result['lengths'][0]['distance_m'])
        self.assertEqual(result['laps'][0]['native_average_hr_bpm'], 150)
        self.assertEqual(result['laps'][0]['heart_rate']['average_bpm'], 120)


class HeartRateTests(unittest.TestCase):
    def test_gap_and_half_open_maximum(self):
        case = FIXTURE['cases'][2]
        result = heart_rate(case['records'], 0, 20)
        self.assertEqual(result['covered_s'], 10)
        self.assertEqual(result['coverage_ratio'], 0.5)
        self.assertEqual(result['average_bpm'], 120)
        self.assertEqual(result['max_bpm'], 140)

    def test_clipped_window_does_not_extend_last_sample(self):
        records = [{'time_offset_s': t, 'heartrate_bpm': hr} for t, hr in [(0, 100), (5, 120), (10, 140)]]
        result = heart_rate(records, 2, 12)
        self.assertEqual(result['covered_s'], 8)
        self.assertEqual(result['average_bpm'], 112.5)
        self.assertEqual(result['max_bpm'], 140)

    def test_null_nan_and_zero_break_coverage(self):
        for missing in (None, float('nan'), 0, False):
            records = [{'time_offset_s': t, 'heartrate_bpm': hr} for t, hr in [(0, 100), (1, missing), (2, 140), (3, 160)]]
            self.assertEqual(heart_rate(records, 0, 3)['covered_s'], 2)

    def test_conflicting_duplicates_do_not_double_count(self):
        records = [{'time_offset_s': t, 'heartrate_bpm': hr} for t, hr in [(0, 100), (0, 140), (5, 160)]]
        self.assertEqual(heart_rate(records, 0, 5)['covered_s'], 0)
        self.assertEqual(heart_rate(list(reversed(records)), 0, 5), heart_rate(records, 0, 5))

    def test_no_coverage_is_null_not_zero_hr(self):
        result = heart_rate([], 0, 5)
        self.assertEqual(result['coverage_ratio'], 0)
        self.assertIsNone(result['average_bpm'])


class FitAdapterTests(unittest.TestCase):
    def test_invalid_binary_rejected_without_decoder(self):
        with self.assertRaisesRegex(SwimFitError, 'FIT file'):
            decode_fit(b'not a FIT file')

    def test_missing_optional_dependency_has_install_instruction(self):
        with patch.dict(sys.modules, {'fitparse': None}):
            with self.assertRaisesRegex(SwimFitError, 'requirements-fit.txt'):
                decode_fit(fit_bytes())

    @unittest.skipUnless(importlib.util.find_spec('fitparse'), 'optional FIT decoder not installed')
    def test_synthetic_binary_and_crc_failure(self):
        data = fit_bytes()
        decoded = decode_fit(data)
        result = normalize_messages(decoded)
        self.assertEqual(result['session']['pool_length_m'], 25)
        self.assertEqual(result['lengths'][0]['timer_s'], 22.25)
        self.assertEqual(result['lengths'][0]['swim_stroke'], 'freestyle')
        self.assertEqual(result['lengths'][0]['heart_rate']['average_bpm'], 120)
        with self.assertRaisesRegex(SwimFitError, 'CRC'):
            decode_fit(data[:-1] + bytes([data[-1] ^ 1]))
        for count in (0, 2):
            with self.assertRaisesRegex(SwimFitError, 'session'):
                decode_fit(fit_bytes(session_count=count))

    @unittest.skipUnless(importlib.util.find_spec('fitparse'), 'optional FIT decoder not installed')
    def test_cli_private_output_and_exclusive_write(self):
        with tempfile.TemporaryDirectory() as temp:
            path, output = Path(temp) / 'synthetic.fit', Path(temp) / 'result.json'
            path.write_bytes(fit_bytes())
            self.assertEqual(main([str(path), '--out', str(output)]), 0)
            result = json.loads(output.read_text())
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            self.assertEqual(len(result['source']['sha256']), 64)
            self.assertNotIn(temp, json.dumps(result))
            before = output.read_bytes()
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                main([str(path), '--out', str(output)])
            self.assertEqual(exc.exception.code, 2)
            self.assertEqual(output.read_bytes(), before)

    def test_unexpected_personal_fields_not_propagated(self):
        data = session([length()], records=[{'timestamp': when(0), 'heart_rate': 120, 'position_lat': 37}])
        data['session'].update(serial_number='secret', token='secret')
        data['lengths'][0]['private_note'] = 'secret'
        result = json.dumps(normalize_messages(data))
        for value in ('secret', 'position_lat', 'private_note', 'serial_number'):
            self.assertNotIn(value, result)


if __name__ == '__main__':
    unittest.main()
