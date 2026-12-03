# trisplit — Snowflake·Databricks 지표 재현 실습

기존 trisplit의 **종목별 누적 지표와 월별 수영 페이스**를 두 플랫폼에서 재현한다.
같은 배치 재실행·지연 입력·정정·과거 배치 재입력을 검증하며, 개인 프로젝트의
플랫폼 적용 경험을 남기는 것이 목적이다. 기존 수집·Iceberg·Airflow·코칭 운영 경로는 변경하지 않는다.

현재 상태(2026-12-02): **두 플랫폼에서 합성 배치 5개와 상충 버전 거절 검증을 실제 계정에서 통과했다.**
단계별 63/63/65/65/65개 지표 셀이 독립 Python 기준 결과와 일치했고, 두 플랫폼 결과 CSV 간 대조도 통과했다.
거절 뒤 기존 65개 지표를 유지했다. Snowflake Warehouse는 중지했고, Databricks의 마지막 Job Run은 SUCCESS다.
Databricks는 managed Volume·Delta·단일 Notebook task Job을 사용하며 스케줄은 등록하지 않았다.
최종 합성 활동은 11행이다. 실데이터 클라우드 적용·장기 운영·대규모 성능/비용 비교는 아직 미확인이다.
로컬 SQLite/Python 검사는 별도 사전 검사이며, 클라우드 실행 근거는 Query ID·Job Run·다운로드 결과다.
입력 해시·Query ID·Job Run·결과 CSV는 저장소 밖의 실행 기록 폴더에 보관했다.
[실습 과정과 결과](https://yangarch.net/records/entry/record-snowflake-databricks-metric-lab/)를 개인 페이지에 정리했다.

## 코드 둘러보기

| 파일 | 역할 |
|---|---|
| [lab.py](lab.py) | 합성 배치 생성·로컬 재현·결과 CSV 대조 CLI |
| [queries.py](queries.py) | 중복 판정·증분 갱신·두 마트의 공통 SQL |
| [render.py](render.py) | Snowflake SQL과 Databricks 노트북 생성 |
| [contract.py](contract.py) | 입력 계약·독립 Python 기준 계산·지표값 비교 |
| [snowflake_run.py](snowflake_run.py) | 공식 Connector로 Snowflake 배치 실행 |
| [databricks_run.py](databricks_run.py) | 공식 SDK로 Databricks Job 실행·재개 |
| [tests/test_lab.py](tests/test_lab.py) | 재실행·정정·상충 입력·NULL·겹침 경계 검증 |

`queries.py`에서 실제 계산 SQL을 읽고, `lab.py prepare`로 플랫폼별 실행 파일과 테스트 CSV를 생성할 수 있다.

## 1. 계정 없이 먼저 실행

저장소 루트에서 Python 3.10 이상으로 실행한다. 추가 패키지는 필요 없다.

```sh
python3 cloud_lab/lab.py prepare
python3 -m unittest discover -s cloud_lab/tests -v
```

`cloud_lab/generated/` 아래에 다음 파일이 생긴다. 생성물·결과·개인 데이터는 Git에 넣지 않는다.

| 경로 | 용도 |
|---|---|
| `inputs/*.csv` | 합성 배치와 각 단계의 독립 기준 결과 |
| `databricks/trisplit_lab.py` | 가져와서 실행할 Databricks 소스 형식 노트북 |
| `snowflake/00_setup.sql` | 전용 Warehouse·DB·Schema·Stage·Table·View |
| `snowflake/01_*.sql`~`05_*.sql` | 배치 적재·MERGE·기준 결과 비교 |
| `snowflake/06_conflict.sql` | 동일 버전의 상충 입력을 거절하는 실패 실험 |
| `manifest.json` | 배치별 행 수·지표 셀 수·입력 SHA-256 |
| `local_check.json` | 로컬 실행 결과. 클라우드 실행 여부는 false |

### 클라우드 SDK 설치

SDK 실행 코드는 별도 가상환경에서 사용한다. 계정 없이 하는 로컬 재현에는 설치가 필요 없다.

```sh
python3 -m venv cloud_lab/.venv
cloud_lab/.venv/bin/python -m pip install -r cloud_lab/requirements-cloud.txt
```

## 2. 데이터와 지표의 계약

활동 입력은 9개 열만 사용한다.

`activity_id, source_version, activity_type, start_epoch, start_date_key, distance_m, moving_s, elapsed_s, elev_m`

- `start_epoch`: UTC epoch 초. `start_date_key`: 원본이 기록한 현지 날짜(YYYY-MM-DD).
- `source_version`: 실습에서 부여하는 ID별 단조 증가 버전. 수집 시각이나 제공자의 수정 시각으로 가장하지 않는다.
- 같은 ID·같은 버전의 서로 다른 내용은 거절한다. 높은 버전만 정정으로 반영한다. 삭제 이벤트는 이번 범위에 없다.
- `moving_s`·`elev_m`의 결측을 입력에서 0으로 채우지 않는다. 고도 합계는 기존 마트처럼 NULL을 0으로 합산한다.
- 종목 분류는 `transform/silver_activities.py`의 현재 type 목록을 따른다.
- 동일 종목의 양수 거리 활동 중 시간 구간이 겹치는 연결 집합을 하나로 묶는다. 최장 elapsed 활동을 남기고,
  동률이면 작은 activity ID를 선택한다. 삭제 대신 중복 플래그와 기준 ID를 남긴다.
- 거리 0인 활동은 중복 판정에서 분리한다. 실습 SQL은 시작 시각 동률의 정렬을 ID로 고정한다.
  기존 운영 변환 코드는 수정하지 않았으며, 경계 사례까지 운영 결과와 동일하다고 아직 주장하지 않는다.
- 시간 구간의 끝과 다음 시작이 같은 경우는 겹침으로 보지 않는다.

`mart_sport_totals`는 활동 수·거리·이동 시간·고도·평균 거리·첫/마지막 날짜를 집계한다.
`mart_swim_monthly`는 횟수·거리와 함께 **휴식 구분이 있는 활동만** 페이스에 포함한다.
기존 `stg_activities.sql`처럼 `moving_s >= 0.95 * elapsed_s`를 휴식 포함으로 본다.
페이스는 `100 × 대상 이동 시간 합 / 대상 거리 합`이다. 대상이 없는 달은 NULL이며,
휴식 시간 정보만으로 강습/자유수영을 구분하지 않는다. 표시용 mm:ss는 이번 범위에서 제외한다.

기존 Gold 마트 두 개의 계산을 출발점으로 사용했다. 전체 파이프라인의 이식이나
기존 운영 테이블과의 실데이터 대조 완료를 뜻하지 않는다. 마트는 우선 SQL View로 만든다.
Snowflake의 dbt 어댑터 전환·Tasks, Databricks 다중 태스크 구성은 실제 배치 성공 뒤 확장할 수 있다.

## 3. Databricks 실행 순서

1. [Free Edition 가입](https://login.databricks.com/signup?type=free) 후 워크스페이스를 연다.
2. Workspace에서 `generated/databricks/trisplit_lab.py`를 노트북으로 가져온다.
3. 첫 Python 셀(설정 셀)을 실행한다. 사용 가능한 catalog가 기본값이고,
   schema 기본값은 `trisplit_cloud_lab`이다. 이 계정에 schema·volume 생성 권한이 있어야 한다.
4. 출력된 `/Volumes/<catalog>/trisplit_cloud_lab/inputs`에 `generated/inputs/*.csv`를 올린다.
   외부 인터넷 연결이나 다른 클라우드 계정 연결은 필요 없다.
5. `scenario=01_initial`로 나머지 셀을 실행한다. 비교에 실패하면 예외로 끝난다.
6. `02_replay` → `03_late` → `04_correction` → `05_stale_replay` 순으로 값을 바꿔 전체 실행한다.
   처음부터 다시 시작하려면 새 schema 이름을 사용한다. 기존 schema를 삭제할 필요는 없다.
7. `06_conflict`는 **Conflicting source version** 오류로 종료되어야 한다.
   이전 `05_stale_replay`의 활동 수와 지표가 유지되는지 SELECT로 확인한다.

정상 실행마다 Volume에 `actual_<scenario>.csv`와 `evidence_<scenario>.json`이 생긴다.
노트북 수동 실행을 확인한 후 Jobs & Pipelines에서 이 노트북을 **serverless Notebook task**로 등록한다.
`catalog`·`schema`·`scenario`를 매개변수로 전달하고, 최대 동시 실행은 1로 둔다.
우선 수동 Job 실행으로 01→05를 재현하고 Run URL을 기록한다. 일정을 등록했다는 것과
실제 예약 실행을 확인했다는 것은 구분한다. 무인 장기 운영은 이번 실습의 완료 조건이 아니다.

Free Edition은 서버리스·사용량 제한이 있다. SparkSession을 직접 만들거나 기존
Hadoop Iceberg 카탈로그·로컬 파일 경로를 복사하지 않고, Unity Catalog Volume과 Delta를 사용한다.
캐싱 Preview·RDD·Spark UI에 의존하지 않는다.

### 공식 SDK로 배포·실행·재개

콘솔이 자동 브라우저 조작을 지원하지 않는 환경에서는 공식 SDK의 OAuth와 Jobs API를 사용한다.
`requirements-cloud.txt`에 12/2 검증한 버전을 기록했다. 아래 명령은 사용자가 터미널에서 실행하는 경로다.

```sh
cloud_lab/.venv/bin/python cloud_lab/databricks_run.py \
  --host https://<workspace>.cloud.databricks.com \
  --evidence-dir /absolute/private/path/to/cloud-lab-evidence
```

처음 실행하면 사용자가 OAuth 권한을 확인하고 승인한다. 인증 토큰은 메모리에만 두고 캐시 파일을 만들지 않는다.
합성 파일만 새 schema·managed Volume에 올리고, 노트북과 단일 Notebook task의 serverless Job을 만든다.
같은 Job을 scenario 매개변수로 5번 순차 실행하며, 스케줄·외부 알림은 만들지 않는다.
이어 상충 버전의 **예상 실패 Run**과 그 뒤 과거 배치 재실행을 확인한다. Job History의 이 실패 1건은
입력 거절을 검증하기 위한 것이며, 오류 메시지가 다른 실패는 성공으로 세지 않는다.

클라이언트 대기가 끊겨도 원격 Job이 계속 실행 중일 수 있다. 같은 evidence 경로와 `--resume`으로
최근 Run 상태를 먼저 확인해 이어간다. 노트북·Job을 매번 새로 만들거나 실행 중인 Run을 자동 취소하지 않는다.
같은 evidence 경로의 검증이 완료됐다면 새 Run을 제출하지 않는다.

## 4. Snowflake 실행 순서

1. [Snowflake 체험 계정](https://signup.snowflake.com/)을 만든다.
2. Snowsight SQL Worksheet에서 `generated/snowflake/00_setup.sql`을 실행한다.
   전용 `TRISPLIT_CLOUD_LAB.LAB`, X-Small `TRISPLIT_LAB_WH`를 사용한다.
   Warehouse는 60초 auto-suspend이며 기본적으로 중지 상태로 만든다.
3. Snowsight에서 생성된 `INPUT_STAGE`에 `generated/inputs/*.csv`를 파일명 그대로 올린다.
4. `01_initial.sql` → `02_replay.sql` → `03_late.sql` → `04_correction.sql` → `05_stale_replay.sql`을 실행한다.
   입력 검증 → 충돌 검사 → MERGE → 기대 지표 비교 순서다. Worksheet 오류가 나면 뒤 단계 진행을 멈춘다.
5. 단계별 마지막 SELECT의 결과를 CSV로 내려받고 배치명·Query History의 Query ID를 기록한다.
6. `06_conflict.sql`은 **-20002** 오류로 끝나야 한다. 이전 결과가 유지되는지 다시 확인한다.

이 스크립트는 Snowsight Worksheet용이다. CLI·Python Connector의 문장 분할 실행에는
Snowflake Scripting 블록을 `EXECUTE IMMEDIATE $$ ... $$`로 감싸는 조정이 필요하다.
배치 적재의 `FORCE=TRUE`는 재입력을 의도적으로 수행해 MERGE의 멱등성을 검사하기 위함이다.
메타데이터 파일 처리 이력 때문에 재입력이 생략된 것을 중복 방지 성공으로 세지 않는다.

`activities`의 ID 유일성은 입력 검증과 단일 작성자 실행으로 유지한다.
동시 작성자·복수 배치 경쟁·전체 단계의 원자적 게시·장애 복구·프로덕션 RBAC는 미검증이다.
지표 불일치는 MERGE 후 탐지하므로, 실패한 실습 상태가 남을 수 있다. 기존 서비스에는 연결하지 않는다.

### 공식 Python Connector로 실행

Workspaces 편집기가 로딩되지 않아 12/2 실제 검증은 공식 Python Connector와 로컬 OAuth로 수행했다.
추가 SDK는 기존 프로젝트 가상환경과 분리해서 설치할 수 있다.

```sh
cloud_lab/.venv/bin/python cloud_lab/snowflake_run.py \
  --account <organization-account> --role SYSADMIN \
  --evidence-dir /absolute/private/path/to/cloud-lab-evidence
```

브라우저에 표시된 OAuth 권한은 사용자가 직접 확인한다. 스크립트는 비밀번호·토큰을 인자로 받거나
출력하지 않으며, 토큰 캐시 저장을 끈다. 사용자명은 OAuth 토큰의 사용자로 결정하므로 별도로 전달하지 않는다.
입력은 `manifest.json`에 기록된 합성 CSV와 상충 버전 fixture만 올린다.
기존 `LAB.activities`가 이미 정정 이후 상태라면 초기 배치의 기대값과 다를 수 있다.
새 실험은 별도 계정/스키마 경로를 준비하고, 기존 검증 객체를 임의로 삭제하지 않는다.
이 명령의 전체 재실행을 프로덕션 배포·운영 절차로 사용하지 않는다.

## 5. 실제 활동 일부로 검증하기 — 합성 배치 성공 후

실제 데이터를 사용할 때는 원본 파일을 그대로 올리지 않는다. 아래 명령은 명시한
로컬 정규화 JSON 디렉터리만 읽고, ID 재부여·날짜 이동·열 선택을 거쳐 별도 경로에 저장한다.
네트워크 요청·업로드·원본 수정은 하지 않는다. GPS·이름·기기·심박·메모는 출력하지 않는다.
그렇게 줄여도 개인 활동 데이터이므로 자동 공개하지 않는다.

```sh
python3 cloud_lab/lab.py export-raw \
  --raw-dir /absolute/private/path/to/normalized \
  --out /private/tmp/trisplit-private-sample --limit 300
```

출력은 `activities.csv`, `expected.csv`다. 부분 표본이므로 경계 밖 활동과의 중복은 판정할 수 없다.
가명 표본의 기준 계산과 플랫폼 결과를 비교하며, 기존 전체 운영 Gold와의 동일성 검증으로 세지 않는다.

- Databricks: `schema=trisplit_private_sample`, `scenario=custom`으로 설정 셀을 실행한 뒤
  이 schema의 inputs Volume에 두 파일을 올리고 실행한다.
- Snowflake: `00_private_setup.sql`로 별도 `PRIVATE_SAMPLE` schema와 Stage를 만들고
  두 파일을 올린 다음 `07_custom.sql`을 실행한다. 합성 배치와 표본을 섞지 않는다.

내려받은 결과의 로컬 대조 명령:

```sh
python3 cloud_lab/lab.py check \
  --expected cloud_lab/generated/inputs/expected_05_stale_replay.csv \
  --actual /absolute/path/to/downloaded_metrics.csv
```

열 이름 대소문자, 숫자의 문자열 표기는 허용한다. 누락·추가·중복 지표와 NULL↔0 변화는 실패한다.
숫자 허용 오차는 절대 `1e-6` + 기준값의 `1e-10`이다. 날짜는 정확히 일치해야 한다.
독립 Python 기준 계산은 쌍별 겹침 그래프를, 플랫폼 SQL은 윈도우 함수 세션화를 사용한다.

## 6. 실행 결과 기록

[evidence.example.md](evidence.example.md)를 저장소 밖의 실행 기록 폴더에 복사해 플랫폼별로 기록한다.
입력 SHA-256·각 단계의 비교 결과·Query ID 또는 Job Run과 내려받은 CSV를 함께 보관하면
어떤 입력으로 실행했는지 확인할 수 있다. SDK 러너의 `--evidence-dir`도 같은 외부 경로를 지정한다.

로컬 `prepare`는 합성 입력·기대값·실행 파일을 생성하고 SQLite/Python으로 비교한다.
클라우드 계정에서 실행한 결과는 SDK 러너나 내려받은 CSV로 따로 확인한다.

## 참고한 공식 문서

- [Databricks Free Edition 제한](https://docs.databricks.com/aws/en/getting-started/free-edition-limitations)
- [서버리스 제한](https://docs.databricks.com/aws/en/compute/serverless/limitations)
- [Volume 파일 작업](https://docs.databricks.com/aws/en/volumes/volume-files)
- [Notebook Job task](https://docs.databricks.com/aws/en/jobs/tasks/notebook)
- [Snowflake 체험 계정](https://docs.snowflake.com/en/user-guide/admin-trial-account)
- [Snowsight Stage 파일 업로드](https://docs.snowflake.com/en/user-guide/data-load-local-file-system-stage-ui)
- [Snowflake MERGE의 중복·비결정성](https://docs.snowflake.com/en/sql-reference/sql/merge)
- [Snowflake Scripting 예외](https://docs.snowflake.com/en/developer-guide/snowflake-scripting/exceptions)
