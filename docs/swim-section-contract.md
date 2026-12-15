# 수영 구간 데이터 명세 초안

상태: 로컬 파서 v1 구현. 운영 bundle schema는 변경하지 않았다.
`scripts/swim_fit.py`의 정규화 계층은 FIT 라이브러리에 종속되지 않는다.
영법별 기록 후보는 별도 [구간 근거 모듈](swim-section-evidence.md)에 구현했다. 과거 비교는 후속 단계다.

## 보존할 값

| 대상 | 필드와 의미 |
|---|---|
| 출처 | source format, parser version, 원본 식별자/해시, 기기·수집 경로. 원본 경로는 로컬 메타데이터에만 보존 |
| 세션 | FIT session start, pool_length_m, elapsed_s, timer_s. 수집 경로의 시작 시각은 별도 보존 |
| 길이 | message_index, parent_lap_index, start_offset_s, elapsed_s, timer_s, swim_stroke, length_type, total_strokes |
| 거리 | distance_m, distance_origin: `source` / `pool_length_inferred` / `unavailable`. 미측정 null과 관측0 구분 |
| 랩 | message_index, first_length_index, num_lengths, start_offset_s, elapsed_s, timer_s, distance_m, swim_stroke |
| 심박 원본 | Record의 time_offset_s, heartrate_bpm. 원본 Lap avg/max HR은 별도 native 필드 |
| 심박 집계 | 구간 평균/최대, covered_s, coverage_ratio, 집계 방법 버전 |
| 품질 | missing metadata, broken linkage, mixed stroke, nonpositive duration, suspected length detection 등 이유 코드 |

영법은 freestyle/backstroke/breaststroke/butterfly/drill/mixed/unknown으로 정규화하며
알 수 없는 원천 값도 별도 보존한다. 기기의 영법 추정과 사용자가 확인한 메뉴는 출처를 나눈다.
session-level 영법을 모든 길이에 채워 넣지 않는다.

## 시간·심박 규칙

- 소수 초를 유지한다. 구간은 `[start, start + elapsed)`로 정의한다.
- Length의 `start_time`과 `total_elapsed_time`을 사용한다. `timestamp`를 종료 시각으로 대체하지 않는다.
- `timer_s`는 별도 유지한다. 경과 시간이 없을 때 임의로 같은 값으로 채우지 않고 품질 상태를 남긴다.
- FIT 내부의 세션 시작을 기준으로 Record와 길이를 연결한다. API 시작 시각과 섞지 않는다.
- 평균 HR은 유효 표본에서 다음 표본까지의 시간을 구간 경계에서 잘라 가중 집계한다.
  표본 간격이5초를 넘으면 그 간격 전체를 제외한다. null·비유한·0 이하 HR은 유효 표본이 아니다.
  마지막 표본 뒤를 연장하지 않는다. covered_s/elapsed_s를 함께 기록하고 관측0초면 평균은 null이다.
- 최대 HR은 구간 안의 유효 관측값에서 구한다. 종료 경계 표본은 다음 구간에 속한다.
- 원본 Lap 평균 HR과 재계산 평균을 같은 값으로 취급하지 않는다.
  사용자에게 비교값을 노출할 최소 커버리지는 계산 결과를 검토한 뒤 구현 단계에서 결정한다.

## 구간 판정·비교 규칙

- Length에 거리가 없을 때 검증된 pool_length와 active Length로 추정한 거리는 출처를 표시한다.
  idle/unknown에는 pool_length를 부여하지 않는다. 원천 측정0은 추정값으로 덮지 않는다.
- null 거리와 idle 분류는 실제 행동을 증명하지 않는다. 거리 미측정 시간은 HR과 함께 보존한다.
  휴식/킥/드릴 확정은 별도 메뉴·후기 등 근거가 필요하다.
- 부모 랩은 `first_length_index`와 `num_lengths`로 연결한다. 메시지 배열의 위치를 인덱스로 쓰지 않는다.
  누락·중복·겹침은 품질 상태로 남긴다.
  num_lengths=0인 idle 랩에 길이가 남아 있어도 임의로 연결하지 않는다.
- 초 단위 시작 시각과 밀리초 단위 기간의 차이로 생긴1초 미만 겹침은
  `subsecond_boundary_overlap`과 겹친 초를 보존한다. 시간을 임의 보정하지 않는다.
- 영법별 후보는 해당 길이의 기기 분류를 따른다. 혼합 랩의 총거리를 특정 영법 거리로 사용하지 않는다.
  연속50m는 중간 idle·누락이 없는 인접 길이 또는 검증된 순수 영법 랩으로 구성한다.
- 빠른 구간은 기록 후보다. 운동 의도, 대시, 개인 최고기록, 체력 향상은 별도 판단이다.
  임의의 생리학적 속도 임계값으로 원본을 삭제하지 않는다.
- 같은 영법·거리·풀 길이·기기/수집 경로·시간 기준을 맞춰 비교한다.
  장비/메뉴/출발 방식은 알려진 차이를 표시하고 미기록 상태를 보존한다.

## 예시 사용

[합성 예시](examples/swim-sections.synthetic.json)는 실제 FIT를 디코딩한 결과가 아니다.
정규화 계층을 검사하기 위한 메시지 모양과 기대 동작을 보여준다.
native 필드명은 FIT 명칭을 사용하며, 시간은 UTC ISO 문자열이다.
운영 활동 ID·개인 기록·좌표·인증정보를 포함하지 않는다.

## 로컬 실행

```sh
python3 -m pip install -r requirements-fit.txt
python3 scripts/swim_fit.py /private/data/swim.fit --out /private/data/swim-sections.json
python3 -m unittest discover -s tests -p test_swim_fit.py -v
```

출력 경로에는 개인 데이터 폴더를 사용한다. `--out` 파일은 권한600으로 새로 만들고
기존 파일을 덮어쓰지 않는다. 생략하면 JSON을 stdout으로 출력한다.
원본 SHA-256을 남기고 GPS·기기 일련번호·파일 경로는 결과에 포함하지 않는다.
단일 swimming 세션만 지원하며 CRC 오류·비FIT·다중 세션은 오류로 반환한다.
Length가 없는 swimming 세션은 심박과 `missing_length_metadata` 상태를 반환한다.
의존성 없는 환경에서는 정규화 검사를 실행하고 바이너리 검사2개는 생략한다.
전체 검증 때는 선택 디코더를 설치한 환경에서 생략 없이 실행한다.

의존성 출처: [fitparse1.2.0 / MIT](https://pypi.org/project/fitparse/1.2.0/).
Python3.14에서는 라이브러리 내부 UTC 변환의 DeprecationWarning이 발생하지만 실행된다.
