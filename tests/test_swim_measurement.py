"""Execute the production ANSI SELECTs on SQLite; no Spark, models or notifications.

Only dbt ref/source identifiers and the display-only mmss macro are resolved here.
Spark/Iceberg materialization remains a separate deployment check.
"""
import csv
import re
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from status_text import swim_pace_label
from coach_contract import build_bundle


def sql_model(name):
    path = next((ROOT / 'dbt/models').rglob(name + '.sql'))
    sql = path.read_text()
    sql = re.sub(r"\{\{\s*source\('([^']+)',\s*'([^']+)'\)\s*\}\}", r'\1_\2', sql)
    sql = re.sub(r"\{\{\s*ref\('([^']+)'\)\s*\}\}", r'\1', sql)
    sql = re.sub(r"\{\{\s*mmss\('([^']+)'\)\s*\}\}", r'mmss(\1)', sql)
    if '{{' in sql:
        raise AssertionError('Unresolved dbt expression')
    return sql


def activity(activity_id=1, device='Garmin Forerunner 255', **changes):
    row = dict(activity_id=activity_id, name='Synthetic swim', type='Swim', sport='swimming',
               gear_id=None, gear_label=None, device_name=device,
               start_ts_utc='2026-01-04T01:00:00', start_date_key='2026-01-04', year=2026,
               month='2026-01', distance_km=1.0, moving_h=1/3, elapsed_h=2/3,
               moving_time=1200, elapsed_time=2400, elev_m=0, avg_speed_kmh=3,
               max_speed_kmh=4, average_speed=1000/1200, average_heartrate=None,
               max_heartrate=None, average_cadence=None, average_watts=None,
               weighted_average_watts=None, max_watts=None, kilojoules=None,
               calories=None, suffer_score=None, is_indoor=False, has_gps=False,
               commute=False, description=None, is_duplicate=False)
    return {**row, **changes}


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.create_function('mmss', 1, lambda v: None if v is None else f'{int(v)//60}:{int(v)%60:02}')
        columns = ','.join(f'"{k}"' for k in activity())
        self.db.execute(f'create table silver_activities ({columns})')
        self.db.execute('create table bronze_activities (activity_id integer primary key, _source_file text)')
        self.db.execute('create table swim_measurement_rules (rule_id text primary key, collection_source text, device_name text, time_basis text, ratio_threshold real, rule_version integer, evidence text, unique(collection_source,device_name))')
        with (ROOT / 'dbt/seeds/swim_measurement_rules.csv').open() as f:
            rows = list(csv.DictReader(f))
        for r in rows:
            self.db.execute('insert into swim_measurement_rules values (?,?,?,?,?,?,?)', tuple(r.values()))
        self.db.execute('create table stg_symptoms (activity_id integer)')
        self.db.execute('create table mart_ride_power (activity_id integer,np_computed real,intensity_factor real,tss real)')
        self.db.execute('create table mart_riduck_metrics (activity_id integer,load real)')
        for name in ['stg_activities','mart_swim_pace_monthly','mart_activity_feed','mart_swim_measurement_review']:
            self.db.execute(f'create view {name} as ' + sql_model(name))

    def tearDown(self):
        self.db.close()

    def add(self, row, source='intervals'):
        self.db.execute('insert into silver_activities values (' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        path = {'intervals':'/private/activities/intervals/normalized/example.json',
                'strava':'/private/activities/strava/raw-gpx/example.json'}.get(source, '/unrecognized/example.json')
        self.db.execute('insert into bronze_activities values (?,?)', (row['activity_id'], path))

    def one(self, name, where='1=1'):
        return dict(self.db.execute(f'select * from {name} where {where}').fetchone())

    def test_catalog_matches_runtime_registry_and_model_dependencies(self):
        from swim_measurement_catalog import render, descendants
        self.assertEqual((ROOT / 'docs/swim-measurement-catalog.md').read_text(), render())
        self.assertTrue({'mart_activity_feed','mart_swim_pace_monthly','mart_swim_measurement_review'}.issubset(descendants()))

    def test_unknown_device_does_not_silently_improve_monthly_pace(self):
        self.add(activity(average_speed=9.0))
        self.add(activity(2, 'Watch4,4', moving_time=1800, elapsed_time=1800))
        self.add(activity(3, 'Synthetic New Watch', moving_time=600))
        month = self.one('mart_swim_pace_monthly')
        self.assertEqual((month['swims'], month['distance_m']), (3, 3000))
        self.assertEqual(month['pace_s_per_100m'], 120)
        self.assertEqual(self.one('mart_activity_feed','activity_id=1')['pace_s_per_100m'],120)
        self.assertEqual((month['swims_rest_separated'],month['swims_rest_included'],month['swims_unverified']), (1,1,1))
        unknown = self.one('mart_activity_feed', 'activity_id=3')
        self.assertIsNone(unknown['pace_s_per_100m'])
        self.assertEqual(self.one('mart_swim_measurement_review')['activity_id'], 3)
        # Existing ratio-only classification would mix the 600-second unknown record: 90 s/100m.
        legacy = self.db.execute('select 100.0*sum(moving_time)/sum(distance_km*1000) from silver_activities where moving_time < .95*elapsed_time').fetchone()[0]
        self.assertEqual(legacy, 90)

    def test_reviewed_rule_updates_result_without_changing_volume_or_other_records(self):
        self.add(activity())
        self.add(activity(2, 'Synthetic New Watch', moving_time=600))
        self.assertEqual(self.one('mart_swim_pace_monthly')['pace_s_per_100m'], 120)
        self.db.execute("insert into swim_measurement_rules values ('synthetic-v1','intervals','Synthetic New Watch','rest_separated',.95,1,'synthetic reviewed fixture')")
        month = self.one('mart_swim_pace_monthly')
        self.assertEqual((month['swims'],month['distance_m'],month['pace_s_per_100m']), (2,2000,90))
        self.assertEqual(self.one('stg_activities','activity_id=1')['swim_measurement_rule_id'], 'intervals-fr255-v1')
        self.assertEqual(self.db.execute('select count(*) from mart_swim_measurement_review').fetchone()[0],0)
        # Same inputs/rules produce identical results on another evaluation.
        self.assertEqual(month, self.one('mart_swim_pace_monthly'))

    def test_route_device_and_time_evidence_are_all_required(self):
        scenarios = [
            (activity(1), 'strava','rest_separated'),
            (activity(2,'Apple Watch Series 4',moving_time=1800,elapsed_time=1800),'strava','rest_included'),
            (activity(3,'Watch4,4',moving_time=1800,elapsed_time=1800),'strava','unverified'),
            (activity(4), 'unknown','unverified'),
            (activity(5,None), 'intervals','unverified'),
            (activity(6,moving_time=2280), 'intervals','unverified'),
            (activity(7,'Watch4,4'), 'intervals','unverified'),
            (activity(8,moving_time=2500), 'intervals','invalid'),
            (activity(9,moving_time=None), 'intervals','invalid'),
            (activity(10,distance_km=0), 'intervals','invalid'),
        ]
        for row, source, expected in scenarios:
            self.add(row, source)
            with self.subTest(activity=row['activity_id']):
                result=self.one('stg_activities',f"activity_id={row['activity_id']}")
                self.assertEqual(result['swim_measurement_status'],expected)
                if expected in ('unverified','invalid'):
                    self.assertIsNone(self.one('mart_activity_feed',f"activity_id={row['activity_id']}")['pace_s_per_100m'])

    def test_no_eligible_pace_is_null_and_deduplication_still_applies(self):
        self.add(activity(1,'Synthetic Watch'))
        self.add(activity(2,is_duplicate=True))
        self.add(activity(3,sport='running',type='Run'))
        month=self.one('mart_swim_pace_monthly')
        self.assertEqual((month['swims'],month['distance_m']), (1,1000))
        self.assertIsNone(month['pace_s_per_100m'])
        self.assertEqual(self.one('stg_activities','activity_id=3')['swim_measurement_status'],'not_applicable')

    def test_review_labels_and_coach_status_preserve_uncertainty(self):
        self.assertEqual(swim_pace_label(dict(swim_measurement_status='unverified',pace_s_per_100m=None)), '측정 기준 확인 필요')
        self.assertEqual(swim_pace_label(dict(swim_measurement_status='invalid',pace_s_per_100m=None)), '측정값 확인 필요')
        self.assertEqual(swim_pace_label(dict(swim_measurement_status='rest_included',pace_s_per_100m=120)), '2:00/100m (휴식 포함)')
        row=activity(swim_measurement_status='unverified',swim_rest_included=True)
        past={**row,'activity_id':2,'raw':{'id':2,'start_date_local':'2026-01-03T01:00:00'}}
        b=build_bundle(row,{'id':1,'start_date_local':'2026-01-04T01:00:00'},[past],[],run_id='synthetic',exported_at='synthetic')
        self.assertEqual(b['metrics']['swim_measurement_status'],'unverified')
        self.assertEqual(b['recent'][0]['swim_measurement_status'],'unverified')
        self.assertTrue(any('measurement basis requires review' in s for s in b['provenance']['limitations']))
        self.assertNotIn('_source_file',str(b))


if __name__ == '__main__':
    unittest.main()
