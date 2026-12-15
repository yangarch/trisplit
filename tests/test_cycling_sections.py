"""Synthetic cycling streams: elapsed timing, missingness, indoor and hills."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts import cycling_sections as c


def meta(elapsed=600, indoor=True, **extra):
    return {'elapsed_time':elapsed, 'is_indoor':indoor, 'device_watts':True,
            'date':'2000-01-02', **extra}


def point(t, watts=200, **extra):
    return {'t':t, 'watts':watts, 'heartrate':140, 'cadence':90, 'moving':True,
            'speed_ms':5, 'distance_m':t*5, 'ele_m':t*.2,
            'lat':30, 'lon':100, 'name':'PRIVATE TEXT', **extra}


def anchor(watts=250, day='2000-01-01'):
    return {'watts':watts,'effective_date':day,'source':'manual'}


class Timing(unittest.TestCase):
    def test_irregular_fractional_samples_integrate_in_time(self):
        timeline=c.Timeline(meta(10),[point(0,100),point(.5,300),point(5,100),point(5.5,300),point(10)])
        w=timeline.window(.25,9.75)
        self.assertAlmostEqual(w['average_watts'],300-200*.75/9.5)
        self.assertEqual(w['power_coverage'],1)

    def test_zero_power_is_observed_and_missing_power_is_not(self):
        rows=[point(t,0 if t<30 else 200) for t in range(61)]
        w=c.Timeline(meta(60),rows).window(0,60)
        self.assertEqual(w['power_coverage'],1)
        self.assertEqual(w['average_watts'],100)
        for p in rows[:30]:p['watts']=None
        w=c.Timeline(meta(60),rows).window(0,60)
        self.assertEqual(w['power_coverage'],.5)
        self.assertIsNone(w['average_watts'])
        self.assertEqual(w['recorded_work_kj'],6)

    def test_long_gap_initial_and_final_missingness_not_filled(self):
        t=c.Timeline(meta(180),[point(i) for i in range(20,161) if not 80<=i<100])
        self.assertAlmostEqual(t.total('power_s',0,180),119)
        self.assertFalse(t.power_eligible(60,120))
        self.assertEqual(t.total('power_s',0,20),0)
        self.assertEqual(t.total('power_s',160,180),0)

    def test_duplicate_time_does_not_choose_high_value(self):
        points=[point(i) for i in range(61)]+[point(10,2000)]
        t=c.Timeline(meta(60),points)
        self.assertEqual(t.quality['duplicate_timestamps'],1)
        self.assertEqual(t.total('power_s',10,11),0)
        self.assertAlmostEqual(t.window(0,60)['average_watts'],200)

    def test_short_terminal_gap_does_not_extrapolate_last_sample(self):
        t=c.Timeline(meta(63),[point(i) for i in range(61)])
        self.assertEqual(t.total('power_s',60,63),0)
        self.assertEqual(t.total('hr_s',60,63),0)
        self.assertIsNone(t.window(60,63)['recorded_work_kj'])
        self.assertEqual(t.total('power_s',0,63),60)

    def test_invalid_values_and_outside_elapsed_do_not_enter_windows(self):
        points=[point(i,True if i<10 else float('nan')) for i in range(21)]
        points += [point(-1),point(float('inf')),point(100)]
        result=c.summarize(meta(20),points)
        self.assertEqual(result['peak_power_windows'],[])
        self.assertEqual(result['quality']['invalid_time_samples'],2)
        self.assertEqual(result['quality']['samples_after_elapsed'],1)
        json.dumps(result,allow_nan=False)

    def test_estimated_power_excluded_without_losing_hr_or_climbs(self):
        r=c.summarize(meta(180,False,device_watts=False),[point(t) for t in range(181)],anchor())
        self.assertEqual(r['peak_power_windows'],[])
        self.assertEqual(r['effort_candidates'],[])
        self.assertEqual(len(r['climb_candidates']),1)
        self.assertIsNone(r['climb_candidates'][0]['average_watts'])
        self.assertIsNone(r['climb_candidates'][0]['recorded_work_kj'])
        self.assertEqual(r['climb_candidates'][0]['average_heartrate'],140)

    def test_missing_and_zero_hr_never_borrow_session_hr(self):
        points=[point(t,heartrate=0 if t<30 else 160) for t in range(61)]
        t=c.Timeline(meta(60),points)
        self.assertIsNone(t.window(0,60)['average_heartrate'])
        self.assertEqual(t.window(30,60)['average_heartrate'],160)
        edges=t.hr_edges(0,60)
        self.assertIsNone(edges['last_minus_first_bpm'])
        self.assertEqual(edges['first']['coverage'],0)

    def test_fractional_boundary_geo_interpolation_and_no_gap_bridge(self):
        t=c.Timeline(meta(30),[point(i) for i in range(0,31,5)])
        self.assertEqual(t.geometry_at(2.5),(12.5,.5))
        t=c.Timeline(meta(30),[point(0),point(10),point(30)])
        self.assertIsNone(t.geometry_at(2.5))
        self.assertEqual(t.total('geo_s',0,30),0)

    def test_empty_stream_and_invalid_metadata(self):
        self.assertEqual(c.summarize(meta(),[])['peak_power_windows'],[])
        self.assertEqual(c.summarize({},[])['quality']['elapsed_s'],0)
        for change in ({'elapsed_time':-1},{'elapsed_time':float('nan')},
                       {'is_indoor':'false'},{'device_watts':1},{'date':'not-a-date'}):
            with self.assertRaises(ValueError):c.summarize(meta(**change),[])


class PowerEfforts(unittest.TestCase):
    def test_short_indoor_ride_without_gps_motion_or_cadence(self):
        points=[{'t':t,'watts':300 if 10<=t<40 else 100,'heartrate':150} for t in range(61)]
        r=c.summarize(meta(60),points)
        by_duration={p['duration_s']:p for p in r['peak_power_windows']}
        self.assertEqual(set(by_duration),{15,30,60})
        self.assertEqual(by_duration[30]['start_s'],10)
        self.assertEqual(by_duration[30]['average_watts'],300)
        self.assertEqual(by_duration[30]['average_heartrate'],150)
        self.assertEqual(r['climb_candidates'],[])

    def test_peak_ties_choose_earliest_and_use_fractional_final_start(self):
        r=c.summarize(meta(30),[point(t) for t in range(31)])
        self.assertEqual(r['peak_power_windows'][0]['start_s'],0)
        points=[point(t,100 if t<.5 else 300) for t in [.0,.5,*range(1,16),15.5]]
        r=c.summarize(meta(15.5),points)
        self.assertEqual(r['peak_power_windows'][0]['start_s'],.5)
        self.assertEqual(r['peak_power_windows'][0]['average_watts'],300)

    def test_stops_and_unknown_motion_rejected_outdoors(self):
        points=[point(t,watts=500,moving=False if t==30 else True) for t in range(61)]
        r=c.summarize(meta(60,False),points)
        self.assertNotIn(60,[w['duration_s'] for w in r['peak_power_windows']])
        unknown=[{'t':t,'watts':500} for t in range(61)]
        self.assertEqual(c.summarize(meta(60,False),unknown)['peak_power_windows'],[])

    def test_three_observed_efforts_and_followup_hr_windows(self):
        def watts(t):return 400 if any(a<=t<a+30 for a in (60,180,300)) else 100
        points=[point(t,watts(t),heartrate=160 if t<350 else 140) for t in range(481)]
        r=c.summarize(meta(480),points,anchor())
        self.assertEqual(len(r['effort_candidates']),3)
        self.assertEqual(len(r['observed_repetition_groups']),1)
        self.assertEqual(len(r['lower_power_followups']),3)
        group=r['observed_repetition_groups'][0]
        self.assertEqual(group['section_ids'],['effort-1','effort-2','effort-3'])
        follow=r['lower_power_followups'][-1]
        self.assertEqual(follow['heart_rate_edges']['last']['average_heartrate'],140)
        for a,b in zip(r['effort_candidates'],r['effort_candidates'][1:]):
            self.assertLessEqual(a['end_s'],b['start_s'])

    def test_one_sample_spike_not_sustained_effort(self):
        r=c.summarize(meta(),[point(t,2000 if t==60 else 100) for t in range(601)],anchor())
        self.assertEqual(r['effort_candidates'],[])

    def test_unset_or_future_ftp_keeps_peaks_without_threshold_efforts(self):
        points=[point(t,400) for t in range(181)]
        for a in (None,anchor(day='2001-01-01')):
            r=c.summarize(meta(180),points,a)
            self.assertTrue(r['peak_power_windows'])
            self.assertEqual(r['effort_candidates'],[])
        for a in (anchor(0),{'watts':250,'source':'automatic'},
                  {**anchor(),'effective_date':'20000101'}, {**anchor(),'lat':0}):
            with self.assertRaises(ValueError):c.summarize(meta(),points,a)

    def test_power_missing_and_pause_split_efforts(self):
        points=[point(t,400) for t in range(181) if not 60<=t<90]
        r=c.summarize(meta(180),points,anchor())
        self.assertEqual(len(r['effort_candidates']),2)
        self.assertLess(r['effort_candidates'][0]['end_s'],60)
        self.assertGreaterEqual(r['effort_candidates'][1]['start_s'],90)

    def test_output_is_bounded_with_explicit_omission_count(self):
        points=[point(t,400 if t%120<30 else 100) for t in range(3601)]
        r=c.summarize(meta(3600),points,anchor())
        self.assertEqual(len(r['effort_candidates']),24)
        self.assertEqual(r['effort_candidate_count'],30)
        self.assertTrue(r['efforts_truncated'])
        self.assertTrue(all(f['after_section_id']!='effort-24' for f in r['lower_power_followups']))

    def test_below_ftp_sustained_repeats_have_separate_blocks_and_followups(self):
        points=[point(t,225 if any(a<=t<a+180 for a in (60,360,660)) else 100) for t in range(961)]
        r=c.summarize(meta(960),points,anchor())
        self.assertEqual(r['effort_candidates'],[])
        self.assertEqual(len(r['sustained_power_blocks']),3)
        self.assertEqual(r['sustained_power_blocks'][0]['average_watts'],225)
        self.assertEqual(len(r['lower_power_followups']),3)
        self.assertEqual(r['observed_repetition_groups'][0]['section_ids'],['sustained-1','sustained-2','sustained-3'])

    def test_sustained_blocks_do_not_bridge_power_gaps(self):
        points=[point(t,240) for t in range(601) if not 240<=t<300]
        r=c.summarize(meta(),points,anchor())
        self.assertEqual(len(r['sustained_power_blocks']),2)
        self.assertLessEqual(r['sustained_power_blocks'][0]['end_s'],240)
        self.assertGreaterEqual(r['sustained_power_blocks'][1]['start_s'],300)


class Climbs(unittest.TestCase):
    def test_climb_uses_same_time_window_for_power_hr_and_elevation(self):
        points=[point(t,200 if t<90 else 300,heartrate=130 if t<90 else 150) for t in range(181)]
        r=c.summarize(meta(180,False),points)
        climb=r['climb_candidates'][0]
        self.assertEqual(climb['duration_s'],180)
        self.assertEqual(climb['distance_m'],900)
        self.assertEqual(climb['net_gain_m'],36)
        self.assertEqual(climb['average_grade_pct'],4)
        self.assertEqual(climb['average_watts'],250)
        self.assertEqual(climb['average_heartrate'],140)
        self.assertEqual(climb['heart_rate_edges']['last_minus_first_bpm'],20)

    def test_descent_stop_gap_and_distance_reset_do_not_join_climbs(self):
        for mode in ('descent','stop','gap','reset'):
            points=[]
            for t in range(361):
                if mode=='gap' and 150<=t<180:continue
                p=point(t)
                if mode=='stop' and 150<=t<180:p['moving']=False
                if mode=='descent':p['ele_m']=t*.2 if t<150 else (30-(t-150)*.2 if t<180 else 24+(t-180)*.2)
                if mode=='reset' and t>=150:p['distance_m']-=500
                points.append(p)
            climbs=c.summarize(meta(360,False),points)['climb_candidates']
            self.assertEqual(len(climbs),2,mode)
            self.assertTrue(all(not (x['start_s']<150 and x['end_s']>180) for x in climbs),mode)

    def test_flat_descent_altitude_spike_and_short_hill_excluded(self):
        for height in (lambda t:0, lambda t:-t*.2, lambda t:50 if t==60 else 0):
            r=c.summarize(meta(180,False),[point(t,ele_m=height(t)) for t in range(181)])
            self.assertEqual(r['climb_candidates'],[])
        r=c.summarize(meta(90,False),[point(t) for t in range(91)])
        self.assertEqual(r['climb_candidates'],[])

    def test_indoor_or_unknown_environment_never_treated_as_physical_hill(self):
        for indoor in (True,None):
            r=c.summarize(meta(180,indoor),[point(t) for t in range(181)])
            self.assertEqual(r['climb_candidates'],[])

    def test_no_gps_raw_points_names_or_device_ids_in_output(self):
        r=c.summarize(meta(180,False,name='SECRET',gear_id='SECRET'),[point(t) for t in range(181)],anchor())
        text=json.dumps(r,allow_nan=False)
        for key in ('"lat"','"lon"','"anchors"','"points"','"name"','"gear_id"','PRIVATE TEXT','SECRET'):
            self.assertNotIn(key,text)


if __name__=='__main__':unittest.main()
