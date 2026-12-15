"""Synthetic same-duration and ordered-path comparisons, no paid services."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'scripts'))
from scripts import cycling_routes as routes
from scripts.cycling_section_history import CyclingHistory,from_spark
from coach_contract import build_bundle


def row(aid=2,day='2000-01-03',indoor=False,watts=True,**extra):
    return {'activity_id':aid,'sport':'cycling','type':'VirtualRide' if indoor else 'Ride',
            'name':'Synthetic cycling','distance_km':1.5,'moving_time':300,'elapsed_time':300,
            'is_indoor':indoor,'device_watts':watts,'device_name':'Example recorder',
            'ftp_watts':250,'ftp_date':'1999-01-01','gear_id':'example-bike',
            'raw':{'id':aid,'start_date_local':day+'T09:00:00',
                   '_intervals':{'source':'EXAMPLE_UPLOAD'}},**extra}


def points(watts=250,duration=300,reverse=False,offset=0):
    result=[]
    for t in range(duration+1):
        progress=duration-t if reverse else t
        result.append({'t':t,'watts':watts,'heartrate':140,'cadence':90,'moving':True,
                       'speed_ms':5,'distance_m':t*5,'ele_m':t*.2,
                       'lat':35+progress*.000045,'lon':120+offset})
    return result


class Routes(unittest.TestCase):
    def setUp(self):
        self.current=points()
        self.path=routes.route_for_window(routes.tracks(self.current),30,270)

    def test_endpoints_and_full_path_align_with_fractional_time(self):
        prior=points(duration=600)
        for p in prior:
            p['lat']=35+p['t']*.0000225
            p['distance_m']=p['t']*2.5
        match=routes.match_route(self.path,routes.tracks(prior))
        self.assertIsNotNone(match)
        self.assertAlmostEqual(match['start_s'],60,places=2)
        self.assertAlmostEqual(match['end_s'],540,places=2)
        self.assertLess(match['mean_error_m'],.01)

    def test_reverse_and_nearby_parallel_course_rejected(self):
        self.assertIsNone(routes.match_route(self.path,routes.tracks(points(reverse=True))))
        self.assertIsNone(routes.match_route(self.path,routes.tracks(points(offset=.001))))

    def test_same_endpoints_different_middle_rejected(self):
        prior=points()
        for p in prior:
            if 90<p['t']<210:p['lon']+=.0006
        self.assertIsNone(routes.match_route(self.path,routes.tracks(prior)))

    def test_pause_gap_invalid_gps_and_duplicate_do_not_bridge(self):
        for kind in ['pause','gap','invalid','duplicate']:
            prior=points()
            if kind=='pause':prior[150]['moving']=False
            if kind=='gap':prior=[p for p in prior if not 140<=p['t']<160]
            if kind=='invalid':prior[150]['lat']=None
            if kind=='duplicate':prior.append(dict(prior[150]))
            self.assertIsNone(routes.match_route(self.path,routes.tracks(prior)),kind)


class History(unittest.TestCase):
    def engine(self,*refs,indoor=False):
        target=row(indoor=indoor)
        h=CyclingHistory([target]);h.add(target,points(200))
        for ref,p in refs:h.add(ref,p)
        return h

    def test_recorded_best_same_duration_percentage_and_no_coordinates(self):
        h=self.engine((row(1,'2000-01-02'),points(300)))
        s=h.finish()[2]
        self.assertTrue(s['power_references'])
        pair=s['power_references'][0]
        self.assertEqual(pair['record']['average_watts'],300)
        self.assertEqual(pair['matching_activity_count'],1)
        self.assertTrue(s['route_comparisons'])
        text=json.dumps(s)
        for key in ['"lat"','"lon"','"anchors"','"gear_id"','"raw"']:
            self.assertNotIn(key,text)
        self.assertIs(h.finish(),h.finish())

    def test_future_outside_84_days_and_duplicate_activity_excluded(self):
        h=self.engine((row(3,'2000-01-04'),points(500)),(row(4,'1999-09-01'),points(600)),
                      (row(1,'2000-01-02'),points(250)),(row(1,'2000-01-02'),points(1000)))
        s=h.finish()[2]
        self.assertTrue(all(p['record']['average_watts']==250 for p in s['power_references']))
        self.assertTrue(all(p['matching_activity_count']==1 for p in s['power_references']))

    def test_source_environment_estimated_power_and_other_bike(self):
        for ref in [row(1,'2000-01-02',indoor=True),
                    row(1,'2000-01-02',raw={'id':1,'start_date_local':'2000-01-02T09:00:00','_intervals':{'source':'OTHER'}})]:
            s=self.engine((ref,points(500))).finish()[2]
            self.assertEqual(s['power_references'],[]);self.assertEqual(s['route_comparisons'],[])
        s=self.engine((row(1,'2000-01-02',watts=False),points(500))).finish()[2]
        self.assertEqual(s['power_references'],[])
        s=self.engine((row(1,'2000-01-02',gear_id='other-bike'),points(500))).finish()[2]
        self.assertEqual(s['route_comparisons'],[])

    def test_route_reference_uses_latest_match_not_highest_watts(self):
        s=self.engine((row(1,'2000-01-02'),points(250)),(row(3,'2000-01-01'),points(400))).finish()[2]
        self.assertTrue(all(p['previous_activity_id']==1 for p in s['route_comparisons']))
        self.assertTrue(all(p['previous_activity_id']==3 for p in s['power_references']))

    def test_indoor_route_never_compared_and_old_bundle_compatible(self):
        target=row(indoor=True);ref=row(1,'2000-01-02',indoor=True)
        h=self.engine((ref,points(300)),indoor=True);s=h.finish()[2]
        self.assertEqual(s['route_comparisons'],[])
        legacy=build_bundle(target,target['raw'],[ref],[],run_id='synthetic',exported_at='2000-01-03T00:00:00Z')
        self.assertNotIn('cycling_sections',legacy)
        new=build_bundle(target,target['raw'],[ref],[],run_id='synthetic',exported_at='2000-01-03T00:00:00Z',cycling_sections=s)
        self.assertEqual(new['recent'][0]['collection_source'],'EXAMPLE_UPLOAD')

    def test_earlier_export_target_is_also_historical_reference(self):
        target=row();ref=row(1,'2000-01-02')
        h=CyclingHistory([target,ref]);h.add(target,points(200));h.add(ref,points(300))
        result=h.finish()
        self.assertTrue(result[2]['power_references'])
        self.assertEqual(result[1]['power_references'],[])

    def test_same_activity_previous_loop_has_strictly_earlier_time_window(self):
        target=row(elapsed_time=900,moving_time=900,distance_km=4.5)
        p=points(duration=900)
        for point in p:
            t=point['t'];position=t%600
            progress=position if position<=300 else 600-position
            point['lat']=35+progress*.000045
            point['ele_m']=progress*.2
        h=CyclingHistory([target]);h.add(target,p)
        s=h.finish()[2]
        self.assertTrue(s['route_comparisons'])
        for pair in s['route_comparisons']:
            current=next(c for c in s['sections'] if c['id']==pair['current_id'])
            self.assertEqual(pair['previous_activity_id'],2)
            self.assertLessEqual(pair['record']['end_seconds'],current['start_seconds'])

    def test_spark_adapter_uses_one_ordered_canonical_query(self):
        class Row(dict):
            def asDict(self):return dict(self)
        target=row(cycling_start_epoch_s=1000)
        ref=row(1,'2000-01-02',cycling_start_epoch_s=2000)
        data=[]
        for r,w in [(target,200),(ref,300)]:
            for p in points(w):
                data.append(Row(activity_id=r['activity_id'],epoch_s=r['cycling_start_epoch_s']+p['t'],
                                **{k:v for k,v in p.items() if k!='t'}))
        class Frame:
            def toLocalIterator(self):return iter(data)
        class Spark:
            def __init__(self):self.queries=[]
            def sql(self,query):self.queries.append(query);return Frame()
        spark=Spark();result=from_spark(spark,[target,ref],[target])
        self.assertTrue(result[2]['power_references'])
        self.assertEqual(len(spark.queries),1)
        self.assertIn('NOT is_duplicate_activity',spark.queries[0])
        self.assertIn('CASE WHEN activity_id IN (2)',spark.queries[0])


def fixture():
    target=row(indoor=True);ref=row(1,'2000-01-02',indoor=True)
    h=CyclingHistory([target]);h.add(target,points(200));h.add(ref,points(300))
    return build_bundle(target,target['raw'],[ref],[],run_id='synthetic',exported_at='2000-01-03T00:00:00Z',cycling_sections=h.finish()[2])


if __name__=='__main__':unittest.main()
