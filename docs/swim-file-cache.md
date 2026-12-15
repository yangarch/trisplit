# 수영 원본 FIT 캐시와 재처리

상태: 기존 수집기 연결 구현. 설치별 활성화 여부는 개인 작업 공간의 STATUS.md에서 확인한다.

`ingest/intervals/fetch.py sync`가 선택적으로 원본 FIT와 구간 JSON을 저장한다.
코치에 별도 수집기를 추가하지 않는다. 활동 JSON·스트림·기존 랩 계약은 유지한다.

## 실행

```sh
# 개인 데이터 루트의 기존 collector 환경에서 실행
python ingest/intervals/fetch.py sync --swim-fit --dry
python ingest/intervals/fetch.py sync --swim-fit
```

`SWIM_FIT_ENABLED=true`도 같은 기능을 켠다. compose와 예시 환경변수의 기본값은false다.
선택 디코더는 `requirements-fit.txt`에 고정돼 있고, 호스트 requirements와 Airflow Dockerfile에 반영했다.
배포 시 Airflow 이미지 재빌드와 컨테이너 환경 반영이 필요하다.

| 옵션 | 의미 |
|---|---|
| `--swim-fit-limit N` | 최근 활동부터 실행당 최대N건 처리, 기본10 |
| `--swim-fit-reprocess` | 상한 내 대상을 강제로 다시 파싱. 저장된 원본 우선, 없으면 다운로드 |
| `--swim-fit-refresh` | 상한 내 원본도 다시 다운로드. API에서 파일이 교체됐을 때 사용 |
| `--refresh` | 기존 활동 JSON/스트림 수집 옵션. FIT 원본의 강제 재다운로드는 별도 옵션 사용 |

기본 모드는 준비된 캐시를 건너뛰므로 반복 실행하면 나머지 과거 기록을 이어 처리한다.
강제 옵션은 매번 최근N건을 선택한다. 파서 VERSION이 바뀌면 강제 옵션 없이도 이전 버전을
상한 내에서 재처리한다. 파서 의미를 변경할 때 VERSION을 올린다.

## 저장·무결성

- `activities/intervals/original-files/<date>_<icu_id>.fit`: 압축 해제된 원본
- `activities/intervals/swim-sections/<date>_<canonical_id>.json`: 파서 결과·원본 SHA-256·`section_evidence`
- `activities/intervals/state.json`의 `swim_fit_files`: 활동별 상태·parser/evidence 버전·파일 크기/mtime·재시도 시각
- `swim_fit_retry_at`: 요청 제한·인증 오류·서비스/네트워크 중단·디코더 부재 시 전체 캐시 작업 대기

원본과 JSON은 검증 후 임시 파일을 같은 폴더에서 교체한다. 새 파일과 상태는 권한600이다.
원본 교체 후 JSON 저장에 실패해도 다음 시도에서 저장된 FIT로 복구한다.
중단된 임시 파일은 제거하고 기존 정상 파일은 실패한 새 다운로드로 덮어쓰지 않는다.
각 활동의 캐시 시도 후 상태를 저장하며 기존 `seen`, `swim_laps_version`은 보존한다.

후속 소비자는 **파일 존재만으로 최신으로 판단하지 않는다**. `status=ready`, parser_version/evidence_version,
원본 해시와 구간 JSON의 출처를 확인해야 한다. 갱신 실패 시 이전 파일이 남아 있어도
상태는unavailable이며 기존 활동 요약을 사용한다. 코드 v1은 파일 크기/mtime 변경을 감지하고,
재처리 때 해시를 다시 계산한다. 원격 파일 변경은 자동 탐지하지 않으며 refresh가 필요하다.

## 실패 처리

FIT 작업은 기존 활동 수집 이후 실행한다. 실패를 코드로 기록하고 기존 수집을 완료한다.
FIT만 보완한 경우 최종 `NEW=0`이므로 기존 분석·발송을 다시 트리거하지 않는다.

| 상황 | 동작 |
|---|---|
| 원본404·파일별403·비FIT | 해당 활동24시간 뒤 재시도, 다른 활동 계속 |
| 파싱/CRC 또는 로컬 파일 오류 | 해당 활동15분 뒤 재시도 |
| 429 | Retry-After(60초~24시간 범위) 이후 재시도, 이번 캐시 처리 중단 |
| 401 | 캐시 전체24시간 대기 |
| 503·네트워크 오류 | 캐시 전체15분 대기 |
| 인증정보·디코더 부재 | 캐시 전체1시간 대기 |

대기 중에도 기본 JSON/스트림 수집은 기존 절차대로 실행한다. 강제 옵션은 캐시 대기를 우회한다.
원본의 Length 부재는 정상 캐시로 남기고 `has_lengths=false`를 기록한다.
HTTP 본문·자격증명·GPS·로컬 경로는 FIT 실패 로그에 기록하지 않는다.

## 검사

```sh
python3 -m pip install -r requirements-fit.txt
python3 -m unittest discover -s tests -v
npm test --prefix apps/coach
git check-ignore activities/intervals/original-files/example.fit activities/intervals/swim-sections/example.json
```

합성 FIT와 가상 HTTP 응답으로 중복 방지·로컬 복구·권한/요청 제한·압축·저장 중단·NEW 불변을 검사한다.
실제 원본과 검증 결과는 개인 작업 공간에 보관한다.
[영법별 후보 선정](swim-section-evidence.md)은 연결했으며 코치 입력·과거 비교는 후속 단계다.
