# Training Companion coach

The coaching application in the unified trisplit repository. It replaces fingu's
independent collection and swim-only analysis after the migration is activated.
It accepts only canonical, quality-checked cycling/running/swimming bundles from
the lakehouse. It has **no intervals.icu credentials or polling**.

## Develop and verify

```sh
npm ci
npm test
```

Tests use synthetic records, a temporary SQLite DB, mocked model/notification
calls and localhost HTTP. They never call an AI provider or send Slack messages.
Node 20 is the container runtime. Dependencies start from fingu's lock, with
unused axios/ts-node-dev removed and compatible security fixes applied. `qs`
is overridden to the patched 6.16.1+ range because Express's old minor constraint
otherwise retains an affected version.

To validate real, private pipeline output without a worker or model:

```sh
node dist/preview.js /private/path/to/coach-outbox
```

To compare a single private bundle with the current prompt, use
`node dist/replay.js PRIVATE_BUNDLE_JSON PRIVATE_RESULT_JSON`.
This validates the input and saves the prompt. Add `--analyze` to explicitly call
the configured Claude model using `ANTHROPIC_API_KEY` and `COACH_MODEL`.
Results contain personal data and belong outside this public repository.
Replay uses neither the live store nor the notification worker. Existing output
files are rejected so a saved comparison cannot be overwritten accidentally.

Daily analysis focuses on relevant observations and compatible comparisons.
The model selects one or two computed findings using a forced tool schema.
The message presents its evidence-referenced interpretation directly. An
interpretation is required. Available comparisons must contribute to it, while
a follow-up action and question are optional. References must identify available
computed findings, and a fact-only response fails validation. Interpretation
keeps numbers, unit conversions and rounding. Numerical and semantic accuracy
are reviewed against actual inputs during private replay, alongside the automated
schema and reference checks.
Swimming context includes the previous compatible session and up to eight
same-pool-length, same-device, same-time-basis records. Selection retains shorter
and longer sessions so their recorded volume remains visible in the baseline.
The optional `history_days: 84` contract extends comparison history to twelve
weeks, while volume summaries remain four seven-day windows. Earlier schema-v1
bundles without the new fields remain accepted. Swim volume preserves separate
recorded time bases, and an unverified source subtype does not establish the
physical swimming environment. Measured cycling streams supply bounded time
windows and approximate sustained-power blocks, computed locally. Those blocks
describe observed power and do not establish workout targets or completion.
Nearby same-device virtual rides supply context as possible connected records.
Notification grouping and a weekly delivery schedule require separate changes.

This validates every bundle and tests repeated queue insertion in an in-memory
DB. It prints only aggregate counts and never prints the workout payloads.

`services/swimMetrics.ts` retains fingu's distance-stall rest reconstruction.
The adapter rejects non-monotonic/incomplete streams and gaps over five seconds
instead of filling missing sensor data. Inferred rests are labeled estimates.
The prompt does not invent coaching instructions, technique observations,
symptoms or session intent from lap patterns.

## Configuration and deployment

Copy `.env.example` to `.env`. Set an explicit owner, cutover date, independent
ingest/admin/session secrets (at least 32 characters), and a private DB directory.
Keep `COACH_ENABLED=false` and `COACH_SEND_NOTIFICATIONS=false` while reviewing.
Configure `COACH_DATA_DIR` for Compose; `COACH_PORT` defaults to a separate 3004
so the legacy service can remain on 3003 during verification. `COACH_BIND_IP`
defaults to loopback; expose the ingest endpoint only through your private
network or an authenticated TLS proxy.

With these flags off, startup, migration, API ingestion and dashboard viewing
perform **no model calls or message sending**. When analysis is enabled but
notifications are off, deliveries are stored as `suppressed` and are never
automatically sent later. Select a fresh cutover date for the live DB.

### Preserve existing history

Never mount the live legacy database into the new application. Preview first:

```sh
node dist/migrate.js --source /private/legacy/swim-analyzer.db
node dist/migrate.js --source /private/legacy/swim-analyzer.db \
  --target /private/coach/coach.db --owner OWNER_ID --apply
```

The source is opened read-only. SQLite's online backup includes committed WAL
pages, so a running DB is not copied as an isolated `.db` file. The target must
not exist. All athletes and old tables are preserved in the private backup;
`swim_analyses` is copied into `activity_analyses` with sport `swimming` and every
legacy processed activity is excluded from new analysis/notification. This also
preserves old processed entries which lack an analysis row. All analysis text
and owner IDs are compared during migration. The dashboard shows only the
explicit configured owner and ignores old unsigned `athlete_id` cookies.

The source and copied DBs contain private records and may contain old tokens.
Keep them outside the code repository. Do not migrate them through Git.

### Ingest and processing

- `POST /api/workouts`: bearer `COACH_INGEST_TOKEN`, schema v1 bundle; durable
  enqueue by activity ID. An upload acknowledgement does not mean AI analysis
  or Slack delivery has completed.
- `GET /api/status`: same bearer token; aggregate job, delivery and alert states.
- `GET /health`: no personal data. This reports process availability, not backlog
  completion; inspect `/api/status` for errors/uncertain delivery.
- `GET /login`, `POST /login`: admin-token login, signed HttpOnly session cookie.
  `COOKIE_SECURE=true` requires HTTPS at the browser-facing proxy.
- `GET /dashboard`: authenticated three-sport history, plus an optional
  `COACH_REPORT_URL` link to the existing protected lakehouse report.
- `GET /swim-notes`: authenticated swim lookup and import of diary links.
  Clear matches are saved on import, ambiguous matches need a selection, and
  a previously linked URL opens the existing record. The public swimmingdiary
  board supplies post metadata. Other HTTPS links can use an explicit date.
- `GET /swim-notes/ACTIVITY_ID`: attach, edit, or remove a note in the owner's
  private DB. Set `COACH_PUBLIC_URL`
  to the HTTPS coach origin to include this route in future swim alerts.
- `POST /api/swim-catalog`: bearer-authenticated canonical swim lookup data
  containing only IDs, local start times, distances and moving times. The
  publisher sends changes after the existing quality gate. Deploy the receiver
  before the publisher.

With `COACH_ENABLED=true` and `COACH_SWIM_REVIEWS=true`, new or edited notes
queue a private swim review using the same Claude model. The review uses the
available workout data and the supplied note text or the supported public diary
post body. Older workouts may only have catalog summaries. Existing links can
start a review from the detail screen. Results are separate from the initial
analysis and the Slack delivery queue.

The worker claims one job at a time. Analysis text, processed history and the
notification outbox are committed in one SQLite transaction.
Completed workouts can receive a newer exported evidence payload for subsequent
private diary reviews. The stored original analysis and delivery state stay
intact. Older timestamps and shorter-history payloads cannot replace newer
evidence, and refreshing evidence does not queue another analysis or delivery.
Model failures
remain unprocessed and retry with backoff, at most five attempts. One failure
alert per activity is queued when notifications are enabled. Prompts and API
errors containing request credentials are never logged.

There is no exactly-once delivery guarantee from incoming Slack webhooks. A
timeout/5xx or restart during sending is `unknown` and **does not auto-retry**.
Non-success 4xx, including rate limiting, is `failed` and needs inspection.
After checking the channel, an operator can explicitly retry:

- `POST /api/retry/analysis/ACTIVITY_ID`: retry an exhausted analysis job.
- `POST /api/retry/delivery/ACTIVITY_ID` with JSON
  `{"confirm_checked":true}`: retry a failed/unknown notification.

Both require the ingest bearer token. Successful, suppressed and historical
notifications cannot be replayed by these endpoints. A process restart recovers
unfinished model work; it never blindly replays an in-flight notification.

### Diagnose and recover notification failures

Open **알림 상태** from the authenticated dashboard (`/deliveries`). Each failed or
uncertain delivery shows the activity ID, attempt time, observed failure kind,
HTTP status, an allowlisted error code and a suggested action. A timeout means no
response arrived within ten seconds; it does not identify the underlying outage.
Raw exception messages, webhook URLs, provider response bodies and workout text
are not persisted in diagnostics.

- Fix malformed payloads, disabled webhooks or channel permissions as indicated.
- HTTP 429 retains the integer `Retry-After` delay; UI, API and store reject an
  early retry. No automatic resend is introduced.
- After checking the actual channel and confirming the message is absent, use
  **확인 후 다시 보내기**. This queues the
  saved analysis for delivery; it does not call the model again. The dashboard
  shows the resulting delivery state.
- `/api/status` includes bounded `delivery_issues`; authenticated
  `GET /api/deliveries/ACTIVITY_ID/attempts` returns up to 20 attempts, including
  failures retained after successful recovery. The existing bearer retry route
  still requires `confirm_checked=true`.

The additive `coach_delivery_attempts` table is created at startup. An in-flight
attempt interrupted by a restart becomes `unknown` with cause `interrupted`.
Older failures without diagnostic records remain explicitly unclassified; their
causes cannot be reconstructed from the old state alone.

Error codes and rate-limit handling follow the official
[Slack webhook errors](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/#handling-errors)
and [Retry-After guidance](https://docs.slack.dev/apis/web-api/rate-limits/#responding-to-rate-limiting-conditions).

See [the consolidation runbook](../../docs/consolidation.md) for quality gates,
pipeline wiring, legacy shutdown order and rollback.
# 선택적 자전거 구간 입력

`cycling_sections` 계약은 같은 시간의 직전84일 관측 최고와 로컬 경로 비교를 읽는다.
생산자는 `COACH_CYCLING_SECTIONS_ENABLED`로 선택하며 수신기부터 배포한다.
계산된 구간 문장만으로 알림을 마칠 수 있고 조언은 근거를 연결해 선택적으로 작성한다.
[계약과 검증, 전환 순서](../../docs/cycling-section-handoff.md)를 따른다.
