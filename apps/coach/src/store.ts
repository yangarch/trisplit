import Database from 'better-sqlite3';
import fs from 'fs';
import path from 'path';
import { randomUUID } from 'crypto';
import { WorkoutBundle } from './types/workout';
import { DeliveryCause, DeliveryResult, deliveryGuidance } from './services/delivery';

export interface Job {
  activity_id: number; payload: string; state: string; attempts: number;
}
export interface Analysis {
  activity_id: number; athlete_id: number; sport: string; activity_name: string;
  activity_date: string; distance: number | null; analysis: string; delivery_state: string | null;
}
export interface WorkoutCommentary {
  activity_id: number; athlete_id: number; provider: string; model: string; text: string; created_at: string;
}
export type AnalysisWithCommentary = Analysis & { commentary: string | null; commentary_model: string | null };
export interface SwimRecord {
  activity_id: number; start_local: string; distance: number | null; moving_time: number | null;
}
export interface SwimNote { url: string | null; body: string | null }
export interface SwimReview {
  activity_id: number; revision: string; state: string; analysis: string | null; attempts: number;
}

interface DeliveryDiagnosticRow {
  activity_id: number; state: string; cause: DeliveryCause | null;
  http_status: number | null; error_code: string | null; retry_after_seconds: number | null;
  finished_at: string | null; started_at: string | null;
  id?: number; attempt_id?: number | null; updated_at?: string;
}

/** Open a COPY of the legacy DB. Existing tables are retained for rollback. */
export class CoachStore {
  readonly db: Database.Database;
  constructor(filename: string, readonly ownerId: number, { recover = true } = {}) {
    if (filename !== ':memory:') fs.mkdirSync(path.dirname(path.resolve(filename)), { recursive: true });
    this.db = new Database(filename);
    this.db.pragma('journal_mode = WAL');
    this.db.pragma('busy_timeout = 5000');
    this.db.transaction(() => {
      this.db.exec(`
        CREATE TABLE IF NOT EXISTS activity_analyses (
          activity_id INTEGER PRIMARY KEY, athlete_id INTEGER NOT NULL, sport TEXT NOT NULL,
          activity_name TEXT, activity_date TEXT, distance REAL, analysis TEXT NOT NULL,
          processed_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS workout_commentaries (
          athlete_id INTEGER NOT NULL, activity_id INTEGER NOT NULL,
          provider TEXT NOT NULL, model TEXT NOT NULL, text TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY (athlete_id,activity_id)
        );
        CREATE TABLE IF NOT EXISTS workout_commentary_history (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          athlete_id INTEGER NOT NULL, activity_id INTEGER NOT NULL,
          provider TEXT NOT NULL, model TEXT NOT NULL, text TEXT NOT NULL,
          created_at TEXT NOT NULL, archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS workout_commentary_failures (
          athlete_id INTEGER NOT NULL, activity_id INTEGER NOT NULL,
          attempts INTEGER NOT NULL, retry_at INTEGER NOT NULL,
          PRIMARY KEY (athlete_id,activity_id)
        );
        CREATE TABLE IF NOT EXISTS coach_jobs (
          activity_id INTEGER PRIMARY KEY, payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
          attempts INTEGER NOT NULL DEFAULT 0, next_attempt INTEGER NOT NULL DEFAULT 0,
          error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS coach_deliveries (
          activity_id INTEGER PRIMARY KEY, state TEXT NOT NULL, error TEXT,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS coach_delivery_attempts (
          id INTEGER PRIMARY KEY AUTOINCREMENT, activity_id INTEGER NOT NULL,
          state TEXT NOT NULL, cause TEXT, http_status INTEGER, error_code TEXT,
          retry_after_seconds INTEGER, started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          finished_at TEXT
        );
        CREATE INDEX IF NOT EXISTS delivery_attempt_activity ON coach_delivery_attempts(activity_id,id);
        CREATE TABLE IF NOT EXISTS coach_alerts (
          activity_id INTEGER PRIMARY KEY, state TEXT NOT NULL DEFAULT 'pending'
        );
        CREATE TABLE IF NOT EXISTS processed_activities (
          id INTEGER PRIMARY KEY AUTOINCREMENT, activity_id INTEGER UNIQUE NOT NULL,
          athlete_id INTEGER NOT NULL, processed_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS swim_catalog (
          athlete_id INTEGER NOT NULL, activity_id INTEGER NOT NULL, start_local TEXT NOT NULL,
          distance REAL, moving_time REAL, PRIMARY KEY (athlete_id, activity_id)
        );
        CREATE INDEX IF NOT EXISTS swim_catalog_date ON swim_catalog(athlete_id, start_local);
        CREATE TABLE IF NOT EXISTS swim_notes (
          athlete_id INTEGER NOT NULL, activity_id INTEGER NOT NULL, url TEXT, body TEXT,
          PRIMARY KEY (athlete_id, activity_id), UNIQUE (athlete_id, url)
        );
        CREATE TABLE IF NOT EXISTS swim_note_reviews (
          athlete_id INTEGER NOT NULL, activity_id INTEGER NOT NULL, revision TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'pending', analysis TEXT, attempts INTEGER NOT NULL DEFAULT 0,
          next_attempt INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (athlete_id, activity_id)
        );
      `);
      if (!recover) return;
      if (this.hasTable('swim_analyses')) {
        this.db.exec(`INSERT OR IGNORE INTO activity_analyses
          (activity_id, athlete_id, sport, activity_name, activity_date, distance, analysis, processed_at)
          SELECT activity_id, athlete_id, 'swimming', activity_name, activity_date, distance, analysis, processed_at
          FROM swim_analyses`);
        // Legacy messages are never sent again, including analyses lacking a processed row.
        this.db.exec(`INSERT OR IGNORE INTO processed_activities (activity_id, athlete_id)
          SELECT activity_id, athlete_id FROM swim_analyses`);
      }
      this.db.exec(`UPDATE coach_jobs SET state='pending' WHERE state='analyzing';
        UPDATE swim_note_reviews SET state='pending' WHERE state='analyzing';
        UPDATE coach_alerts SET state='unknown' WHERE state='sending';
        UPDATE coach_delivery_attempts SET state='unknown',cause='interrupted',finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE state='sending';
        UPDATE coach_deliveries SET state='unknown', error='Interrupted during delivery; inspect Slack before retrying'
        WHERE state='sending'`);
    })();
  }

  private hasTable(name: string): boolean {
    return !!this.db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(name);
  }
  enqueue(bundle: WorkoutBundle): 'queued' | 'already_processed' | 'already_queued' {
    return this.db.transaction(() => {
      const id = bundle.activity.id;
      if (this.db.prepare('SELECT 1 FROM processed_activities WHERE activity_id=?').get(id)) {
        const previous = this.db.prepare("SELECT payload FROM coach_jobs WHERE activity_id=? AND state='complete'")
          .get(id) as {payload: string} | undefined;
        if (previous) {
          const old: WorkoutBundle = JSON.parse(previous.payload);
          if ((bundle.history_days ?? 28) >= (old.history_days ?? 28)
            && Date.parse(bundle.provenance.exported_at) > Date.parse(old.provenance.exported_at)) {
            this.db.prepare("UPDATE coach_jobs SET payload=? WHERE activity_id=? AND state='complete'")
              .run(JSON.stringify(bundle), id);
          }
        }
        return 'already_processed' as const;
      }
      const inserted = this.db.prepare('INSERT OR IGNORE INTO coach_jobs (activity_id,payload) VALUES (?,?)')
        .run(id, JSON.stringify(bundle));
      return inserted.changes ? 'queued' as const : 'already_queued' as const;
    })();
  }
  nextJob(now = Date.now()): Job | undefined {
    return this.db.transaction(() => {
      const job = this.db.prepare(`SELECT * FROM coach_jobs WHERE state='pending' AND next_attempt<=?
        ORDER BY json_extract(payload,'$.activity.start_date_local'), activity_id LIMIT 1`).get(now) as Job | undefined;
      if (job) this.db.prepare("UPDATE coach_jobs SET state='analyzing', attempts=attempts+1 WHERE activity_id=?").run(job.activity_id);
      return job;
    })();
  }
  save(job: Job, analysis: string, notify: boolean): void {
    const bundle: WorkoutBundle = JSON.parse(job.payload);
    const a = bundle.activity;
    this.db.transaction(() => {
      this.db.prepare(`INSERT INTO activity_analyses
        (activity_id,athlete_id,sport,activity_name,activity_date,distance,analysis) VALUES (?,?,?,?,?,?,?)`)
        .run(a.id, this.ownerId, a.sport, a.name, a.start_date_local, a.distance, analysis);
      this.db.prepare('INSERT OR IGNORE INTO processed_activities (activity_id,athlete_id) VALUES (?,?)').run(a.id, this.ownerId);
      this.db.prepare("UPDATE coach_jobs SET state='complete',error=NULL WHERE activity_id=?").run(a.id);
      this.db.prepare("DELETE FROM coach_alerts WHERE activity_id=? AND state='pending'").run(a.id);
      this.db.prepare('INSERT INTO coach_deliveries (activity_id,state) VALUES (?,?)').run(a.id, notify ? 'pending' : 'suppressed');
    })();
  }
  fail(job: Job): void {
    const attempts = job.attempts + 1;
    this.db.prepare('UPDATE coach_jobs SET state=?, error=?, next_attempt=? WHERE activity_id=?')
      .run(attempts >= 5 ? 'failed' : 'pending', 'Model request failed; see service status',
        Date.now() + Math.min(60, 2 ** attempts) * 60000, job.activity_id);
    this.db.prepare('INSERT OR IGNORE INTO coach_alerts (activity_id) VALUES (?)').run(job.activity_id);
  }
  nextDelivery(): Analysis | undefined {
    return this.db.transaction(() => {
      const a = this.db.prepare(`SELECT a.* FROM activity_analyses a JOIN coach_deliveries d USING(activity_id)
        WHERE d.state='pending' ORDER BY a.activity_date LIMIT 1`).get() as Analysis | undefined;
      if (a) {
        this.delivery(a.activity_id, 'sending');
        this.db.prepare("INSERT INTO coach_delivery_attempts(activity_id,state) VALUES (?,'sending')").run(a.activity_id);
      }
      return a;
    })();
  }
  private delivery(id: number, state: string, error: string | null = null): void {
    this.db.prepare('UPDATE coach_deliveries SET state=?,error=?,updated_at=CURRENT_TIMESTAMP WHERE activity_id=?').run(state, error, id);
  }
  finishDelivery(id: number, result: DeliveryResult): void {
    this.db.transaction(() => {
      this.db.prepare(`UPDATE coach_delivery_attempts SET state=?,cause=?,http_status=?,error_code=?,
        retry_after_seconds=?,finished_at=? WHERE activity_id=? AND state='sending'`)
        .run(result.state, result.cause, result.httpStatus, result.errorCode, result.retryAfterSeconds,
          new Date().toISOString(), id);
      this.delivery(id, result.state, result.state === 'sent' ? null : deliveryGuidance(result).summary);
    })();
  }
  deliveryAttempts(id: number) {
    const rows = this.db.prepare(`SELECT t.* FROM coach_delivery_attempts t
      JOIN activity_analyses a ON a.activity_id=t.activity_id
      WHERE t.activity_id=? AND a.athlete_id=? ORDER BY t.id DESC LIMIT 20`).all(id, this.ownerId) as DeliveryDiagnosticRow[];
    return rows.map(row => this.describeDelivery(row));
  }
  private describeDelivery(row: DeliveryDiagnosticRow) {
    const cause = row.state === 'sent' ? null : row.cause ?? 'unclassified';
    const retryAt = row.retry_after_seconds !== null && row.retry_after_seconds !== undefined && row.finished_at
      ? new Date(Date.parse(row.finished_at) + row.retry_after_seconds * 1000).toISOString() : null;
    return { ...row, cause, retry_not_before: retryAt,
      ...(row.state === 'sent'
        ? {summary:'전송 요청에 정상 응답을 받았습니다.',action:'추가 조치가 필요하지 않습니다.',deliveryCheck:''}
        : deliveryGuidance({ cause, httpStatus: row.http_status, errorCode: row.error_code })) };
  }
  deliveryIssues() {
    const rows = this.db.prepare(`SELECT d.activity_id,d.state,t.id AS attempt_id,t.cause,t.http_status,
      t.error_code,t.retry_after_seconds,t.started_at,t.finished_at,d.updated_at
      FROM coach_deliveries d JOIN activity_analyses a USING(activity_id)
      LEFT JOIN coach_delivery_attempts t ON t.id=(SELECT max(id) FROM coach_delivery_attempts WHERE activity_id=d.activity_id)
      WHERE a.athlete_id=? AND d.state IN ('failed','unknown') ORDER BY d.updated_at DESC,d.activity_id LIMIT 100`)
      .all(this.ownerId) as DeliveryDiagnosticRow[];
    return rows.map(row => this.describeDelivery(row));
  }
  deliveryRetryAt(id: number): string | null {
    return this.deliveryAttempts(id)[0]?.retry_not_before ?? null;
  }
  nextAlert(): number | undefined {
    return this.db.transaction(() => {
      const row = this.db.prepare("SELECT activity_id FROM coach_alerts WHERE state='pending' LIMIT 1").get() as { activity_id: number } | undefined;
      if (row) this.alert(row.activity_id, 'sending');
      return row?.activity_id;
    })();
  }
  alert(id: number, state: string): void {
    this.db.prepare('UPDATE coach_alerts SET state=? WHERE activity_id=?').run(state, id);
  }
  retry(id: number, kind: 'analysis' | 'delivery', now = Date.now()): boolean {
    if (kind === 'delivery') {
      const retryAt = this.deliveryRetryAt(id);
      if (retryAt && Date.parse(retryAt) > now) return false;
      if (!this.db.prepare('SELECT 1 FROM activity_analyses WHERE activity_id=? AND athlete_id=?').get(id, this.ownerId)) return false;
    }
    const result = kind === 'analysis'
      ? this.db.prepare("UPDATE coach_jobs SET state='pending',attempts=0,next_attempt=0 WHERE activity_id=? AND state='failed'").run(id)
      : this.db.prepare("UPDATE coach_deliveries SET state='pending',error=NULL WHERE activity_id=? AND state IN ('unknown','failed')").run(id);
    return result.changes > 0;
  }
  analyses(): Analysis[] {
    return this.db.prepare(`SELECT a.*,d.state AS delivery_state FROM activity_analyses a
      LEFT JOIN coach_deliveries d USING(activity_id) WHERE athlete_id=? ORDER BY activity_date DESC, activity_id DESC LIMIT 200`)
      .all(this.ownerId) as Analysis[];
  }
  saveCommentary(id: number, provider: string, model: string, text: string, replace = false): boolean {
    if (!['openai', 'anthropic'].includes(provider) || !/^[a-z0-9_.-]{1,100}$/.test(model)
        || typeof text !== 'string' || !text.trim() || text.length > 1000) {
      throw new Error('Invalid workout commentary');
    }
    return this.db.transaction(() => {
      const existing = this.db.prepare('SELECT * FROM workout_commentaries WHERE athlete_id=? AND activity_id=?')
        .get(this.ownerId,id) as WorkoutCommentary|undefined;
      if (existing) {
        if (!replace || (existing.provider===provider && existing.model===model && existing.text===text.trim())) return false;
        this.db.prepare(`INSERT INTO workout_commentary_history (athlete_id,activity_id,provider,model,text,created_at)
          SELECT athlete_id,activity_id,provider,model,text,created_at FROM workout_commentaries WHERE athlete_id=? AND activity_id=?`)
          .run(this.ownerId,id);
        return this.db.prepare(`UPDATE workout_commentaries SET provider=?,model=?,text=?,created_at=CURRENT_TIMESTAMP
          WHERE athlete_id=? AND activity_id=?`).run(provider,model,text.trim(),this.ownerId,id).changes===1;
      }
      return this.db.prepare(`INSERT OR IGNORE INTO workout_commentaries (athlete_id,activity_id,provider,model,text)
        SELECT athlete_id,activity_id,?,?,? FROM activity_analyses WHERE athlete_id=? AND activity_id=?`)
        .run(provider, model, text.trim(), this.ownerId, id).changes === 1;
    })();
  }

  nextCommentary(since: string, now = Date.now()): Job | undefined {
    return this.db.prepare(`SELECT j.activity_id,j.payload,j.state,coalesce(f.attempts,0) AS attempts
      FROM activity_analyses a JOIN coach_jobs j USING(activity_id)
      LEFT JOIN workout_commentaries c ON c.athlete_id=a.athlete_id AND c.activity_id=a.activity_id
      LEFT JOIN workout_commentary_failures f ON f.athlete_id=a.athlete_id AND f.activity_id=a.activity_id
      WHERE a.athlete_id=? AND a.activity_date>=? AND j.state='complete' AND c.activity_id IS NULL
        AND coalesce(f.attempts,0)<3 AND coalesce(f.retry_at,0)<=?
      ORDER BY a.activity_date DESC,a.activity_id DESC LIMIT 1`).get(this.ownerId, since, now) as Job | undefined;
  }

  failCommentary(id: number, now = Date.now()): void {
    this.db.prepare(`INSERT INTO workout_commentary_failures VALUES (?,?,1,?)
      ON CONFLICT(athlete_id,activity_id) DO UPDATE SET attempts=attempts+1,retry_at=excluded.retry_at`)
      .run(this.ownerId, id, now + 15 * 60000);
  }

  workoutAnalyses(options: { onlyCommentary?: boolean; id?: number; limit: number; offset?: number }): AnalysisWithCommentary[] {
    return this.db.prepare(`SELECT a.*,d.state AS delivery_state,c.text AS commentary,c.model AS commentary_model
      FROM activity_analyses a LEFT JOIN coach_deliveries d USING(activity_id)
      LEFT JOIN workout_commentaries c ON c.athlete_id=a.athlete_id AND c.activity_id=a.activity_id
      WHERE a.athlete_id=@owner AND (@id IS NULL OR a.activity_id=@id)
        AND (@onlyCommentary=0 OR c.activity_id IS NOT NULL)
      ORDER BY a.activity_date DESC,a.activity_id DESC LIMIT @limit OFFSET @offset`)
      .all({owner: this.ownerId, id: options.id ?? null, onlyCommentary: Number(!!options.onlyCommentary),
        limit: options.limit, offset: options.offset ?? 0}) as AnalysisWithCommentary[];
  }

  saveSwimCatalog(records: SwimRecord[]): void {
    const upsert = this.db.prepare(`INSERT INTO swim_catalog VALUES (?,?,?,?,?)
      ON CONFLICT(athlete_id,activity_id) DO UPDATE SET
      start_local=excluded.start_local,distance=excluded.distance,moving_time=excluded.moving_time`);
    this.db.transaction(() => {
      for (const r of records) upsert.run(this.ownerId, r.activity_id, r.start_local, r.distance, r.moving_time);
    })();
  }
  swim(id: number): SwimRecord | undefined {
    return this.db.prepare(`SELECT activity_id,start_local,distance,moving_time FROM swim_catalog
      WHERE athlete_id=@owner AND activity_id=@id
      UNION ALL SELECT activity_id,activity_date,distance,NULL FROM activity_analyses
      WHERE athlete_id=@owner AND activity_id=@id AND sport='swimming' LIMIT 1`)
      .get({owner:this.ownerId,id}) as SwimRecord | undefined;
  }
  swimsOn(date: string): SwimRecord[] {
    return this.db.prepare(`SELECT activity_id,start_local,distance,moving_time FROM swim_catalog
      WHERE athlete_id=@owner AND start_local>=@date AND start_local<@end
      UNION ALL SELECT a.activity_id,a.activity_date,a.distance,NULL FROM activity_analyses a
      WHERE a.athlete_id=@owner AND a.sport='swimming' AND substr(a.activity_date,1,10)=@date
        AND NOT EXISTS (SELECT 1 FROM swim_catalog c WHERE c.athlete_id=@owner AND c.activity_id=a.activity_id)
      ORDER BY start_local,activity_id`).all({owner:this.ownerId,date,end:`${date}U`}) as SwimRecord[];
  }
  swimNote(id: number): SwimNote | undefined {
    return this.db.prepare('SELECT url,body FROM swim_notes WHERE athlete_id=? AND activity_id=?')
      .get(this.ownerId,id) as SwimNote | undefined;
  }
  swimIdForNoteUrl(url: string): number | undefined {
    const row = this.db.prepare('SELECT activity_id FROM swim_notes WHERE athlete_id=? AND url=?')
      .get(this.ownerId,url) as { activity_id: number } | undefined;
    return row?.activity_id;
  }
  recentLinkedSwims(): SwimRecord[] {
    const rows = this.db.prepare('SELECT activity_id FROM swim_notes WHERE athlete_id=? ORDER BY rowid DESC LIMIT 20')
      .all(this.ownerId) as { activity_id: number }[];
    return rows.map(r => this.swim(r.activity_id)).filter((r): r is SwimRecord => r !== undefined);
  }
  saveSwimNote(id: number, note: SwimNote, replace: boolean, review = false): boolean {
    return this.db.transaction(() => {
      if (!this.swim(id)) return false;
      const duplicate = note.url && this.db.prepare('SELECT 1 FROM swim_notes WHERE athlete_id=? AND url=? AND activity_id<>?')
        .get(this.ownerId,note.url,id);
      const previous = this.swimNote(id);
      if (duplicate || (!replace && previous)) return false;
      if (previous && previous.url === note.url && previous.body === note.body) return true;
      this.db.prepare(`INSERT INTO swim_notes VALUES (?,?,?,?) ON CONFLICT(athlete_id,activity_id)
        DO UPDATE SET url=excluded.url,body=excluded.body`).run(this.ownerId,id,note.url,note.body);
      this.deleteSwimReview(id);
      if (review) this.queueSwimReview(id);
      return true;
    })();
  }
  removeSwimNote(id: number): void {
    this.db.transaction(() => {
      this.deleteSwimReview(id);
      this.db.prepare('DELETE FROM swim_notes WHERE athlete_id=? AND activity_id=?').run(this.ownerId,id);
    })();
  }
  private deleteSwimReview(id: number): void {
    this.db.prepare('DELETE FROM swim_note_reviews WHERE athlete_id=? AND activity_id=?').run(this.ownerId,id);
  }
  queueSwimReview(id: number): void {
    this.db.prepare(`INSERT INTO swim_note_reviews (athlete_id,activity_id,revision)
      SELECT athlete_id,activity_id,? FROM swim_notes WHERE athlete_id=? AND activity_id=?
      ON CONFLICT(athlete_id,activity_id) DO UPDATE SET revision=excluded.revision,
        state='pending', analysis=NULL, attempts=0, next_attempt=0
      WHERE swim_note_reviews.state IN ('failed','needs_body')`).run(randomUUID(),this.ownerId,id);
  }
  swimReview(id: number): SwimReview | undefined {
    return this.db.prepare('SELECT * FROM swim_note_reviews WHERE athlete_id=? AND activity_id=?')
      .get(this.ownerId,id) as SwimReview | undefined;
  }
  nextSwimReview(now = Date.now()): SwimReview | undefined {
    return this.db.prepare(`UPDATE swim_note_reviews SET state='analyzing', attempts=attempts+1
      WHERE athlete_id=@owner AND activity_id=(SELECT activity_id FROM swim_note_reviews
        WHERE athlete_id=@owner AND state='pending' AND next_attempt<=@now ORDER BY next_attempt,activity_id LIMIT 1)
      RETURNING *`).get({owner:this.ownerId,now}) as SwimReview | undefined;
  }
  finishSwimReview(job: SwimReview, state: 'complete' | 'failed' | 'needs_body' | 'pending', analysis: string | null = null): void {
    const next = state === 'pending' ? Date.now() + 2 ** job.attempts * 60000 : 0;
    this.db.prepare(`UPDATE swim_note_reviews SET state=?,analysis=?,next_attempt=?
      WHERE athlete_id=? AND activity_id=? AND revision=? AND state='analyzing'`)
      .run(state,analysis,next,this.ownerId,job.activity_id,job.revision);
  }
  swimReviewBundle(id: number): WorkoutBundle | undefined {
    if (!this.swim(id)) return undefined;
    const row = this.db.prepare('SELECT payload FROM coach_jobs WHERE activity_id=?').get(id) as {payload:string} | undefined;
    if (!row) return undefined;
    const bundle = JSON.parse(row.payload) as WorkoutBundle;
    return bundle.activity.sport === 'swimming' ? bundle : undefined;
  }
  status(): unknown {
    return {
      jobs: this.db.prepare('SELECT state, count(*) AS count FROM coach_jobs GROUP BY state').all(),
      deliveries: this.db.prepare('SELECT state,count(*) AS count FROM coach_deliveries GROUP BY state').all(),
      alerts: this.db.prepare('SELECT state,count(*) AS count FROM coach_alerts GROUP BY state').all(),
      analyses: this.db.prepare('SELECT sport,count(*) AS count FROM activity_analyses GROUP BY sport').all(),
      delivery_issues: this.deliveryIssues(),
    };
  }
  close(): void { this.db.close(); }
}
