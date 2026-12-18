import unittest

from scripts.cycling_sections import Timeline
from scripts.cycling_training import profile
from scripts.cycling_section_history import CyclingHistory
from test_cycling_section_history import row, points
from coach_contract import build_bundle


class CyclingTrainingTests(unittest.TestCase):
    def test_zone_boundaries_zero_and_missing_intervals(self):
        powers = [0, 139, 140, 190, 227.5, 265, 302.5, 377.5, None, 0]
        t = Timeline({'is_indoor': True, 'device_watts': True, 'elapsed_time': 9},
                     [{'t': i, 'watts': w} for i, w in enumerate(powers)])
        data = profile(t, 250)
        self.assertAlmostEqual(data['observed_seconds'], 8)
        self.assertEqual(data['zone_seconds'], [2, 1, 1, 1, 1, 1, 1])
        self.assertEqual(data['ride_type'], 'unclassified')

    def test_low_intensity_with_separate_short_high_output_and_hr(self):
        data = [dict(t=i, watts=100 if not 90 <= i < 106 else 500, heartrate=140)
                for i in range(121)]
        t = Timeline({'is_indoor': True, 'device_watts': True}, data)
        p = profile(t, 250)
        self.assertEqual(p['ride_type'], 'low_intensity')
        self.assertEqual(p['sprint_count'], 1)
        self.assertEqual(p['effort_count'], 1)
        self.assertEqual(p['sprint_candidates'][0]['average_hr_bpm'], 140)
        self.assertEqual(profile(t, 250, name='Zwift - Race: Synthetic')['ride_type'], 'race')

    def test_missing_or_estimated_power_cannot_be_classified(self):
        t = Timeline({'is_indoor': True, 'device_watts': False}, points(500))
        self.assertIsNone(profile(t, 250))
        t = Timeline({'is_indoor': True, 'device_watts': True}, points(500))
        self.assertIsNone(profile(t, None))

    def test_extended_export_is_opt_in_and_preserves_reference_contract(self):
        target = row(indoor=True)
        old = CyclingHistory([target]); old.add(target, points(180))
        self.assertNotIn('training', old.finish()[2])
        new = CyclingHistory([target], training=True); new.add(target, points(180))
        p = new.finish()[2]['training']
        self.assertEqual(p['ftp_watts'], 250)
        self.assertEqual(sum(p['zone_seconds']), 300)
        self.assertNotIn('lat', p)

    def test_sprint_candidates_never_cross_missing_power(self):
        data = [dict(t=i, watts=None if i == 30 else 500) for i in range(61)]
        t = Timeline({'is_indoor': True, 'device_watts': True}, data)
        candidates = profile(t, 250)['sprint_candidates']
        self.assertEqual(len(candidates), 2)
        self.assertTrue(all(not c['start_seconds'] <= 30 < c['end_seconds'] for c in candidates))

    def test_same_day_reference_and_load_are_only_from_preceding_compatible_activity(self):
        target = row(2, indoor=True, elapsed_time=1300, moving_time=1300, tss=15)
        prior = row(1, indoor=True, elapsed_time=1300, moving_time=1300, tss=39)
        prior['raw']['start_date_local'] = '2000-01-03T08:00:00'
        old = row(3, '2000-01-02', indoor=True, elapsed_time=1300, moving_time=1300, tss=33)
        old['ftp_watts'] = 200
        future = row(4, '2000-01-04', indoor=True, tss=100)
        runner = CyclingHistory([target, prior], training=True)
        runner.add(target, points(170,1300))
        runner.add(prior, points(250,1300))
        runner.add(old, points(200,1300))
        result = runner.finish()
        bundle = build_bundle(target,target['raw'],[prior,old,future],[],
                              run_id='synthetic',exported_at='2000-01-03T00:00:00Z',
                              cycling_sections=result[2],cycling_history_sections=result)
        recent = {r['id']:r for r in bundle['recent']}
        self.assertEqual(recent[1]['tss'],39)
        self.assertEqual(recent[1]['peak_20m_watts'],250)
        self.assertNotIn('tss',recent[3])
        self.assertNotIn(4,recent)
