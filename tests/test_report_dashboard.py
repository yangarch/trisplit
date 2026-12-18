"""Report period boundaries, missing measurements and public HTML safety."""
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import report_dashboard as report
from build_html import head

TODAY = date(2026, 12, 14)


def activity(offset=0, **extra):
    return dict(sport='cycling', start_date_key=TODAY-timedelta(days=offset),
                start_ts_utc=f'2026-12-{14-offset:02}T00:00:00' if offset<14 else '',
                elapsed_time=3600, moving_time=1800, distance_km=20,
                name='Synthetic ride', is_indoor=False, **extra)


class Structure(HTMLParser):
    def __init__(self, text):
        super().__init__(); self.tags=[]; self.feed(text)
    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class DashboardTests(unittest.TestCase):
    def test_windows_cover_exactly_56_dates_with_no_future_and_no_overlap(self):
        rows=[activity(i) for i in range(-1,57)]
        data=report.summarize(rows,TODAY)
        self.assertEqual([w['records'] for w in data['windows']], [7]*8)
        self.assertEqual(data['current']['start'],date(2026,12,8))
        self.assertEqual(data['previous']['end'],date(2026,12,7))
        self.assertEqual(data['previous']['start'],date(2026,12,1))
        self.assertEqual(data['windows'][0]['start'],date(2026,10,20))

    def test_split_files_count_once_as_a_day_and_twice_as_records(self):
        data=report.summarize([activity(),activity()],TODAY)
        self.assertEqual(data['current']['days'],1)
        self.assertEqual(data['current']['records'],2)
        self.assertEqual(data['current']['seconds'],7200)

    def test_common_duration_is_elapsed_not_moving_and_other_sports_excluded(self):
        swim={**activity(), 'sport':'swimming','elapsed_time':2700,'moving_time':900}
        walk={**activity(),'sport':'walking','elapsed_time':9000}
        data=report.summarize([swim,walk],TODAY)
        self.assertEqual(data['current']['seconds'],2700)
        self.assertEqual(data['current']['records'],1)

    def test_missing_is_not_zero_and_partial_totals_cannot_claim_a_change(self):
        missing={**activity(),'elapsed_time':None}
        zero={**activity(),'elapsed_time':0}
        self.assertIsNone(report.volume([missing])['seconds'])
        self.assertEqual(report.volume([zero])['seconds'],0)
        data=report.summarize([missing,zero,activity(7)],TODAY)
        self.assertIn('측정값이 없어 비교할 수 없음',report.comparison(data))
        self.assertIn('시간 미기록 1건 제외',report.comparison(data))

    def test_empty_and_no_previous_period_are_explicit(self):
        empty=report.render([],[],None,TODAY)
        self.assertIn('최근 7일의 세 종목 기록이 없습니다',empty)
        self.assertIn('변화 없음',empty)
        data=report.summarize([activity()],TODAY)
        self.assertIn('직전 기록 없음',report.comparison(data))
        self.assertNotIn('inf%',report.comparison(data))

    def test_swimming_pace_labels_keep_the_time_basis(self):
        swim={**activity(),'sport':'swimming','distance_km':1,'moving_time':1800}
        self.assertEqual(report.activity_metric({**swim,'swim_measurement_status':'rest_included'}),'3:00/100m · 휴식 포함')
        self.assertEqual(report.activity_metric({**swim,'swim_measurement_status':'rest_separated'}),'휴식 제외 30분 0초 · 3:00/100m')
        self.assertIn('기준 확인',report.activity_metric({**swim,'swim_measurement_status':'unverified'}))

    def test_active_swim_duration_uses_recorded_seconds_alongside_elapsed_and_pace(self):
        swim={**activity(), 'sport':'swimming', 'name':'Synthetic swim',
              'distance_km':.8, 'elapsed_time':2700, 'moving_time':983,
              'swim_measurement_status':'rest_separated'}
        body=report.recent_activities(report.summarize([swim],TODAY))
        self.assertIn('800m · 전체 45분',body)
        self.assertIn('휴식 제외 16분 23초 · 2:03/100m',body)
        for status in ('rest_included','unverified','invalid'):
            metric=report.activity_metric({**swim,'swim_measurement_status':status})
            self.assertNotIn('휴식 제외',metric)
        self.assertEqual(report.activity_metric({**swim,'moving_time':None}),'페이스 미기록')

    def test_latest_ride_uses_activity_time_even_after_a_swim_or_run(self):
        latest={**activity(1), 'activity_id':2, 'name':'Newest ride', 'start_ts_utc':'2026-12-13T12:00:00'}
        earlier={**activity(1), 'activity_id':3, 'name':'Older ride', 'start_ts_utc':'2026-12-13T08:00:00'}
        swim={**activity(), 'activity_id':4, 'sport':'swimming', 'name':'Later swim'}
        run={**activity(), 'activity_id':5, 'sport':'running', 'name':'Later run'}
        body=report.render([swim,earlier,run,latest],[],None,TODAY,'https://coach.example/dashboard')
        self.assertIn('가장 최근 라이딩',body)
        self.assertLess(body.index('Newest ride'),body.index('최근 7일의 변화'))
        self.assertIn('https://coach.example/api/report-commentary/2',body)
        self.assertIn("credentials: 'include'",body)
        self.assertIn("textContent = result.text",body)
        self.assertIn('https://coach.example/login?next=report',body)
        for aid in (3,4,5):
            self.assertNotIn(f'api/report-commentary/{aid}',body)
        for name in ('Later swim','Later run'):
            self.assertIn(name,body)
        no_rides=report.render([swim,run],[],None,TODAY,'https://coach.example/dashboard')
        self.assertNotIn('api/report-commentary/',no_rides)

    def test_public_html_escapes_names_and_keeps_today_warning_and_history_links(self):
        row={**activity(),'name':'<script>alert("x")</script>'}
        body=report.render([row],[],{'ride_date':date(2026,9,12)},TODAY)
        self.assertNotIn('<script>',body)
        self.assertIn('&lt;script&gt;',body)
        self.assertIn('오늘은 진행 중',body)
        self.assertIn('2026-09-12',body)
        self.assertIn('93일 전',body)
        tags=Structure(''.join(head('Synthetic report','now','synthetic'))+body).tags
        self.assertTrue(any(t=='html' and a.get('lang')=='ko' for t,a in tags))
        self.assertTrue(any(t=='main' for t,a in tags))
        self.assertTrue(any(t=='a' and a.get('href')=='analysis.html' for t,a in tags))
        self.assertFalse(any(t=='table' for t,a in tags))


if __name__ == '__main__':
    unittest.main()
