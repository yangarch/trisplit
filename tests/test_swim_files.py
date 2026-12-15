from contextlib import redirect_stdout
import copy
from datetime import datetime, timedelta, timezone
import gzip
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ingest.intervals import fetch, swim_files
from test_swim_fit import fit_bytes

NOW = datetime(2000, 1, 3, tzinfo=timezone.utc)
ACTIVITY = {'id': 'i123', 'name': 'Synthetic', 'type': 'Swim',
            'start_date_local': '2000-01-02T07:00:00', 'start_date': '2000-01-01T22:00:00Z',
            'distance': 25, 'elapsed_time': 30, 'moving_time': 25}
DECODED = {'session': {'start_time': '2000-01-01T22:00:00Z', 'sport': 'swimming', 'pool_length': 25},
           'lengths': [], 'laps': [], 'records': []}


class SwimCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.state = {'seen': {'i123': 'existing'}, 'swim_laps_version': {'i123': 1}}
        self.download = Mock(return_value=fit_bytes())
        self.addCleanup(patch.stopall)
        patch.object(swim_files, 'decoder_available', return_value=True).start()
        patch.object(swim_files.swim_fit, 'decode_fit', return_value=DECODED).start()

    def sync(self, **kwargs):
        return swim_files.sync([ACTIVITY], self.base, self.state, self.download, now=NOW, **kwargs)

    def test_first_run_and_retry_use_cache_without_changing_seen(self):
        save = Mock()
        self.assertEqual(self.sync(save=save)['ready'], 1)
        original, sidecar = swim_files.paths(self.base, ACTIVITY)
        self.assertEqual(original.read_bytes(), fit_bytes())
        result = json.loads(sidecar.read_text())
        self.assertEqual(result['activity_id'], 1000000000123)
        self.assertFalse(self.state['swim_fit_files']['i123']['has_lengths'])
        self.assertEqual(original.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sidecar.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.sync()['attempted'], 0)
        self.assertEqual(self.download.call_count, 1)
        self.assertEqual(self.state['seen'], {'i123': 'existing'})
        self.assertEqual(self.state['swim_laps_version'], {'i123': 1})
        save.assert_called_once()

    def test_existing_original_without_state_is_parsed_locally(self):
        original, _ = swim_files.paths(self.base, ACTIVITY)
        swim_files.atomic_write(original, fit_bytes())
        self.assertEqual(self.sync()['ready'], 1)
        self.download.assert_not_called()

    def test_parser_version_change_rebuilds_locally(self):
        self.sync()
        with patch.object(swim_files.swim_fit, 'VERSION', 2):
            self.assertEqual(self.sync()['ready'], 1)
            self.assertEqual(self.state['swim_fit_files']['i123']['parser_version'], 2)
        self.assertEqual(self.download.call_count, 1)

    def test_missing_or_modified_sidecar_is_repaired_without_download(self):
        self.sync()
        _, sidecar = swim_files.paths(self.base, ACTIVITY)
        sidecar.unlink()
        self.assertEqual(self.sync()['ready'], 1)
        sidecar.write_text('broken')
        self.assertEqual(self.sync()['ready'], 1)
        self.assertIn('schema_version', json.loads(sidecar.read_text()))
        self.assertEqual(self.download.call_count, 1)

    def test_missing_original_is_downloaded_again(self):
        self.sync()
        original, _ = swim_files.paths(self.base, ACTIVITY)
        original.unlink()
        self.assertEqual(self.sync()['ready'], 1)
        self.assertEqual(self.download.call_count, 2)

    def test_bad_cached_fit_is_repaired_once(self):
        original, _ = swim_files.paths(self.base, ACTIVITY)
        swim_files.atomic_write(original, b'broken')
        with patch.object(swim_files.swim_fit, 'decode_fit', side_effect=[swim_files.swim_fit.SwimFitError('bad CRC'), DECODED]):
            self.assertEqual(self.sync()['ready'], 1)
        self.assertEqual(original.read_bytes(), fit_bytes())
        self.download.assert_called_once_with('i123')

    def test_failed_refresh_preserves_both_existing_artifacts(self):
        self.sync()
        original, sidecar = swim_files.paths(self.base, ACTIVITY)
        before = (original.read_bytes(), sidecar.read_bytes())
        self.download.side_effect = swim_files.SwimFileError('http_403', 86400)
        self.assertEqual(self.sync(refresh=True)['failed'], 1)
        self.assertEqual((original.read_bytes(), sidecar.read_bytes()), before)
        self.assertEqual(self.state['swim_fit_files']['i123']['status'], 'unavailable')

    def test_downloaded_parse_failure_does_not_replace_valid_cache(self):
        self.sync()
        original, sidecar = swim_files.paths(self.base, ACTIVITY)
        before = (original.read_bytes(), sidecar.read_bytes())
        with patch.object(swim_files.swim_fit, 'decode_fit', side_effect=swim_files.swim_fit.SwimFitError('bad CRC')):
            self.assertEqual(self.sync(refresh=True)['failed'], 1)
        self.assertEqual((original.read_bytes(), sidecar.read_bytes()), before)
        self.assertEqual(self.state['swim_fit_files']['i123']['failure_code'], 'parse_failed')

    def test_explicit_reprocess_uses_local_file_but_refresh_downloads(self):
        self.sync()
        self.assertEqual(self.sync(reprocess=True)['ready'], 1)
        self.assertEqual(self.download.call_count, 1)
        self.assertEqual(self.sync(refresh=True)['ready'], 1)
        self.assertEqual(self.download.call_count, 2)

    def test_non_fit_failure_keeps_seen_and_retries_after_delay(self):
        self.download.side_effect = swim_files.SwimFileError('not_fit', 86400)
        self.sync()
        self.assertEqual(self.sync()['attempted'], 0)
        self.assertFalse((self.base / 'original-files').exists())
        self.assertEqual(self.state['seen'], {'i123': 'existing'})
        swim_files.sync([ACTIVITY], self.base, self.state, self.download, now=NOW + timedelta(days=1))
        self.assertEqual(self.download.call_count, 2)

    def test_global_rate_limit_blocks_other_ids_until_retry_after(self):
        activities = [ACTIVITY, {**ACTIVITY, 'id': 'i124'}]
        self.download.side_effect = swim_files.SwimFileError('rate_limited', 600)
        result = swim_files.sync(activities, self.base, self.state, self.download, now=NOW)
        self.assertEqual(result['attempted'], 1)
        result = swim_files.sync(activities, self.base, self.state, self.download, now=NOW + timedelta(seconds=599))
        self.assertTrue(result['cooldown'])
        self.assertEqual(self.download.call_count, 1)

    def test_file_permission_failure_does_not_block_other_activity(self):
        self.download.side_effect = [swim_files.SwimFileError('http_403', 86400), fit_bytes()]
        result = swim_files.sync([ACTIVITY, {**ACTIVITY, 'id': 'i124'}], self.base, self.state, self.download, now=NOW)
        self.assertEqual(result['attempted'], 2)
        self.assertEqual(result['failed'], 1)
        self.assertEqual(result['ready'], 1)
        self.assertNotIn('swim_fit_retry_at', self.state)

    def test_limit_covers_newest_then_remaining_without_other_sports(self):
        activities = [ACTIVITY, {**ACTIVITY, 'id': 'i124'}, {**ACTIVITY, 'id': 'i125', 'type': 'Ride'}]
        for _ in range(2):
            result = swim_files.sync(activities, self.base, self.state, self.download, now=NOW, limit=1)
            self.assertEqual(result['attempted'], 1)
        self.assertEqual({c.args[0] for c in self.download.call_args_list}, {'i123', 'i124'})

    def test_dry_run_does_not_write_state_or_files(self):
        before = copy.deepcopy(self.state)
        self.assertEqual(self.sync(dry=True)['pending'], 1)
        self.assertEqual(self.state, before)
        self.assertEqual(list(self.base.iterdir()), [])
        self.download.assert_not_called()

    def test_decoder_missing_does_not_download(self):
        with patch.object(swim_files, 'decoder_available', return_value=False):
            self.assertEqual(self.sync()['failed'], 1)
        self.download.assert_not_called()
        self.assertEqual(self.state['swim_fit_files']['i123']['failure_code'], 'decoder_unavailable')

    def test_sidecar_write_failure_reuses_download_after_recovery(self):
        replace = swim_files.os.replace
        def interrupt(source, target):
            if target.parent.name == 'swim-sections':
                raise OSError('simulated disk error')
            return replace(source, target)
        with patch.object(swim_files.os, 'replace', side_effect=interrupt):
            self.assertEqual(self.sync()['failed'], 1)
        original, sidecar = swim_files.paths(self.base, ACTIVITY)
        self.assertTrue(original.is_file())
        self.assertFalse(sidecar.exists())
        self.assertEqual(list(sidecar.parent.iterdir()), [])
        self.assertEqual(self.sync(reprocess=True)['ready'], 1)
        self.assertEqual(self.download.call_count, 1)

    def test_bad_path_metadata_does_not_escape_private_folder(self):
        for activity in ({**ACTIVITY, 'id': '../secret'}, {**ACTIVITY, 'start_date_local': '../../secret'}):
            with self.assertRaises(swim_files.SwimFileError):
                swim_files.paths(self.base, activity)


class DownloadTests(unittest.TestCase):
    def request(self, response):
        opener = Mock()
        opener.open.return_value = io.BytesIO(response)
        with patch.object(swim_files.urllib.request, 'build_opener', return_value=opener):
            data = swim_files.download_file('https://intervals.icu/api/v1/activity/i1/file', {'Authorization': 'secret'})
        req = opener.open.call_args.args[0]
        self.assertEqual(req.get_header('Authorization'), 'secret')
        return data

    def test_raw_and_gzip_fit(self):
        self.assertEqual(self.request(fit_bytes()), fit_bytes())
        self.assertEqual(self.request(gzip.compress(fit_bytes())), fit_bytes())

    def test_non_fit_bad_gzip_and_oversized_expansion(self):
        for value, code in [(b'<html>secret</html>', 'not_fit'), (b'\x1f\x8bgarbage', 'invalid_gzip')]:
            with self.assertRaisesRegex(swim_files.SwimFileError, code):
                self.request(value)
        with patch.object(swim_files, 'MAX_FILE_BYTES', 100):
            with self.assertRaisesRegex(swim_files.SwimFileError, 'file_too_large'):
                self.request(gzip.compress(b'A' * 101))

    def test_http_errors_have_sanitized_codes_and_no_body(self):
        opener = Mock()
        for status in (401, 403, 404, 429, 503):
            opener.open.side_effect = urllib.error.HTTPError('https://example.invalid/private', status, 'secret', {'Retry-After': '120'}, io.BytesIO(b'secret'))
            with patch.object(swim_files.urllib.request, 'build_opener', return_value=opener):
                with self.assertRaises(swim_files.SwimFileError) as exc:
                    swim_files.download_file('https://intervals.icu/api/v1/activity/i1/file', {})
            self.assertNotIn('secret', str(exc.exception))
            if status == 429:
                self.assertEqual(exc.exception.retry_s, 120)

    def test_network_and_truncated_responses_are_retryable(self):
        from http.client import IncompleteRead
        opener = Mock()
        for error in (urllib.error.URLError('private detail'), ConnectionResetError('private detail'), IncompleteRead(b'private detail')):
            opener.open.side_effect = error
            with patch.object(swim_files.urllib.request, 'build_opener', return_value=opener):
                with self.assertRaisesRegex(swim_files.SwimFileError, '^network_error$'):
                    swim_files.download_file('https://intervals.icu/api/v1/activity/i1/file', {})

    def test_cross_origin_redirect_refused(self):
        req = urllib.request.Request('https://intervals.icu/api/v1/activity/i1/file', headers={'Authorization': 'secret'})
        with self.assertRaisesRegex(swim_files.SwimFileError, 'unsafe_redirect'):
            swim_files.SameOriginRedirect().redirect_request(req, None, 302, '', {}, 'https://other.invalid/file')

    def test_atomic_failure_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'state.json'
            swim_files.atomic_write(path, b'previous')
            with patch.object(swim_files.os, 'replace', side_effect=OSError('interrupted')):
                with self.assertRaises(OSError):
                    swim_files.atomic_write(path, b'next')
            self.assertEqual(path.read_bytes(), b'previous')
            self.assertEqual(list(path.parent.iterdir()), [path])


class CollectorIntegrationTests(unittest.TestCase):
    def test_failed_fit_does_not_block_base_collection_or_repeat_base_work(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            def get(path):
                if path.startswith('/athlete/'):
                    return [ACTIVITY]
                return {**ACTIVITY, 'icu_intervals': []}
            args = SimpleNamespace(refresh=False, dry=False, swim_fit=True)
            with patch.multiple(fetch, RAW_DIR=base/'raw', NORM_DIR=base/'norm', STREAMS_DIR=base/'streams', STATE_PATH=base/'state.json', CUTOVER='2000-01-01'), patch.object(fetch, 'get', side_effect=get), patch.object(fetch.time, 'sleep'), patch.object(swim_files, 'decoder_available', return_value=True), patch.object(fetch, 'download_swim_fit', side_effect=swim_files.SwimFileError('http_403', 86400)) as download:
                for expected in ('NEW=1', 'NEW=0'):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        self.assertEqual(fetch.cmd_sync(args), 0)
                    self.assertEqual(output.getvalue().splitlines()[-1], expected)
                state = fetch.load_state()
                self.assertIn('i123', state['seen'])
                self.assertEqual(state['swim_laps_version']['i123'], 1)
                self.assertTrue((base/'norm/2000-01-02_1000000000123.json').is_file())
                self.assertEqual(download.call_count, 1)

    @unittest.skipUnless(importlib.util.find_spec('fitparse'), 'optional FIT decoder not installed')
    def test_cache_only_upgrade_keeps_new_zero_with_actual_synthetic_fit(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            args = SimpleNamespace(refresh=False, dry=False, swim_fit=True)
            with patch.multiple(fetch, RAW_DIR=base/'raw', NORM_DIR=base/'norm', STREAMS_DIR=base/'streams', STATE_PATH=base/'state.json', CUTOVER='2000-01-01'), patch.object(fetch, 'get', return_value=[ACTIVITY]) as get, patch.object(fetch, 'download_swim_fit', return_value=fit_bytes()) as download:
                fetch.save_state({'seen': {'i123': fetch.fingerprint(ACTIVITY)}, 'swim_laps_version': {'i123': 1}})
                for _ in range(2):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        fetch.cmd_sync(args)
                    self.assertEqual(output.getvalue().splitlines()[-1], 'NEW=0')
                self.assertEqual(get.call_count, 2)  # List only, no detail/stream recollection.
                self.assertEqual(download.call_count, 1)
                result = json.loads((base/'swim-sections/2000-01-02_1000000000123.json').read_text())
                self.assertEqual(result['lengths'][0]['timer_s'], 22.25)


if __name__ == '__main__':
    unittest.main()
