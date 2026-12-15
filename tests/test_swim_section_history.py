import copy
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT/'scripts')]
from scripts import swim_fit, swim_sections
from scripts.swim_section_history import SectionCache, build_sections
from ingest.intervals import swim_files
from coach_contract import build_bundle


def example(day='2000-01-03', aid=1000000000124, extra=0):
    start = datetime.fromisoformat(day+'T00:00:00')
    utc = lambda t: (start+timedelta(seconds=t)).isoformat()+'Z'
    durations = [20.25+extra,22+extra,23+extra,10,28+extra,30+extra]
    offsets = [0,60,120,200,240,280]
    lengths = [{'message_index':i,'start_time':utc(t),'total_elapsed_time':duration,
                'total_timer_time':duration,'length_type':'active','swim_stroke':'freestyle','total_strokes':12}
               for i,(t,duration) in enumerate(zip(offsets,durations))]
    # Last two lengths are continuous in a native 50m lap.
    lengths[5]['start_time'] = utc(240+durations[4])
    lengths.append({'message_index':6,'start_time':utc(330),'total_elapsed_time':30,
                    'total_timer_time':30,'length_type':'idle'})
    laps = [{'message_index':i,'first_length_index':i,'num_lengths':1,'start_time':utc(offsets[i]),
             'total_elapsed_time':durations[i],'total_timer_time':durations[i],
             'total_distance':25,'swim_stroke':'freestyle'} for i in range(4)]
    laps.append({'message_index':4,'first_length_index':4,'num_lengths':2,'start_time':utc(240),
                 'total_elapsed_time':sum(durations[4:]),'total_timer_time':sum(durations[4:]),
                 'total_distance':50,'swim_stroke':'freestyle'})
    raw = {'id':aid,'start_date':utc(0),'start_date_local':day+'T09:00:00',
           '_intervals':{'id':f'i{aid-10**12}','source':'EXAMPLE_UPLOAD'},'laps':[]}
    row = {'activity_id':aid,'sport':'swimming','type':'Swim','name':'Synthetic',
           'distance_km':0.150,'moving_time':sum(durations),'elapsed_time':400,
           'average_speed':None,'average_heartrate':None,'is_indoor':False,
           'device_name':'Example Watch','pool_length_m':25,'swim_rest_included':False,
           'swim_measurement_status':'rest_separated','swim_session_type':None,'raw':raw}
    parsed = swim_fit.normalize_messages({'session':{'start_time':utc(0),'sport':'swimming','pool_length':25},
        'lengths':lengths,'laps':laps,'records':[{'timestamp':utc(i),'heart_rate':120+(i//10)%20} for i in range(401)]})
    return row,swim_sections.summarize(parsed)


def example_bundle():
    row,current = example()
    prior,old = example('2000-01-02',1000000000123,4)
    evidence = {row['activity_id']:current,prior['activity_id']:old}
    return build_bundle(row,row['raw'],[prior],[],run_id='synthetic',exported_at='synthetic',
                        swim_section_lookup=lambda r:evidence.get(r['activity_id']))


class SwimHistoryTests(unittest.TestCase):
    def setUp(self):
        self.row,self.current = example()
        self.prior,self.old = example('2000-01-02',1000000000123,4)
        self.evidence = {self.row['activity_id']:self.current,self.prior['activity_id']:self.old}

    def build(self, history=None):
        return build_sections(self.row,[self.prior] if history is None else history,
                              lambda r:self.evidence.get(r['activity_id']))

    def test_same_measurement_conditions_compare_latest_compatible_candidate(self):
        sections = self.build()
        self.assertEqual(len(sections['comparisons']),2)
        pair = next(p for p in sections['comparisons'] if p['previous_record']['distance_m']==25)
        self.assertEqual(pair['previous_record']['timer_seconds'],24.25)
        self.assertEqual(pair['previous_activity_id'],self.prior['activity_id'])
        self.assertEqual(pair['matching_activity_count'],1)
        self.assertEqual(sections['context_limit'],'menu_equipment_start_unconfirmed')
        self.assertTrue(sections['reviews'])
        self.assertEqual(len(sections['repetitions'][0]['records']),3)
        self.assertEqual(len(sections['unmeasured']),1)

    def test_not_fastest_historical_activity_and_future_is_excluded(self):
        older,e=example('2000-01-01',1000000000122,0)
        future,f=example('2000-01-04',1000000000125,0)
        self.evidence.update({older['activity_id']:e,future['activity_id']:f})
        result=self.build([older,self.prior,future,self.row])
        self.assertTrue(all(p['previous_activity_id']==self.prior['activity_id'] for p in result['comparisons']))
        self.assertTrue(all(p['matching_activity_count']==2 for p in result['comparisons']))

    def test_different_pool_device_source_measurement_and_session_do_not_match(self):
        for field,value in [('pool_length_m',50),('device_name','Other'),('swim_measurement_status','rest_included'),
                            ('swim_rest_included',True),('swim_session_type','lesson')]:
            old=copy.deepcopy(self.prior);old[field]=value
            self.assertEqual(self.build([old])['comparisons'],[],field)
        old=copy.deepcopy(self.prior);old['raw']['_intervals']['source']='OTHER_UPLOAD'
        self.assertEqual(self.build([old])['comparisons'],[])

    def test_old_timing_or_distance_basis_cannot_be_compared(self):
        for field,value in [('timing_basis','length_timer'),('distance_origins',['source'])]:
            old=copy.deepcopy(self.old)
            for c in old['candidates']:c[field]=value
            self.evidence[self.prior['activity_id']]=old
            self.assertEqual(self.build()['comparisons'],[])

    def test_history_boundary_and_duplicate_ids(self):
        self.prior['raw']['start_date_local']='1999-10-11T09:00:00'
        self.assertTrue(self.build([self.prior,self.prior])['comparisons'])  # exactly84 days
        self.prior['raw']['start_date_local']='1999-10-11T08:59:59'
        self.assertEqual(self.build()['comparisons'],[])

    def test_missing_target_cache_or_unknown_context_omits_feature(self):
        self.assertIsNone(build_sections(self.row,[self.prior],lambda _:None))
        for field,value in [('device_name',None),('pool_length_m',None),('swim_measurement_status',None),('swim_measurement_status','unverified')]:
            row=copy.deepcopy(self.row);row[field]=value
            self.assertIsNone(build_sections(row,[self.prior],lambda _:self.current))

    def test_low_hr_coverage_is_not_exported_as_measured_hr(self):
        for c in self.current['candidates']:c['heart_rate']['coverage_ratio']=0.5
        result=self.build()
        self.assertTrue(all(c['average_hr_bpm'] is None and c['max_hr_bpm'] is None for c in result['records']))

    def test_raw_gps_diary_and_source_arrays_never_reach_optional_contract(self):
        self.current['private_note']='secret'
        self.current['records']=[{'latitude':37,'longitude':127,'secret':'secret'}]
        for c in self.current['candidates']:c['position_lat']=37
        payload=json.dumps(self.build())
        for key in ('private_note','latitude','longitude','position_lat','heart_rate','peer_checks','secret'):
            self.assertNotIn(key,payload)

    def test_feature_opt_in_and_shared_fixture(self):
        old=build_bundle(self.row,self.row['raw'],[self.prior],[],run_id='synthetic',exported_at='synthetic')
        self.assertNotIn('swim_sections',old)
        fixture=json.loads((ROOT/'tests/fixtures/swim_sections_bundle.json').read_text())
        self.assertEqual(example_bundle(),fixture)


class CacheVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name)
        self.row,self.evidence=example()
        source_id=self.row['raw']['_intervals']['id']
        self.original,self.sidecar=swim_files.paths(self.base,{'id':source_id,'start_date_local':self.row['raw']['start_date_local']})
        content=b'synthetic provenance bytes'
        digest=hashlib.sha256(content).hexdigest()
        swim_files.atomic_write(self.original,content)
        self.data={'activity_id':self.row['activity_id'],'intervals_id':source_id,'parser_version':swim_fit.VERSION,
                   'source':{'sha256':digest},'section_evidence':self.evidence}
        swim_files.atomic_write(self.sidecar,json.dumps(self.data).encode())
        self.entry={'status':'ready','parser_version':swim_fit.VERSION,'evidence_version':swim_sections.VERSION,
                    'source_sha256':digest,'original_stamp':swim_files.stamp(self.original),'sidecar_stamp':swim_files.stamp(self.sidecar)}
        self.state={'swim_fit_files':{source_id:self.entry}}

    def get(self):return SectionCache(self.base,self.state).get(self.row)

    def rewrite(self):
        swim_files.atomic_write(self.sidecar,json.dumps(self.data).encode())
        self.entry['sidecar_stamp']=swim_files.stamp(self.sidecar)

    def test_ready_cache_and_memoization(self):
        cache=SectionCache(self.base,self.state)
        self.assertEqual(cache.get(self.row),self.evidence)
        self.sidecar.unlink()
        self.assertEqual(cache.get(self.row),self.evidence)  # one in-memory export snapshot

    def test_missing_bad_stale_and_wrong_version_cache_are_omitted(self):
        self.entry['status']='unavailable';self.assertIsNone(self.get())
        self.entry['status']='ready';self.entry['evidence_version']=999;self.assertIsNone(self.get())
        self.entry['evidence_version']=swim_sections.VERSION
        self.sidecar.write_text('bad JSON');self.assertIsNone(self.get())
        self.entry['sidecar_stamp']=swim_files.stamp(self.sidecar);self.assertIsNone(self.get())

    def test_hash_identity_pool_and_clock_mismatches_are_omitted(self):
        for mutation in ('hash','identity','pool','clock'):
            data=copy.deepcopy(self.data)
            if mutation=='hash':self.data['source']['sha256']='wrong'
            if mutation=='identity':self.data['activity_id']=1
            if mutation=='pool':self.data['section_evidence']['measurement_context']['pool_length_m']=50
            if mutation=='clock':self.data['section_evidence']['measurement_context']['start_utc']='2000-01-03T01:00:00Z'
            self.rewrite();self.assertIsNone(self.get(),mutation)
            self.data=data

    def test_original_mutation_is_detected_even_with_updated_stamp(self):
        self.original.write_bytes(b'changed')
        self.entry['original_stamp']=swim_files.stamp(self.original)
        self.assertIsNone(self.get())


if __name__=='__main__':unittest.main()
