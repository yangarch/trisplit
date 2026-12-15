from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import swim_fit, swim_sections
from ingest.intervals import swim_files
from test_swim_fit import fit_bytes

START = datetime(2000, 1, 1, tzinfo=timezone.utc)


def when(seconds):
    return (START + timedelta(seconds=seconds)).isoformat()


def length(idx, start, duration, style='freestyle', kind='active', **extra):
    return {'message_index': idx, 'start_time': when(start), 'total_elapsed_time': duration,
            'total_timer_time': duration, 'length_type': kind, 'swim_stroke': style, 'total_strokes': 12, **extra}


def lap(idx, first, count, start, duration, distance, style='freestyle', **extra):
    return {'message_index': idx, 'first_length_index': first, 'num_lengths': count,
            'start_time': when(start), 'total_elapsed_time': duration, 'total_timer_time': duration,
            'total_distance': distance, 'swim_stroke': style, **extra}


def parsed(lengths=None, laps=None, records=None, pool=25):
    return swim_fit.normalize_messages({'session': {'start_time': when(0), 'sport': 'swimming', 'pool_length': pool},
                                        'lengths': lengths or [], 'laps': laps or [], 'records': records or []})


def summarize(*args, **kwargs):
    return swim_sections.summarize(parsed(*args, **kwargs))


def fifty():
    return parsed([length(7, 0, 20.25), length(8, 20, 21.75)],
                  [lap(2, 7, 2, 0, 42, 50)],
                  [{'timestamp': when(i), 'heart_rate': 120 + i} for i in range(43)])


class SwimCandidateTests(unittest.TestCase):
    def test_25_and_50_native_timing_and_hr_are_traceable(self):
        result = swim_sections.summarize(fifty())
        self.assertEqual(len(result['candidates']), 3)
        pair = next(c for c in result['candidates'] if c['distance_m'] == 50)
        self.assertEqual(pair['length_indices'], [7, 8])
        self.assertEqual(pair['timer_s'], 42)
        self.assertEqual(pair['timing_basis'], 'native_lap_timer')
        self.assertEqual(pair['heart_rate']['average_bpm'], 140.5)
        self.assertEqual(pair['heart_rate']['max_bpm'], 161)  # End sample excluded.
        self.assertTrue(pair['heart_rate']['usable_for_comparison'])
        self.assertEqual(pair['status'], 'candidate')
        self.assertEqual(result['measurement_context']['pool_length_m'], 25)
        self.assertEqual(result['measurement_context']['time_origin'], 'fit_session')

    def test_contiguous_pair_in_longer_lap_is_not_a_native_repetition(self):
        result = summarize([length(i, i * 20, 20) for i in range(4)], [lap(1, 0, 4, 0, 80, 100)])
        pairs = [c for c in result['candidates'] if c['distance_m'] == 50]
        self.assertEqual(len(pairs), 3)
        self.assertTrue(all(c['timing_basis'] == 'length_timer_sum' for c in pairs))
        self.assertEqual(result['recorded_repetition_blocks'], [])

    def test_no_pair_across_idle_missing_index_stroke_or_lap_change(self):
        cases = [
            ([length(0, 0, 20), length(1, 20, 5, kind='idle'), length(2, 25, 20)], [lap(1, 0, 3, 0, 45, 50)]),
            ([length(0, 0, 20), length(2, 20, 20)], [lap(1, 0, 3, 0, 40, 50)]),
            ([length(0, 0, 20), length(1, 20, 20, 'breaststroke')], [lap(1, 0, 2, 0, 40, 50, 'mixed')]),
            ([length(0, 0, 20), length(1, 20, 20)], [lap(1, 0, 1, 0, 20, 25), lap(2, 1, 1, 20, 20, 25)]),
            ([length(0, 0, 20), length(1, 22, 20)], [lap(1, 0, 2, 0, 42, 50)]),
        ]
        for lengths, laps in cases:
            with self.subTest(lengths=lengths):
                self.assertFalse(any(c['distance_m'] == 50 for c in summarize(lengths, laps)['candidates']))

    def test_mixed_parent_does_not_change_individual_stroke(self):
        result = summarize([length(0, 0, 20), length(1, 20, 30, 'breaststroke')], [lap(1, 0, 2, 0, 50, 50, 'mixed')])
        self.assertEqual({c['swim_stroke'] for c in result['candidates']}, {'freestyle', 'breaststroke'})
        self.assertTrue(all(c['distance_m'] == 25 for c in result['candidates']))

    def test_extremely_short_relative_record_is_retained_for_review(self):
        durations = [10, 30, 31, 29]
        lengths = [length(i, i * 60, duration) for i, duration in enumerate(durations)]
        laps = [lap(i, i, 1, i * 60, duration, 25) for i, duration in enumerate(durations)]
        result = summarize(lengths, laps)
        row = next(c for c in result['candidates'] if c['timer_s'] == 10)
        self.assertIn('short_relative_to_session_peers', row['review_reasons'])
        self.assertEqual(row['status'], 'review')
        self.assertEqual(row['peer_checks'][0]['peer_count'], 4)
        self.assertEqual(row['peer_checks'][0]['median_timer_s'], 29.5)
        group = result['stroke_distance_groups'][0]
        self.assertEqual(group['fastest_observed_id'], row['id'])
        self.assertNotEqual(group['fastest_unflagged_id'], row['id'])

    def test_small_sample_does_not_invent_a_physiological_speed_limit(self):
        result = summarize([length(0, 0, 10)], [lap(0, 0, 1, 0, 10, 25)])
        self.assertEqual(result['candidates'][0]['status'], 'candidate')
        self.assertEqual(result['stroke_source'], 'device_classification')

    def test_review_flag_propagates_to_50m_pair(self):
        lengths = [length(0, 0, 10), length(1, 10, 30), length(2, 100, 30), length(3, 150, 30)]
        result = summarize(lengths, [lap(1, 0, 2, 0, 40, 50), lap(2, 2, 1, 100, 30, 25), lap(3, 3, 1, 150, 30, 25)])
        pair = next(c for c in result['candidates'] if c['distance_m'] == 50)
        self.assertIn('short_relative_to_session_peers', pair['review_reasons'])

    def test_distance_and_stroke_disagreements_are_reviewed(self):
        for parent in (lap(1, 0, 2, 0, 40, 100), lap(1, 0, 2, 0, 40, 50, 'breaststroke')):
            result = summarize([length(0, 0, 20), length(1, 20, 20)], [parent])
            self.assertTrue(all(c['status'] == 'review' for c in result['candidates']))

    def test_lap_timing_mismatch_is_not_silently_used(self):
        result = summarize([length(0, 0, 20), length(1, 20, 20)], [lap(1, 0, 2, 0, 45, 50)])
        pair = next(c for c in result['candidates'] if c['distance_m'] == 50)
        self.assertEqual(pair['timer_s'], 40)
        self.assertFalse(pair['native_lap'])
        self.assertIn('lap_length_timing_disagreement', pair['review_reasons'])

    def test_large_overlap_and_missing_parent_remain_review_only(self):
        result = summarize([length(0, 0, 25), length(1, 20, 25)])
        self.assertTrue(all(c['status'] == 'review' for c in result['candidates']))
        self.assertTrue(all(g['fastest_unflagged_id'] is None for g in result['stroke_distance_groups']))

    def test_invalid_duplicate_and_unknown_stroke_lengths_are_explained(self):
        result = summarize([length(0, 0, 0), length(1, 5, 20, 'unknown'), length(2, 30, 20), length(2, 60, 20)])
        self.assertEqual(result['candidates'], [])
        self.assertEqual(len(result['excluded_lengths']), 4)

    def test_50m_pool_does_not_invent_25m_splits(self):
        result = summarize([length(0, 0, 45)], [lap(1, 0, 1, 0, 45, 50)], pool=50)
        self.assertEqual([c['distance_m'] for c in result['candidates']], [50])

    def test_unsupported_pool_and_missing_pool_have_no_record_candidates(self):
        for pool in (None, 22.86):
            self.assertEqual(summarize([length(0, 0, 30)], pool=pool)['candidates'], [])

    def test_low_hr_coverage_does_not_delete_valid_timing(self):
        data = fifty()
        data['records'] = [{'time_offset_s': 0, 'heartrate_bpm': 120}, {'time_offset_s': 5, 'heartrate_bpm': 140}]
        result = swim_sections.summarize(data)
        pair = next(c for c in result['candidates'] if c['distance_m'] == 50)
        self.assertEqual(pair['status'], 'candidate')
        self.assertFalse(pair['heart_rate']['usable_for_comparison'])
        self.assertAlmostEqual(pair['heart_rate']['coverage_ratio'], 5 / 42)


class SwimRepetitionTests(unittest.TestCase):
    def test_native_repetitions_keep_time_hr_refs_and_unknown_gaps(self):
        result = summarize([length(0, 0, 20), length(1, 60, 22), length(2, 120, 23)],
                           [lap(0, 0, 1, 0, 20, 25), lap(1, 1, 1, 60, 22, 25), lap(2, 2, 1, 120, 23, 25)])
        block = result['recorded_repetition_blocks'][0]
        self.assertEqual(block['count'], 3)
        self.assertEqual(block['gap_s_series'], [40, 38])
        self.assertEqual(block['first_last_timer_delta_s'], 3)
        self.assertTrue(all(cid in {c['id'] for c in result['candidates']} for cid in block['candidate_ids']))

    def test_other_stroke_and_long_gap_break_repetition_group(self):
        lengths = [length(0, 0, 20), length(1, 60, 20, 'breaststroke'), length(2, 120, 20), length(3, 500, 20)]
        laps = [lap(i, i, 1, start, 20, 25, l['swim_stroke']) for i, (start, l) in enumerate(zip([0, 60, 120, 500], lengths))]
        self.assertEqual(summarize(lengths, laps)['recorded_repetition_blocks'], [])


class UnmeasuredAndIntegrationTests(unittest.TestCase):
    def test_unrelated_personal_fields_do_not_reach_evidence(self):
        data = fifty()
        data['session']['private_note'] = 'secret'
        data['lengths'][0]['position_lat'] = 37.123
        data['records'][0]['position_long'] = 127.123
        output = json.dumps(swim_sections.summarize(data))
        for value in ('secret', 'private_note', 'position_lat', 'position_long'):
            self.assertNotIn(value, output)

    def test_unmeasured_and_zero_keep_hr_without_claiming_rest_or_drill(self):
        result = summarize([length(0, 0, 10, kind='idle'), length(1, 10, 10, total_distance=0)],
                           records=[{'timestamp': when(i), 'heart_rate': 150} for i in range(21)])
        rows = result['distance_unmeasured']
        self.assertEqual([r['distance_m'] for r in rows], [None, 0])
        self.assertTrue(all(r['physical_activity'] == 'unknown' for r in rows))
        self.assertTrue(all(r['heart_rate']['average_bpm'] == 150 for r in rows))

    def test_missing_lengths_can_preserve_lap_unmeasured_hr(self):
        result = summarize(laps=[lap(0, 0, 0, 0, 10, 0)], records=[{'timestamp': when(i), 'heart_rate': 130} for i in range(11)])
        self.assertEqual(result['availability'], 'missing_length_metadata')
        self.assertEqual(result['candidates'], [])
        self.assertEqual(result['distance_unmeasured'][0]['source_kind'], 'lap')

    def test_old_parser_version_rejected(self):
        data = fifty()
        data['parser_version'] = 999
        with self.assertRaises(swim_fit.SwimFitError):
            swim_sections.summarize(data)

    def test_evidence_version_upgrade_uses_cached_fit(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            activity = {'id': 'i123', 'type': 'Swim', 'start_date_local': '2000-01-01T07:00:00'}
            original, _ = swim_files.paths(base, activity)
            swim_files.atomic_write(original, fit_bytes())
            decoded = {'session': {'start_time': when(0)}, 'lengths': [], 'laps': [], 'records': []}
            state, download = {}, Mock()
            with patch.object(swim_files, 'decoder_available', return_value=True), patch.object(swim_fit, 'decode_fit', return_value=decoded):
                swim_files.sync([activity], base, state, download)
                with patch.object(swim_sections, 'VERSION', 2):
                    result = swim_files.sync([activity], base, state, download)
                    self.assertEqual(result['ready'], 1)
                    self.assertEqual(state['swim_fit_files']['i123']['evidence_version'], 2)
            download.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec('fitparse'), 'optional FIT decoder not installed')
    def test_cli_synthetic_binary_private_output(self):
        with tempfile.TemporaryDirectory() as temp:
            source, output = Path(temp)/'synthetic.fit', Path(temp)/'evidence.json'
            source.write_bytes(fit_bytes())
            self.assertEqual(swim_sections.main([str(source), '--out', str(output)]), 0)
            evidence = json.loads(output.read_text())
            self.assertEqual(evidence['section_evidence']['candidates'][0]['timer_s'], 22.25)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                swim_sections.main([str(source), '--out', str(output)])


if __name__ == '__main__':
    unittest.main()
