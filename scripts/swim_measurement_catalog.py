#!/usr/bin/env python3
"""Render a small measurement catalog from the runtime registry and dbt graph."""
from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / 'dbt/seeds/swim_measurement_rules.csv'


def rules(path=REGISTRY):
    with path.open() as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != ['rule_id','collection_source','device_name','time_basis',
                                  'ratio_threshold','rule_version','evidence']:
            raise ValueError('Unexpected measurement registry columns')
        result = list(reader)
    ids, pairs = set(), set()
    for r in result:
        pair = (r['collection_source'], r['device_name'])
        if (r['rule_id'] in ids or pair in pairs or not all(r.values())
            or r['collection_source'] not in ('strava','intervals')
            or r['time_basis'] not in ('rest_separated','rest_included')
            or not 0 < float(r['ratio_threshold']) < 1
            or int(r['rule_version']) < 1):
            raise ValueError('Invalid or ambiguous measurement rule; review source, device, basis and version')
        ids.add(r['rule_id']); pairs.add(pair)
    return result


def graph():
    return {p.stem: set(re.findall(r"\bref\(['\"]([^'\"]+)['\"]\)", p.read_text()))
            for p in (ROOT / 'dbt/models').rglob('*.sql')}


def descendants(start='stg_activities'):
    edges = graph()
    found = {start}
    while True:
        expanded = found | {name for name, parents in edges.items() if parents & found}
        if expanded == found:
            return sorted(found - {start})
        found = expanded


def render():
    lines = ['# 수영 측정 기준 카탈로그', '',
             '생성 원본: `dbt/seeds/swim_measurement_rules.csv`와 현재 dbt `ref()` 의존관계.', '',
             '| 데이터 | 의미·단위 |', '|---|---|',
             '| 활동 키 | 기존 numeric activity_id, 중복 제외 후 활동 1건당 1행 |',
             '| collection_source | Bronze 수집 파일 경로에서 식별한 strava / intervals / unknown. 파일 경로는 외부 입력에 내보내지 않음 |',
             '| device_name | 원천 장비명. 소스·장비의 정확한 조합으로 규칙 선택 |',
             '| moving_time / elapsed_time | 원천 기록 시간, 초. moving_time의 휴식 포함 의미는 장비·수집 경로별 확인 |',
             '| distance_km / distance_m | 정규화된 km / 월별 집계 m |',
             '| pace_s_per_100m | 초/100m. 월별 값은 검토된 휴식 분리 기록의 시간 합 ÷ 거리 합 × 100 |',
             '| swim_measurement_status | rest_separated / rest_included / unverified / invalid; 다른 종목은 not_applicable |',
             '| rule_id / rule_version | 적용 기준과 변경 이력을 추적. 실제 출력 컬럼은 swim_measurement_rule_id / swim_measurement_rule_version |', '',
             '관리: 개인 프로젝트 유지관리자. 변경 시 근거·버전을 갱신하고 원본을 보존한 채 재집계한다.', '',
             '## 검토된 장비·수집 경로', '',
             '| 규칙 | 경로 | 장비 | 시간 기준 | 비율 경계 | 버전 |', '|---|---|---|---|---:|---:|']
    for r in rules():
        lines.append('| ' + ' | '.join(r[k] for k in ['rule_id','collection_source','device_name','time_basis','ratio_threshold','rule_version']) + ' |')
    lines += ['', '브랜드 전체나 새 모델에 자동 적용하지 않는다. 등록된 장비라도 시간 비율이 기준과 충돌하면 unverified로 남긴다.', '',
              '## 변경 영향', '',
              '`bronze.activities`의 수집 경로 + `silver.activities` + 규칙 → `stg_activities`', '',
              '아래는 stg_activities에서 도달 가능한 현재 dbt 모델이다. 측정 기준 변경 시 검토할 후보이며 모든 수치가 바뀐다는 뜻은 아니다.', '']
    lines += [f'- `{name}`' for name in descendants()]
    lines += ['', '직접 소비 경로:', '',
              '- mart_swim_pace_monthly → build_report.py의 월별 페이스·반영/보류 건수',
              '- mart_swim_measurement_review → build_report.py / build_html.py의 확인 목록',
              '- mart_activity_feed → MD/HTML 최근 운동, export_coach.py → coach의 비교 후보·수영 근거', '',
              '기준 미확인 기록은 거리·횟수에 유지한다. 월별 비교 페이스와 코치 비교에서는 보류하며, 원천 기록 시간을 휴식 포함 시간으로 확정하지 않는다.', '']
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out', type=Path, default=ROOT / 'docs/swim-measurement-catalog.md')
    ap.add_argument('--check', action='store_true')
    args = ap.parse_args()
    content = render()
    if args.check:
        if not args.out.exists() or args.out.read_text() != content:
            raise SystemExit('Measurement catalog is stale; run scripts/swim_measurement_catalog.py')
    else:
        args.out.write_text(content)
    print('Measurement registry and catalog verified')


if __name__ == '__main__':
    main()
