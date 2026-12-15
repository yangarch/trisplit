"""Offline adapter tests; files are synthetic and confined to temporary dirs."""
import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts import review_cycling_sections as source


class LocalBackup(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.normalized=self.root/'activities/intervals/normalized'
        self.streams=self.root/'lakehouse/raw/streams'
        self.normalized.mkdir(parents=True)
        self.streams.mkdir(parents=True)
        self.activity={'id':1,'start_date':'2000-01-02T00:00:00Z',
                       'start_date_local':'2000-01-02T09:00:00',
                       'type':'VirtualRide','trainer':True,'elapsed_time':60,
                       'moving_time':60,'device_watts':True}
        self.write_activity(self.activity)
        self.stream={'activity_id':1,'streams':{
            'time':{'data':list(range(61))},'watts':{'data':[300]*61},
            'heartrate':{'data':[150]*61},'latlng':{'data':[[30,100]]*61}}}
        self.write_stream()

    def write_activity(self,a):
        (self.normalized/f"{a['id']}.json").write_text(json.dumps(a))

    def write_stream(self,name='2000-01-02_1.json.gz'):
        with gzip.open(self.streams/name,'wt') as f:json.dump(self.stream,f)

    def test_short_indoor_ride_is_selected_and_coordinates_stay_local(self):
        result=source.from_backup(self.root,1)
        self.assertTrue(result['cycling_sections']['is_indoor'])
        self.assertEqual(result['cycling_sections']['peak_power_windows'][-1]['average_watts'],300)
        self.assertNotIn('latlng',json.dumps(result))

    def test_missing_stream_preserves_explicit_unavailability(self):
        (self.streams/'2000-01-02_1.json.gz').unlink()
        r=source.from_backup(self.root,1)
        self.assertFalse(r['source']['stream_available'])
        self.assertEqual(r['cycling_sections']['quality']['power_coverage'],0)

    def test_stream_identity_and_duplicate_files_rejected(self):
        self.stream['activity_id']=2
        self.write_stream()
        with self.assertRaisesRegex(ValueError,'identity'):source.from_backup(self.root,1)
        self.write_stream('another_1.json.gz')
        with self.assertRaisesRegex(ValueError,'Ambiguous'):source.from_backup(self.root,1)

    def test_noncanonical_overlapping_activity_is_not_analyzed(self):
        self.write_activity({**self.activity,'id':2,'elapsed_time':120,'moving_time':120})
        with self.assertRaisesRegex(ValueError,'canonical'):source.from_backup(self.root,1)

    def test_cli_saves_private_new_file_without_overwrite(self):
        script=Path(source.__file__)
        out=self.root/'sections.json'
        args=[sys.executable,str(script),'--root',str(self.root),'--target-id','1','--out',str(out)]
        run=subprocess.run(args,capture_output=True,text=True)
        self.assertEqual(run.returncode,0,run.stderr)
        self.assertEqual(out.stat().st_mode & 0o777,0o600)
        before=out.read_bytes()
        run=subprocess.run(args,capture_output=True,text=True)
        self.assertNotEqual(run.returncode,0)
        self.assertEqual(out.read_bytes(),before)

    def test_cli_refuses_health_output_in_public_repo(self):
        repo=Path(source.__file__).resolve().parents[1]
        out=repo/'cycling-sections'/'must-not-exist.json'
        run=subprocess.run([sys.executable,str(source.__file__),'--root',str(self.root),
                            '--target-id','1','--out',str(out)],capture_output=True,text=True)
        self.assertNotEqual(run.returncode,0)
        self.assertIn('outside',run.stderr)
        self.assertFalse(out.exists())


if __name__=='__main__':unittest.main()
