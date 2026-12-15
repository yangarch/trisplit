"""Review gates catch the reported regression and preserve necessary distinctions."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from check_report_copy import check_source, require_review
import build_html


class ReportCopyTests(unittest.TestCase):
    def test_reported_phrase_fails_the_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'copy.py'
            path.write_text("COPY = '오늘을 끝으로 7일씩 나눈 구간입니다. 막대 길이는 같은 시간 척도이며, 요일별 주간 집계와 다릅니다.'")
            result = subprocess.run([sys.executable, str(ROOT/'scripts/check_report_copy.py'),str(path)], capture_output=True,text=True)
            self.assertEqual(result.returncode,1)
            self.assertIn('대조·해명 검토 필요',result.stderr)

    def test_positive_definition_passes(self):
        self.assertEqual(check_source("COPY = '오늘을 끝으로 7일씩 나눈 구간입니다.'",{}),[])

    def test_necessary_contrast_needs_an_exact_review_and_reason(self):
        text = '예상 도착 시간은 예약 확정 시간이 아닙니다.'
        source = 'COPY = ' + repr(text)
        self.assertTrue(check_source(source,{}))
        self.assertTrue(check_source(source,{text:''}))
        self.assertEqual(check_source(source,{text:'두 시각을 혼동하면 예약을 놓치므로 구별이 필요함'}),[])
        self.assertTrue(check_source(source.replace('예상 도착','예상 출발'),{text:'두 시각 구별'}))

    def test_comments_and_docstrings_are_not_product_copy(self):
        self.assertEqual(check_source("'''요일별 주간 집계와 다릅니다.'''\n# COPY = '요일별 주간 집계와 다릅니다.'",{}),[])

    def test_actual_copy_and_build_entrypoint_use_the_gate(self):
        require_review()
        with patch.object(sys, 'argv', ['build_html.py']), patch('check_report_copy.require_review', side_effect=ValueError('unreviewed copy')):
            with self.assertRaisesRegex(ValueError, 'unreviewed copy'):
                build_html.main()



if __name__ == '__main__':
    unittest.main()
