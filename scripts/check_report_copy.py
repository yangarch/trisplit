"""Require explicit review of contrast/explanatory phrasing in authored UI copy.

This identifies candidates, not semantic redundancy. A necessary distinction can
be retained with an exact literal and a reason in config/report_copy_reviews.json.
Only Python string literals are checked, never comments or activity titles/data.
"""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / 'scripts/report_dashboard.py'
REVIEWS = ROOT / 'config/report_copy_reviews.json'
PATTERN = re.compile(r'(?:이|가)\s+아니라|아닙니다|(?:뜻|의미)하지\s+않습니다|(?:와|과)\s+다릅니다')


def check_source(source, reviews):
    findings = []
    used = set()
    tree = ast.parse(source)
    docstrings = {id(node.value) for node in ast.walk(tree)
                  if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                  and isinstance(node.value.value, str)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str) or id(node) in docstrings:
            continue
        text = node.value
        if not PATTERN.search(text):
            continue
        reason = reviews.get(text)
        if isinstance(reason, str) and reason.strip():
            used.add(text)
        else:
            findings.append((node.lineno, f'대조·해명 검토 필요: {text!r}. 앞 문장만으로 충분하면 삭제하고, 판단에 필요한 구별이면 정확한 문구와 이유를 검토 목록에 남기세요.'))
    for text in reviews.keys() - used:
        findings.append((0, f'사용하지 않는 문구 검토 기록: {text!r}. 문구가 바뀌면 다시 검토하세요.'))
    return findings


def require_review(target=TARGET, reviews_path=REVIEWS):
    reviews = json.loads(reviews_path.read_text())
    findings = check_source(target.read_text(), reviews)
    if findings:
        raise ValueError('\n'.join(f'{target}:{line}: {message}' for line, message in findings))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', nargs='?', type=Path, default=TARGET)
    parser.add_argument('--reviews', type=Path, default=REVIEWS)
    args = parser.parse_args()
    try:
        require_review(args.target, args.reviews)
    except (ValueError, OSError, SyntaxError) as exc:
        parser.exit(1, f'{exc}\n')
    print('미검토 대조·해명 문구 없음')


if __name__ == '__main__':
    main()
