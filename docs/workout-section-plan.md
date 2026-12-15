# 운동 내부 구간 분석 — 단계별 구현

상태: 수영1~5단계, 자전거6~7단계와 선택적 코치 연결 구현. 설치별 실제 운영 상태는 개인 작업 공간의 STATUS.md와 ops/project-consolidation-plan.md에서 확인한다.

목표는 이번 운동의 주요 노력 구간을 찾아 같은 조건의 과거 구간과 비교하는 것이다.
전체 운동 요약에 구간 근거를 추가한다. 실제 사용자 데이터와 확인 결과는 개인 작업 공간에 둔다.

## 작은 작업 단위

| 순서 | 구현 범위 | 완료 기준 |
|---|---|---|
| 1 | 로컬 FIT 수영 파서와 합성 회귀 검사 | Length·Lap·Record를 연결하고 소수 초·영법·거리 누락·심박 공백을 보존. 외부 호출 없이 실행 |
| 2 | 기존 수집기에 원본 FIT 캐시와 재처리 연결 | 기존 collector만 사용. 원본 부재·비FIT·권한 오류에도 기존 분석 유지. 재실행 중복 방지 |
| 3 | 영법·거리별 후보와 심박 계산 | 25/50m 후보, 반복 구간, 거리 미측정 구간. 감지 이상 후보는 최고기록 확정 보류 |
| 4 | 과거 비교 및 코치 계약 확장 | 활동 이전 최대84일, 기기/경로·풀 길이·영법·거리·시간 기준 비교. 선택적 필드와 기존 입력 호환 |
| 5 | 비공개 재생 비교 후 알림 반영 | 실제 사례 수치 대조, 근거 추적, 기존 발송 이력 보존. receiver → producer 배포 |
| 6 | 자전거 인터벌·업힐 | 짧은 파워 노력/회복 및 경사 구간. 기존 pacing 코드 재사용, 결측·내리막·정지 경계 검사 |
| 7 | 동일 세그먼트 이력 | 시작·끝·방향, 경로 오차·표본 간격 검증. 같은 경로 후보와 확정 세그먼트를 구별 |

1번은 `scripts/swim_fit.py`, `tests/test_swim_fit.py`에 구현했다.
디코더는 선택 의존성 `requirements-fit.txt`의 fitparse1.2.0(MIT)을 사용한다.
2번은 `ingest/intervals/swim_files.py`와 기존 `fetch.py sync`에 연결했다.
호스트 requirements와 Airflow 이미지에 디코더를 추가하고 기본 비활성 플래그를 제공한다.
동작·재시도·재처리 방법은 [FIT 캐시](swim-file-cache.md)에 정리했다.
3번은 `scripts/swim_sections.py`에 구현하고 선택적 캐시에 연결했다.
후보·검토 규칙과 반복/심박 기준은 [수영 구간 근거](swim-section-evidence.md)에 정리했다.
4번의 과거 비교와 수신/생산자 계약은 [수영 구간 전달](swim-section-handoff.md)에 정리했다.
6번은 `scripts/cycling_sections.py`와 기존 백업을 읽는 `scripts/review_cycling_sections.py`에 구현했다.
짧은 실내 기록, 파워 노력/지속 출력/후속 저출력과 업힐의 기준은 [자전거 구간 근거](cycling-section-evidence.md)에 정리했다.
7번의 경로 기반 비교와 exporter/코치 계약은 [자전거 구간 전달](cycling-section-handoff.md)에 정리했다.
파서는 바이너리 디코딩과 구간 정규화를 분리해 합성 메시지로 경계 조건을 검사한다.
현재 문서의 예시는 파서 입력/출력 설계용이며 코치가 받는 운영 계약은 아니다.

## 연결 위치

- 수집: `ingest/intervals/fetch.py`. 기존 collector에 확장하며 코치에 poller를 만들지 않는다.
- 기존 랩: `normalize_laps`의 정수 초·거리 누락 처리에 손실이 있으므로 새 구간 자료에서 보존한다.
  기존 `laps` 계약 변경과 집계 재산출은 별도 회귀 검토 후 수행한다.
- 근거/입력: `scripts/coach_evidence.py`, `scripts/coach_contract.py`, `scripts/export_coach.py`.
- 자전거: `scripts/pacing_review.py`, `scripts/review_pacing.py`의 시간창·경로 비교를 재사용한다.
- 수영 측정 기준: [기존 측정 기준](swim-measurement.md)을 유지하며 새 구간 상태와 구분한다.

## 필수 검토 사례

1. Garmin Length가 있는 기록과 Length가 없는 가져오기 기록: 후자는 영법별 비교를 생략한다.
2. `distance=null`, 측정0, 기기idle: 원천 상태를 유지하고 실제 휴식/드릴을 확정하지 않는다.
3. 소수 초, 일정한 Length.timestamp, 서로 다른 FIT/API 시작 시각: FIT 내부 시간축으로 연결한다.
4. 혼합영법 랩, 비연속 길이, 누락 인덱스: 순수 영법의 연속50m로 합치지 않는다.
5. HR 결측·5초 초과 공백·구간 경계: 관측 커버리지와 산식을 추적한다.
6. 매우 짧은 길이 후보: 원본 보존, 감지 이상 검토, 개인 최고기록 확정 보류.
7. 과거 비교: 미래 활동 제외, 알려진 장비·핀·출발/메뉴 차이 표시. 정보 부재를 동일 조건으로 확정하지 않는다.
8. 재처리·롤백: 기존 활동 ID·완료 상태·outbox 보존, 검토용 재생이 Slack을 재발송하지 않는다.

## 검증과 운영 경계

각 구현 단계에서 관련 단위 검사를 먼저 실행한다. 파이프라인/코치 계약을 연결할 때는
`python3 -m unittest discover -s tests -v`와 `npm test --prefix apps/coach`를 실행한다.
dbt 모델을 변경하면 해당 dbt 검사도 수행한다. 검사는 유료 모델·외부 알림을 호출하지 않는다.

원본 FIT와 GPS 매칭은 개인 데이터 영역에서 처리한다. 모델 입력에는 허용 목록으로 만든
좌표 없는 구간 요약만 넣는다. 후기 전송은 기존 동의 범위를 따르고 새 항목을 암묵적으로 추가하지 않는다.
실제 샘플·개인 비교 결과는 공개 저장소에 넣지 않는다.

## 준비 자료와 다음 작업

- 이 단계별 계획
- [수영 구간 데이터 명세 초안](swim-section-contract.md)
- [합성 메시지 예시](examples/swim-sections.synthetic.json)

코드의6~7단계와 선택적 코치 연결을 구현했다. 외부 이름 있는 세그먼트 등록은 포함하지 않는다.
새 설치의 모델·알림 활성화는5번 검증과 해당 데이터 전송 동의를 확인한 뒤 수행한다.
