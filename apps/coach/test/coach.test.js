const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const Database = require('better-sqlite3');
const { CoachStore } = require('../dist/store');
const { createApp } = require('../dist/app');
const { CoachWorker, sendNotification } = require('../dist/services/worker');
const { analyze, analyzeSwimReview, buildPrompt, swimEvidence, renderAnalysis } = require('../dist/services/analysis');
const { modelConfig, createModelRequest } = require('../dist/services/modelProvider');
const { validateBundle } = require('../dist/types/workout');
const { automaticSwim, readDiaryHtml, rankSwims, diaryUrl } = require('../dist/services/swimNotes');

function bundle(id = 1000000000001, sport = 'swimming') {
  return {
    schema_version: 1,
    activity: { id, name: 'Synthetic workout', sport, type: {swimming:'Swim',cycling:'Ride',running:'Run'}[sport],
      sport_type: {swimming:'Swim',cycling:'Ride',running:'Run'}[sport], distance: 1000, moving_time: 1200,
      elapsed_time: 1800, average_speed: 1000/1200, max_speed: 2, average_heartrate: null,
      max_heartrate: null, start_date_local: '2026-01-04T07:00:00', is_indoor: false,
      device_name: null, total_elevation_gain: null },
    metrics: {np_computed:null,intensity_factor:null,tss:null,ftp_watts:null,ftp_date:null,swim_rest_included:true},
    laps: [], streams: {}, recent: [], stream_summary: {},
    provenance:{pipeline_run:'synthetic-run',exported_at:'2026-01-04T01:00:00Z',quality_checked:true,source:'trisplit-gold',limitations:[]},
  };
}
function memory() { return new CoachStore(':memory:', 42); }
const sent = () => ({state:'sent',cause:null,httpStatus:200,errorCode:null,retryAfterSeconds:null});

test('Claude and GPT use the same workout schema and can also analyze a swim diary', async () => {
  const swim = bundle();
  const findings = JSON.parse(buildPrompt(swim).split('관측 자료 JSON:\n')[1]).findings;
  const evidenceId = findings[0].id;
  const structured = JSON.stringify({
    observations: [evidenceId],
    interpretation: { text: '기기에 수영 거리 1km가 기록됐습니다.', evidence_ids: [evidenceId] },
    next_step: null,
    question: null,
  });
  const note = '후반에 오른팔 호흡을 연습했다.';
  const review = '후기에는 후반에 오른팔 호흡을 연습했다고 적었습니다.';
  const env = { ANTHROPIC_API_KEY: 'synthetic-anthropic', OPENAI_API_KEY: 'synthetic-openai' };
  const outputs = [];
  for (const [provider, model] of [['anthropic', 'claude-sonnet-5-5'], ['openai', 'gpt-6.2-sol']]) {
    const config = modelConfig({ ...env, COACH_PROVIDER: provider, COACH_MODEL: model });
    const anthropic = provider === 'anthropic';
    const calls = [];
    const request = createModelRequest(config, env, async (url, init) => {
      const body = JSON.parse(init.body);
      calls.push(body);
      assert.equal(body.model, model);
      assert.equal(init.redirect, 'error');
      assert.equal(url, anthropic ? 'https://api.anthropic.com/v1/messages' : 'https://api.openai.com/v1/responses');
      assert.equal(init.headers['x-api-key'], anthropic ? env.ANTHROPIC_API_KEY : undefined);
      assert.equal(init.headers.authorization, anthropic ? undefined : 'Bearer ' + env.OPENAI_API_KEY);
      assert.equal(body.store, anthropic ? undefined : false);
      const text = calls.length === 1 ? structured : review;
      return Response.json(anthropic
        ? { stop_reason: 'end_turn', content: [{ type: 'text', text }],
          usage: { input_tokens: 101, output_tokens: 11, cache_read_input_tokens: 10 } }
        : { status: 'completed', output: [{ type: 'message', status: 'completed',
          content: [{ type: 'output_text', text }] }],
          usage: { input_tokens: 111, output_tokens: 11, input_tokens_details: { cached_tokens: 10 } } });
    });
    outputs.push(await analyze(swim, request));
    assert.equal(await analyzeSwimReview(swim.activity, note, swim, request), review);
    const [workout, diary] = calls;
    const format = anthropic ? workout.output_config.format : workout.text.format;
    assert.ok(format.schema.properties.observations.items.enum.includes(evidenceId));
    assert.equal(workout.tools, undefined);
    assert.match(anthropic ? diary.messages[0].content : diary.input, /오른팔 호흡을 연습했다/);
    assert.equal(diary.output_config ?? diary.text, undefined);
  }
  assert.deepEqual(outputs[0], outputs[1]);
  assert.match(outputs[0].text, /수영 거리 1km/);
  assert.deepEqual(outputs[0].usage, {
    input_tokens: 111, output_tokens: 11, cached_input_tokens: 10, cache_creation_input_tokens: 0,
  });
});

test('invalid provider settings, incomplete results and evidence invented by either model fail', async () => {
  assert.deepEqual(modelConfig({}), { provider: 'anthropic', model: 'claude-sonnet-4-6' });
  assert.throws(() => modelConfig({ COACH_PROVIDER: 'unknown' }), /Invalid COACH_PROVIDER/);
  assert.throws(() => modelConfig({ COACH_PROVIDER: 'openai' }), /Missing COACH_MODEL/);
  assert.throws(() => modelConfig({ COACH_PROVIDER: 'openai', COACH_MODEL: 'claude-sonnet-4-6' }), /does not match/);
  const openai = modelConfig({ COACH_PROVIDER: 'openai', COACH_MODEL: 'gpt-6.2-sol' });
  assert.throws(() => createModelRequest(openai, { ANTHROPIC_API_KEY: 'synthetic' }), /Missing OPENAI_API_KEY/);
  const env = { OPENAI_API_KEY: 'synthetic' };
  const incomplete = createModelRequest(openai, env, async () => Response.json({
    status: 'incomplete', output: [{ type: 'message', content: [{ type: 'output_text', text: '일부 응답' }] }],
  }));
  await assert.rejects(analyze(bundle(), incomplete), /Incomplete analysis/);
  await assert.rejects(analyze(bundle(), async () => ({
    text: JSON.stringify({ observations: ['invented'], interpretation: null, next_step: null, question: null }),
  })), /Invalid structured observations/);
});

test('all three sports accept the shared contract; GPS and future context are rejected', () => {
  for (const sport of ['swimming','running','cycling']) validateBundle(bundle(1,sport));
  const gps = bundle(); gps.activity.start_latlng = [37,127]; assert.throws(()=>validateBundle(gps));
  const future = bundle(); future.recent=[{id:2,sport:'running',date:'2026-01-05T07:00:00',distance:1000,moving_time:300}];
  assert.throws(()=>validateBundle(future));
  const hidden = bundle(); hidden.streams.latlng=[]; assert.throws(()=>validateBundle(hidden));
  const unchecked = bundle(); unchecked.provenance.quality_checked=false; assert.throws(()=>validateBundle(unchecked));
});

test('weekly windows use all recorded sports and swim comparisons require compatible pool evidence', () => {
  const b = bundle();
  b.activity.start_date_local = '2026-02-04T07:00:00';
  b.activity.type = b.activity.sport_type = 'OpenWaterSwim';
  b.metrics.pool_length_m = 25;
  const swim = {sport:'swimming', type:'Swim', distance:1000, moving_time:1200,
    average_speed:0.8, average_heartrate:null, is_indoor:false, swim_rest_included:true};
  b.recent = [
    {...swim, id:1, date:'2026-01-28T07:00:00', pool_length_m:25},
    {...swim, id:2, date:'2026-01-28T06:59:59', pool_length_m:50},
    {...swim, id:3, date:'2026-01-07T07:00:00', pool_length_m:25, swim_rest_included:false},
    {...swim, id:4, date:'2026-01-26T07:00:00', sport:'running', type:'Run'},
  ];
  validateBundle(b);
  const evidence = JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);
  assert.deepEqual(evidence.recorded_volume_by_7_day_window.map(w => w.swimming.sessions), [1,1,0,1]);
  assert.equal(evidence.recorded_volume_by_7_day_window[1].running.moving_seconds, 1200);
  assert.deepEqual(evidence.comparable_sessions.map(r => r.id), [1]);
  b.recent[2].date = '2026-01-07T06:59:59';
  assert.throws(() => validateBundle(b), /historical context/);
});

test('cycling compares measured session NP and time only with available heart rate', () => {
  const b = bundle(10, 'cycling');
  b.metrics.np_computed = 200;
  b.activity.average_heartrate = 140;
  const ride = {sport:'cycling', type:'Ride', distance:5000, moving_time:1200,
    date:'2026-01-03T07:00:00', average_speed:4, average_heartrate:145, is_indoor:false, swim_rest_included:false};
  b.recent = [{...ride,id:1,np_computed:205}, {...ride,id:2,np_computed:null},
    {...ride,id:3,np_computed:195,average_heartrate:null}, {...ride,id:4,np_computed:150}];
  validateBundle(b);
  const evidence = JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);
  assert.deepEqual(evidence.comparable_sessions.map(r => r.id), [1]);
  assert.equal(evidence.recorded_volume_by_7_day_window[0].cycling.sessions, 4);
});

test('unknown swim environments and unseparated waiting cannot become open-water or active-pace evidence', () => {
  const b = bundle();
  b.activity.type = b.activity.sport_type = 'OpenWaterSwim';
  b.laps = [{id:1,name:'Lap',distance:1000,moving_time:1200,elapsed_time:1200,
    average_speed:1000/1200,max_speed:1,lap_index:1}];
  const evidence = JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);
  assert.equal(evidence.swim.environment,'unknown');
  assert.equal(evidence.swim.swim_seconds,null);
  assert.equal(evidence.swim.pace_s_per_100m,null);
  assert.equal(evidence.activity.type,undefined);
  assert.equal(evidence.activity.average_speed,undefined);
  b.metrics.pool_length_m=25;
  b.metrics.swim_session_type='lesson';
  validateBundle(b);
  assert.equal(swimEvidence(b).environment,'pool');
  assert.equal(swimEvidence(b).session_type,'lesson');
});

test('swim weekly time bases remain separate and older comparison history stays out of volume totals', () => {
  const b=bundle();b.history_days=84;
  const swim={sport:'swimming',type:'Swim',distance:1000,moving_time:1200,
    average_speed:0.8,average_heartrate:null,is_indoor:false,pool_length_m:25};
  b.metrics.pool_length_m=25;
  b.recent=[{...swim,id:1,date:'2026-01-03T07:00:00',swim_rest_included:true},
    {...swim,id:2,date:'2026-01-02T07:00:00',swim_rest_included:false},
    {...swim,id:3,date:'2025-11-04T07:00:00',swim_rest_included:true}];
  validateBundle(b);
  const e=JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);
  assert.equal(e.recorded_volume_by_7_day_window[0].swimming.sessions,2);
  assert.equal(e.recorded_volume_by_7_day_window[0].swimming.moving_seconds,null);
  assert.equal(e.recorded_volume_by_7_day_window[0].swimming.rest_included_recorded_seconds,1200);
  assert.equal(e.recorded_volume_by_7_day_window[0].swimming.other_recorded_moving_seconds,1200);
  assert.deepEqual(e.comparable_sessions.map(r=>r.id),[1,3]);
  delete b.history_days;
  assert.throws(()=>validateBundle(b),/historical context/);
});

test('nearby Zwift records supply temporal context without becoming an independent comparison', () => {
  const b=bundle(10,'cycling');b.activity.type=b.activity.sport_type='VirtualRide';
  b.activity.is_indoor=true;b.activity.device_name='ZWIFT';
  const ride={id:1,sport:'cycling',type:'VirtualRide',name:'Synthetic workout',date:'2026-01-04T06:29:32',
    elapsed_time:1800,moving_time:1800,distance:10000,average_speed:5,average_heartrate:140,
    is_indoor:true,device_name:'ZWIFT',swim_rest_included:false,np_computed:250};
  b.recent=[ride];validateBundle(b);
  const e=JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);
  assert.equal(e.preceding_ride.gap_seconds,28);
  assert.equal(e.preceding_ride.combined_recorded_moving_seconds,3000);
  assert.deepEqual(e.comparable_sessions,[]);
  b.recent[0].elapsed_time=1900;
  assert.equal(JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]).preceding_ride,undefined);
});

test('same workout names are compared even when the observed performance differs', () => {
  const b=bundle(10,'cycling');b.activity.name='Threshold 3×12';
  b.metrics.np_computed=250;
  b.recent=[{id:1,sport:'cycling',type:'Ride',name:'Threshold 3×12',date:'2026-01-03T07:00:00',
    moving_time:2400,distance:10000,average_speed:4,average_heartrate:null,
    is_indoor:false,swim_rest_included:false,np_computed:190}];
  validateBundle(b);
  const e=JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);
  assert.deepEqual(e.comparable_sessions.map(r=>r.id),[1]);
});

test('bounded cycling summaries reject coordinates and impossible window durations', () => {
  const b=bundle(10,'cycling');
  b.cycling={resolution_seconds:30,block_threshold_watts:224,sustained_blocks:[],time_windows:[{
    start_seconds:0,end_seconds:300,power_seconds:270,power_coverage:0.9,
    average_watts:250,heartrate_seconds:0,average_heartrate:null}]};
  validateBundle(b);
  b.cycling.time_windows[0].lat=37;
  assert.throws(()=>validateBundle(b),/power window/);
  delete b.cycling.time_windows[0].lat;
  b.cycling.time_windows[0].power_seconds=400;
  assert.throws(()=>validateBundle(b),/power window/);
});

test('power-block evidence cannot be compared with historical whole-session summaries', () => {
  const b=bundle(10,'cycling');b.metrics.np_computed=250;
  b.activity.average_heartrate=140;
  b.recent=[{id:1,sport:'cycling',type:'Ride',date:'2026-01-03T07:00:00',
    moving_time:1200,distance:10000,average_speed:4,average_heartrate:140,
    is_indoor:false,swim_rest_included:false,np_computed:250}];
  b.metrics.ftp_watts=280;
  b.cycling={resolution_seconds:30,block_threshold_watts:224,time_windows:[],sustained_blocks:[{
    start_seconds:900,end_seconds:1590,power_seconds:690,power_coverage:1,
    average_watts:250,heartrate_seconds:690,average_heartrate:160}]};
  validateBundle(b);
  const e=JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);
  assert.deepEqual(e.comparable_sessions,[]);
  assert.equal(e.cycling.sustained_blocks.length,1);
  assert.match(e.findings.find(f=>f.id==='power_blocks').text,/11분 30초/);
});

test('a notification needs an interpretation and retains supported numbers in it', () => {
  const facts=[{id:'one',text:'거리는 650m입니다.'},{id:'two',text:'이전 거리는 775m입니다. 차이는 125m입니다.'}];
  const input={observations:['one'],interpretation:{text:'이전 775m보다 125m 줄어 이번 기록의 수영량이 작습니다.',
    evidence_ids:['one','two']},next_step:null,question:null};
  assert.equal(renderAnalysis(input,facts),'이전 775m보다 125m 줄어 이번 기록의 수영량이 작습니다.');
  for (const observations of [[],['unknown'],['one','one'],['one','two','one']])
    assert.throws(()=>renderAnalysis({...input,observations},facts));
  assert.throws(()=>renderAnalysis({...input,interpretation:null,question:'강습인가요?'},facts));
  assert.throws(()=>renderAnalysis({...input,interpretation:{text:'의미.',evidence_ids:['missing']}},facts));
  assert.throws(()=>renderAnalysis({...input,next_step:{text:'후속 행동.',evidence_ids:['missing']}},facts));
  const ratioFacts=[{id:'summary',text:'기록된 비중은 29.3%입니다.'}];
  assert.match(renderAnalysis({observations:['summary'],interpretation:{text:'가장 긴 대기가 전체의 약 29%입니다.',
    evidence_ids:['summary']},next_step:null,question:null},ratioFacts),/약 29%/);
  const timeFacts=[{id:'summary',text:'전체 시간이 5분 54초 짧아졌습니다.'}];
  assert.match(renderAnalysis({observations:['summary'],interpretation:{text:'세션이 약 6분 짧아졌습니다.',
    evidence_ids:['summary']},next_step:null,question:null},timeFacts),/약 6분/);
});

test('available historical context must contribute to the interpretation', () => {
  const facts=[{id:'summary',text:'650m 기록입니다.'},{id:'swim_comparison',text:'직전 775m보다 125m 적습니다.'}];
  const input={observations:['summary'],interpretation:{text:'수영 기록이 저장됐습니다.',evidence_ids:['summary']},next_step:null,question:null};
  assert.throws(()=>renderAnalysis(input,facts),/Missing historical interpretation/);
  input.interpretation={text:'직전보다 125m 적어 수영량이 작아진 기록입니다.',evidence_ids:['swim_comparison']};
  assert.match(renderAnalysis(input,facts),/125m/);
});

test('swim baseline selection uses compatible measurement conditions without filtering out longer sessions', () => {
  const b=bundle(10);b.activity.distance=650;b.activity.moving_time=720;b.activity.elapsed_time=2652;
  b.activity.device_name='Synthetic Watch';b.metrics.pool_length_m=25;b.metrics.swim_rest_included=false;
  b.metrics.swim_measurement_status='rest_separated';
  const swim={sport:'swimming',type:'Swim',moving_time:960,elapsed_time:3006,
    average_speed:null,average_heartrate:null,is_indoor:false,pool_length_m:25,
    device_name:'Synthetic Watch',swim_rest_included:false,swim_measurement_status:'rest_separated'};
  b.recent=[{...swim,id:1,date:'2026-01-03T07:00:00',distance:775},
    {...swim,id:2,date:'2026-01-02T07:00:00',distance:850},
    {...swim,id:3,date:'2026-01-01T07:00:00',distance:750},
    {...swim,id:4,date:'2026-01-03T08:00:00',distance:2000,swim_measurement_status:'unverified'},
    {...swim,id:5,date:'2026-01-02T08:00:00',distance:3000,device_name:'Other Watch'},
    {...swim,id:6,date:'2026-01-01T08:00:00',distance:4000,pool_length_m:50}];
  validateBundle(b);
  const e=JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);
  const baseline=e.findings.find(f=>f.id==='swim_baseline').text;
  assert.match(baseline,/3건/);assert.match(baseline,/750~850m/);assert.match(baseline,/중앙값 775m/);
  const comparison=e.findings.find(f=>f.id==='swim_comparison').text;
  assert.match(comparison,/125m\(16\.1%\) 감소/);assert.match(comparison,/5분 54초 단축/);
  assert.ok(e.findings.some(f=>f.id==='swim_moving_comparison'));
  b.metrics.swim_measurement_status='unverified';
  const blocked=JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);
  assert.ok(!blocked.findings.some(f=>f.id==='swim_baseline'));
});

test('legacy analyses from multiple owners and processed-only activities survive migration without resending', () => {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'coach-migration-')); const file=path.join(dir,'copy.db');
  const legacy=new Database(file);
  legacy.exec(`CREATE TABLE swim_analyses (activity_id INTEGER UNIQUE,athlete_id INTEGER,activity_name TEXT,activity_date TEXT,distance INTEGER,analysis TEXT,processed_at TEXT);
    CREATE TABLE processed_activities (id INTEGER PRIMARY KEY,activity_id INTEGER UNIQUE,athlete_id INTEGER,processed_at TEXT);
    INSERT INTO swim_analyses VALUES (1,42,'Old swim','2025-01-01',500,'original text','2025-01-01');
    INSERT INTO swim_analyses VALUES (2,99,'Other owner','2025-01-02',600,'second text','2025-01-02');
    INSERT INTO processed_activities VALUES (1,3,42,'2025-01-03');`); legacy.close();
  const store=new CoachStore(file,42);
  try {
    assert.equal(store.analyses().length,1); assert.equal(store.analyses()[0].analysis,'original text');
    assert.equal(store.db.prepare('SELECT count(*) n FROM activity_analyses').get().n,2);
    for(const id of [1,2,3]) assert.equal(store.enqueue(bundle(id)),'already_processed');
    assert.equal(store.nextDelivery(),undefined);
    assert.equal(store.db.prepare('SELECT count(*) n FROM swim_analyses').get().n,2);
  } finally {store.close();fs.rmSync(dir,{recursive:true,force:true});}
});

test('repeated ingestion and worker ticks produce one model call and one notification per activity', async () => {
  const store=memory();let calls=0,sends=0;
  try {
    for(const [id,sport] of [[1,'swimming'],[2,'running'],[3,'cycling']]) {
      assert.equal(store.enqueue(bundle(id,sport)),'queued');assert.equal(store.enqueue(bundle(id,sport)),'already_queued');
    }
    const worker=new CoachWorker(store,async()=>{calls++;return 'Observed evidence.';},async()=>{sends++;return sent();});
    for(let i=0;i<5;i++) await worker.tick();
    assert.equal(calls,3);assert.equal(sends,3);assert.equal(store.analyses().length,3);
    assert.equal(store.enqueue(bundle(1)),'already_processed');
    assert.deepEqual(new Set(store.analyses().map(a=>a.sport)),new Set(['swimming','running','cycling']));
  } finally {store.close();}
});

test('newer confirmed context refreshes a completed workout without repeating analysis or delivery', async () => {
  const store=memory();let calls=0,sends=0;
  try {
    const original=bundle(1);
    store.enqueue(original);
    const worker=new CoachWorker(store,async()=>{calls++;return 'Original analysis';},async()=>{sends++;return sent();});
    await worker.tick();
    const updated=structuredClone(original);
    updated.history_days=84;updated.metrics.pool_length_m=25;updated.metrics.swim_session_type='lesson';
    updated.provenance.exported_at='2026-01-05T01:00:00Z';
    assert.equal(store.enqueue(updated),'already_processed');
    assert.equal(store.swimReviewBundle(1).metrics.swim_session_type,'lesson');
    assert.equal(store.enqueue(original),'already_processed');
    const downgrade=structuredClone(original);downgrade.provenance.exported_at='2026-01-06T01:00:00Z';
    store.enqueue(downgrade);
    assert.equal(store.swimReviewBundle(1).metrics.pool_length_m,25);
    await worker.tick();
    assert.equal(calls,1);assert.equal(sends,1);
    assert.equal(store.analyses()[0].analysis,'Original analysis');
  } finally {store.close();}
});

test('failed model calls remain unprocessed and page only once; empty output cannot become processed', async () => {
  const store=memory();let alerts=0;
  try {
    store.enqueue(bundle(1));
    const worker=new CoachWorker(store,async()=>{throw new Error('SECRET_REQUEST');},async()=> sent(),async()=>{alerts++;return sent();});
    for(let i=0;i<5;i++) {store.db.prepare('UPDATE coach_jobs SET next_attempt=0').run();await worker.tick();}
    assert.equal(alerts,1);assert.equal(store.analyses().length,0);
    assert.equal(store.db.prepare('SELECT count(*) n FROM processed_activities').get().n,0);
    assert.equal(store.db.prepare('SELECT state FROM coach_jobs').get().state,'failed');
    assert.ok(!JSON.stringify(store.status()).includes('SECRET_REQUEST'));
    assert.equal(store.retry(1,'analysis'),true);
    await new CoachWorker(store,async()=> '').tick();assert.equal(store.analyses().length,0);
  } finally {store.close();}
});

test('delivery uncertainty is durable across restart and does not automatically resend', async () => {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'coach-delivery-')); const file=path.join(dir,'copy.db');
  let store=new CoachStore(file,42);store.enqueue(bundle(1));
  const job=store.nextJob();store.save(job,'Saved before delivery',true);store.nextDelivery();store.close();
  store=new CoachStore(file,42);let sends=0;
  try {
    await new CoachWorker(store,async()=>{throw new Error('must not analyze');},async()=>{sends++;return sent();}).tick();
    assert.equal(sends,0);assert.equal(store.db.prepare('SELECT state FROM coach_deliveries').get().state,'unknown');
    assert.equal(store.enqueue(bundle(1)),'already_processed');
    assert.equal(store.retry(1,'delivery'),true);
    await new CoachWorker(store,async()=> '',async()=>{sends++;return sent();}).tick();assert.equal(sends,1);
  } finally {store.close();fs.rmSync(dir,{recursive:true,force:true});}
});

test('swim wall-rest reconstruction retains distance and refuses sensor gaps', () => {
  const b=bundle();b.activity.distance=50;
  b.streams={time:[0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17],
    distance:[0,5,10,15,20,24.8,24.9,25,25,25,25,25,25,25,25,25,35,50]};
  const evidence=swimEvidence(b);assert.match(evidence.timing_basis,/stream-derived/);assert.ok(evidence.rest_seconds>=10);
  assert.equal(evidence.laps.reduce((s,l)=>s+l.distance,0),50);
  b.streams.time[12]=100;assert.doesNotMatch(swimEvidence(b).timing_basis,/stream-derived/);
  const prompt=buildPrompt(bundle(1,'running'));assert.match(prompt,/증상 자료는 제공되지/);assert.match(prompt,/Training Companion/);
});

test('API authentication, cutover, signed sessions and HTML escaping protect private history', async () => {
  const store=memory();store.enqueue(bundle(1));store.save(store.nextJob(),'<script>secret()</script>',false);
  const key='a'.repeat(32),secret='b'.repeat(32);
  const app=createApp(store,{ingestToken:key,adminToken:key,sessionSecret:secret,secureCookie:false,since:'2026-01-01',reportUrl:'https://report.example',swimReviews:true});
  const server=app.listen(0,'127.0.0.1');await new Promise(r=>server.once('listening',r));
  const url=`http://127.0.0.1:${server.address().port}`;
  try {
    assert.equal((await fetch(url+'/api/status')).status,403);
    assert.equal((await fetch(url+'/dashboard',{headers:{Cookie:'athlete_id=42'},redirect:'manual'})).status,302);
    const auth={Authorization:`Bearer ${key}`,'Content-Type':'application/json'};
    const before=bundle(4);before.activity.start_date_local='2025-12-31T07:00:00';
    assert.equal((await (await fetch(url+'/api/workouts',{method:'POST',headers:auth,body:JSON.stringify(before)})).json()).status,'before_cutover');
    const login=await fetch(url+'/login',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:`token=${key}`,redirect:'manual'});
    assert.equal(login.status,302);const cookie=login.headers.get('set-cookie').split(';')[0];
    const html=await (await fetch(url+'/dashboard',{headers:{Cookie:cookie}})).text();
    assert.ok(html.includes('&lt;script&gt;secret()&lt;/script&gt;'));assert.ok(!html.includes('<script>secret()'));
    assert.equal((await fetch(url+'/workout-commentary/1',{redirect:'manual'})).headers.get('location'),
      '/login?next=%2Fworkout-commentary%2F1');
    const afterLogin = await fetch(url+'/login',{method:'POST',redirect:'manual',
      headers:{'Content-Type':'application/x-www-form-urlencoded'},
      body:new URLSearchParams({token:key,next:'/workout-commentary/1'})});
    assert.equal(afterLogin.headers.get('location'),'/workout-commentary/1');
    assert.equal(store.saveCommentary(1,'openai','gpt-6.2-sol','<script>commentary()</script>'),true);
    const latest=bundle(10,'cycling'); latest.activity.start_date_local='2026-02-04T07:00:00';
    store.enqueue(latest); store.save(store.nextJob(),'Latest workout summary',false);
    const main=await (await fetch(url+'/dashboard',{headers:{Cookie:cookie}})).text();
    assert.match(main,/Latest workout summary/);
    assert.match(main,/&lt;script&gt;commentary/);
    assert.ok(main.indexOf('Latest workout summary') < main.indexOf('&lt;script&gt;commentary()'));
    for (const route of ['/workout-commentary','/workout-commentary/1']) {
      const response=await fetch(url+route,{headers:{Cookie:cookie}});
      assert.equal(response.status,200);
      const body=await response.text();
      assert.match(body,/GPT-6.2 Sol/);
      assert.match(body,/&lt;script&gt;commentary\(\)/);
      assert.doesNotMatch(body,/<script>commentary\(\)|Latest workout summary/);
    }
    const reportApi='/api/report-commentary/1';
    const origin='https://report.example';
    const response=await fetch(url+reportApi,{headers:{Cookie:cookie,Origin:origin}});
    assert.equal(response.status,200);
    assert.equal(response.headers.get('access-control-allow-origin'),origin);
    assert.equal(response.headers.get('access-control-allow-credentials'),'true');
    assert.equal(response.headers.get('cache-control'),'no-store');
    assert.deepEqual(await response.json(),{text:'<script>commentary()</script>',model:'GPT-6.2 Sol'});
    assert.equal((await fetch(url+reportApi,{headers:{Origin:origin}})).status,401);
    assert.equal((await fetch(url+reportApi,{headers:{Origin:origin,Cookie:'athlete_id=42'}})).status,401);
    for (const wrong of ['https://unrelated.example','https://report.example.evil.test','null']) {
      const rejected=await fetch(url+reportApi,{headers:{Cookie:cookie,Origin:wrong}});
      assert.equal(rejected.status,403);
      assert.equal(rejected.headers.get('access-control-allow-origin'),null);
    }
    assert.equal((await fetch(url+'/api/report-commentary/10',{headers:{Cookie:cookie,Origin:origin}})).status,404);
    const reportLogin=await fetch(url+'/login',{method:'POST',redirect:'manual',
      headers:{'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams({token:key,next:'report'})});
    assert.equal(reportLogin.headers.get('location'),origin);
    const invalidReturn=await fetch(url+'/login',{method:'POST',redirect:'manual',
      headers:{'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams({token:key,next:'https://unrelated.example'})});
    assert.equal(invalidReturn.headers.get('location'),'/dashboard');
    const tampered=cookie.replace('42','99');assert.equal((await fetch(url+'/dashboard',{headers:{Cookie:tampered},redirect:'manual'})).status,302);
    assert.equal((await fetch(url+'/api/retry/delivery/1',{method:'POST',headers:auth,body:'{}'})).status,400);

    const historical = {activity_id:8,start_local:'2025-10-27T07:03:00',distance:1500,moving_time:2700};
    const importCatalog = records => fetch(url+'/api/swim-catalog',{method:'POST',headers:auth,body:JSON.stringify(records)});
    assert.equal((await importCatalog([{...historical,lat:50}])).status,400);
    assert.equal((await importCatalog([historical])).status,200);
    const deepLink = await fetch(url+'/swim-notes/8',{redirect:'manual'});
    assert.equal(deepLink.headers.get('location'),'/login?next=%2Fswim-notes%2F8');
    const signed = {Cookie:cookie,'Content-Type':'application/x-www-form-urlencoded'};
    const post = (route,values) => fetch(url+route,{method:'POST',headers:signed,body:new URLSearchParams(values),redirect:'manual'});
    const detail = await (await fetch(url+'/swim-notes/8',{headers:signed})).text();
    const csrf = /name="csrf" value="([a-f0-9]+)"/.exec(detail)[1];
    assert.equal((await post('/swim-notes/8',{body:'forged'})).status,403);
    const noteUrl = 'https://example.test/swim';
    const preview = await (await post('/swim-notes/preview',{links:noteUrl,date:'2025-10-27',csrf})).text();
    assert.match(preview,/2025-10-27 07:03 · 1,500m/);
    assert.equal(store.swimNote(8),undefined);
    assert.equal((await post('/swim-notes/8/link',{url:noteUrl,csrf})).status,303);
    assert.equal((await post('/swim-notes/1/link',{url:noteUrl,csrf})).status,409);
    assert.equal((await post('/swim-notes/8',{url:noteUrl,body:'<script>private</script>',csrf})).status,303);
    assert.match(await (await fetch(url+'/swim-notes/8',{headers:signed})).text(),/&lt;script&gt;private&lt;\/script&gt;/);
    assert.equal((await post('/swim-notes/8/remove',{csrf})).status,303);
    assert.equal(store.swimNote(8),undefined);
    const firstImport = await (await post('/swim-notes/import',{links:noteUrl,date:'2025-10-27',csrf})).text();
    assert.match(firstImport,/자동 연결됨/);
    assert.equal(store.swimNote(8).url,noteUrl);
    const revision = store.swimReview(8).revision;
    const repeatImport = await (await post('/swim-notes/import',{links:noteUrl,csrf})).text();
    assert.match(repeatImport,/이미 연결됨/);
    assert.doesNotMatch(repeatImport,/\/8\/link/);
    assert.equal(store.swimReview(8).revision,revision);
    assert.match(await (await fetch(url+'/swim-notes',{headers:signed})).text(),/최근 연결한 후기/);
    assert.equal((await post('/swim-notes/8/link',{url:noteUrl,csrf})).status,303);
    assert.equal((await importCatalog([historical,{...historical,activity_id:9}])).status,200);
    const anotherUrl = 'https://example.test/other';
    const ambiguous = await (await post('/swim-notes/import',{links:anotherUrl,date:'2025-10-27',csrf})).text();
    assert.match(ambiguous,/다른 후기 연결됨/);
    assert.match(ambiguous,/\/9\/link/);
    assert.equal(store.swimNote(9),undefined);
    assert.deepEqual(store.analyses().map(a=>a.activity_id),[10,1]);
  } finally {await new Promise(r=>server.close(r));store.close();}
});

test('swim review combines a historical workout and diary without queuing a regular analysis or Slack delivery', async () => {
  const store = memory();
  const historical = {activity_id:8,start_local:'2025-10-27T07:03:00',distance:1500,moving_time:2700};
  store.saveSwimCatalog([historical]);
  let calls = 0;
  const worker = new CoachWorker(store,async()=>{throw Error('Unexpected regular analysis');},
    async()=>{throw Error('Unexpected Slack delivery');},undefined,async (record,body,bundle) => {
      calls++;
      assert.deepEqual(record,historical);
      assert.equal(bundle,undefined);
      if (body === 'Initial diary') {
        store.saveSwimNote(8,{url:null,body:'Updated diary'},true,true);
        return 'Stale analysis';
      }
      assert.equal(body,'Updated diary');
      return 'Updated analysis';
    });
  try {
    store.saveSwimNote(8,{url:null,body:'Initial diary'},false,true);
    await worker.tick();
    assert.equal(store.swimReview(8).state,'pending');
    assert.equal(store.swimReview(8).analysis,null);
    await worker.tick();
    store.saveSwimNote(8,{url:null,body:'Updated diary'},true,true);
    await worker.tick();
    assert.equal(calls,2);
    assert.equal(store.swimReview(8).analysis,'Updated analysis');
    assert.equal(store.analyses().length,0);
    assert.equal(store.db.prepare('SELECT count(*) n FROM coach_deliveries').get().n,0);
    store.removeSwimNote(8);
    assert.equal(store.swimReview(8),undefined);
  } finally {store.close();}
});

test('diary suggestions prefer an explicit earlier swim date and rank compatible distance and time', () => {
  const html = '<meta property="og:title" content="강습완 - 수영일기 미니 갤러리">'
    + '<span class="gall_date" title="2026-02-05 10:20:00"></span>'
    + '<div class="write_div"><p>2026-02-04 강습</p><p>총 거리 1.5 km</p><p>운동 시간 45분</p></div>';
  const post = readDiaryHtml(html);
  assert.equal(post.date,'2026-02-04');
  assert.equal(post.dateSource,'text');
  const r = {activity_id:1,start_local:'2026-02-04T07:03:00',distance:1500,moving_time:2700};
  assert.deepEqual(rankSwims([r,{...r,activity_id:2,start_local:'2026-02-04T19:00:00',distance:1000}],post)
    .map(r => r.activity_id),[1,2]);
  assert.equal(automaticSwim([r,{...r,activity_id:2,distance:1000}],false,post)?.activity_id,1);
  const shortPost = {title:'강습완',date:'2026-02-04',dateSource:'published',published:'2026-02-04T09:00:00'};
  assert.equal(automaticSwim([r],false,shortPost)?.activity_id,1);
  assert.equal(automaticSwim([r],false,{...shortPost,title:'밀린 강습일기'}),undefined);
  assert.equal(automaticSwim([r],false,{...shortPost,dateSource:'ambiguous'}),undefined);
  assert.equal(diaryUrl('https://gall.dcinside.com/mini/board/view/?id=swimmingdiary&no=12&page=2'),
    'https://gall.dcinside.com/mini/board/view/?id=swimmingdiary&no=12');
  assert.equal(diaryUrl('https://gall.dcinside.com.example.com/mini/board/view/?id=swimmingdiary&no=12'),undefined);
});

test('notification errors have explicit failure states and redirects do not leak webhook requests', async () => {
  const original=global.fetch;const a={sport:'running',activity_name:'Test',activity_date:'2026-01-01',distance:5000,analysis:'example'};
  try {
    global.fetch=async(_url,opts)=>{assert.equal(opts.redirect,'error');return {ok:false,status:500};};
    assert.equal((await sendNotification('http://example.invalid',a)).state,'unknown');
    global.fetch=async()=>({ok:false,status:429});assert.equal((await sendNotification('http://example.invalid',a)).state,'failed');
    global.fetch=async(_url,opts)=>{
      assert.match(JSON.parse(opts.body).text,/<https:\/\/coach.example\/swim-notes\/5\|후기 연결>/);
      return {ok:true};
    };
    assert.equal((await sendNotification('http://example.invalid',{...a,activity_id:5,sport:'swimming'},'https://coach.example')).state,'sent');
    global.fetch=async()=>{throw new Error('timeout');};assert.equal((await sendNotification('http://example.invalid',a)).state,'unknown');
  } finally {global.fetch=original;}
});

test('owner-approved public commentary is readable without exposing older analysis or owner records', async () => {
  const store=memory(), key='a'.repeat(32), secret='b'.repeat(32);
  store.enqueue(bundle(1));store.save(store.nextJob(),'Private old analysis',false);
  store.saveCommentary(1,'openai','gpt-6.2-sol','Public <insight>');
  store.enqueue(bundle(2));store.save(store.nextJob(),'Private unreviewed analysis',false);
  store.db.prepare("INSERT INTO activity_analyses (activity_id,athlete_id,sport,analysis) VALUES (3,99,'swimming','Other owner analysis')").run();
  store.db.prepare("INSERT INTO workout_commentaries (athlete_id,activity_id,provider,model,text) VALUES (99,3,'openai','gpt-6.2-sol','Other owner commentary')").run();
  const app=createApp(store,{ingestToken:key,adminToken:key,sessionSecret:secret,secureCookie:false,since:'2026-01-01',reportUrl:'https://report.example',publicCommentary:true});
  const server=app.listen(0,'127.0.0.1');await new Promise(r=>server.once('listening',r));
  const url=`http://127.0.0.1:${server.address().port}`;
  try {
    for(const route of ['/workout-commentary','/workout-commentary/1']) {
      const response=await fetch(url+route,{redirect:'manual'});
      assert.equal(response.status,200);
      assert.equal(response.headers.get('cache-control'),'no-store');
      const html=await response.text();
      assert.match(html,/Public &lt;insight&gt;/);
      assert.match(html,/GPT-6.2 Sol/);
      assert.doesNotMatch(html,/Private old analysis|Private unreviewed analysis|Other owner commentary|action="\/logout"|수영 후기/);
    }
    for(const id of [2,3]) assert.equal((await fetch(url+'/workout-commentary/'+id)).status,404);
    const load=await fetch(url+'/api/report-commentary/1',{headers:{Origin:'https://report.example'}});
    assert.equal(load.status,200);assert.equal(load.headers.get('access-control-allow-origin'),'https://report.example');
    assert.deepEqual(await load.json(),{text:'Public <insight>',model:'GPT-6.2 Sol'});
    assert.equal((await fetch(url+'/api/report-commentary/3',{headers:{Origin:'https://report.example'}})).status,404);
    for(const route of ['/dashboard','/deliveries','/swim-notes/1']) assert.equal((await fetch(url+route,{redirect:'manual'})).status,302);
    assert.equal((await fetch(url+'/api/status')).status,403);
    assert.equal((await fetch(url+'/api/retry/analysis/1',{method:'POST'})).status,403);
  } finally {await new Promise(r=>server.close(r));store.close();}
});
