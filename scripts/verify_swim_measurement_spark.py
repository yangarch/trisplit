#!/usr/bin/env python3
"""Run the real dbt SELECTs/macros on isolated synthetic Spark temporary views."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from jinja2 import Environment, StrictUndefined
from pyspark.sql import SparkSession
from pyspark.sql.types import BooleanType, DoubleType, LongType, StringType, StructField, StructType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from test_swim_measurement import activity


def main():
    spark = (SparkSession.builder.master('local[2]').appName('synthetic-swim-measurement')
             .config('spark.ui.enabled','false').config('spark.sql.shuffle.partitions','2')
             .config('spark.sql.warehouse.dir','/tmp/synthetic-swim-warehouse').getOrCreate())
    spark.sparkContext.setLogLevel('ERROR')
    env = Environment(undefined=StrictUndefined)
    env.globals.update(ref=lambda n: n, source=lambda s,n: f'{s}_{n}')
    env.globals['mmss'] = env.from_string((ROOT/'dbt/macros/mmss.sql').read_text()).module.mmss

    def render(name):
        path=next((ROOT/'dbt/models').rglob(name+'.sql'))
        return env.from_string(path.read_text()).render()

    def materialize(rows, sources):
        strings={'gear_id','gear_label','description'}
        def dtype(k,v):
            if k in strings or isinstance(v,str): return StringType()
            if isinstance(v,bool): return BooleanType()
            if isinstance(v,int): return LongType()
            return DoubleType()
        schema=StructType([StructField(k,dtype(k,v),True) for k,v in activity().items()])
        spark.createDataFrame(rows,schema).createOrReplaceTempView('silver_activities')
        paths={'intervals':'/private/activities/intervals/normalized/synthetic.json',
               'strava':'/private/activities/strava/raw-gpx/synthetic.json'}
        spark.createDataFrame([(r['activity_id'],paths.get(source,'/unknown/synthetic.json'))
                               for r,source in zip(rows,sources)],
                              'activity_id long, _source_file string').createOrReplaceTempView('bronze_activities')
        for name in ['stg_activities','mart_swim_pace_monthly','mart_activity_feed','mart_swim_measurement_review']:
            spark.sql(render(name)).createOrReplaceTempView(name)

    try:
        rules=spark.read.csv(str(ROOT/'dbt/seeds/swim_measurement_rules.csv'),header=True,inferSchema=True)
        rules.createOrReplaceTempView('swim_measurement_rules')
        for name,schema in [('stg_symptoms','activity_id long'),
                            ('mart_ride_power','activity_id long,np_computed double,intensity_factor double,tss double'),
                            ('mart_riduck_metrics','activity_id long,load double')]:
            spark.createDataFrame([],schema).createOrReplaceTempView(name)
        rows=[activity(average_speed=9.0),activity(2,'Watch4,4',moving_time=1800,elapsed_time=1800),
              activity(3,'Synthetic New Watch',moving_time=600)]
        sources=['intervals']*3
        materialize(rows,sources)
        before=spark.table('mart_swim_pace_monthly').first().asDict()
        legacy=spark.sql('select 100.0*sum(moving_time)/sum(distance_km*1000) as pace from silver_activities where moving_time < .95*elapsed_time').first().pace
        assert legacy == 90 and before['pace_s_per_100m'] == 120, (legacy,before)
        assert (before['swims'],before['distance_m'],before['swims_unverified']) == (3,3000,1)
        assert spark.table('mart_activity_feed').where('activity_id=1').first().pace_s_per_100m == 120
        assert spark.table('mart_activity_feed').where('activity_id=3').first().pace_s_per_100m is None
        assert spark.table('mart_swim_measurement_review').count() == 1
        added=spark.createDataFrame([('synthetic-v1','intervals','Synthetic New Watch',
                                     'rest_separated',0.95,1,'synthetic reviewed fixture')],rules.schema)
        rules.unionByName(added).createOrReplaceTempView('swim_measurement_rules')
        materialize(rows,sources)
        after=spark.table('mart_swim_pace_monthly').first().asDict()
        assert (after['swims'],after['distance_m'],after['pace_s_per_100m'],after['swims_unverified']) == (3,3000,90,0)
        assert spark.table('mart_swim_measurement_review').count() == 0
        materialize(rows,sources)
        assert spark.table('mart_swim_pace_monthly').first().asDict() == after
        # Missing metadata, a new route, conflicting known-device timing, invalid and deduplicated inputs.
        rows=[activity(11,device=None),activity(12),activity(13,moving_time=2280),
              activity(14,moving_time=2500),activity(15,is_duplicate=True),activity(16,distance_km=0.0)]
        materialize(rows,['intervals','unknown','intervals','intervals','intervals','intervals'])
        actual={r.activity_id:r.swim_measurement_status for r in spark.table('stg_activities').collect()}
        assert actual == {11:'unverified',12:'unverified',13:'unverified',14:'invalid',16:'invalid'}, actual
        test=env.from_string((ROOT/'dbt/tests/assert_swim_measurement_contract.sql').read_text()).render()
        assert spark.sql(test).count() == 0
        print(json.dumps({'spark':spark.version,'fixture':'synthetic-only','legacy_ratio_only_pace':legacy,
                          'unreviewed_device_withheld_pace':before['pace_s_per_100m'],
                          'reviewed_device_pace':after['pace_s_per_100m'],
                          'preserved_swims':after['swims'],'preserved_distance_m':after['distance_m'],
                          'rerun_matches':True,'boundary_statuses_verified':len(actual),
                          'dbt_contract_violations':0},sort_keys=True))
    finally:
        spark.stop()


if __name__ == '__main__':
    main()
