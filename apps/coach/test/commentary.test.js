const { test } = require('node:test');
const assert = require('node:assert/strict');
const { analyzeCommentary } = require('../dist/services/commentary');

test('commentary renders cited paragraphs and rejects numbers borrowed from uncited facts', async () => {
  const evidence = {
    sport: 'cycling',
    facts: ['최고 20분 평균 220W', '마지막 30초 평균 412W'],
  };
  const paragraph = { text: '마지막 30초에 412W까지 올라갔습니다.', evidence_ids: ['f2'] };
  const request = async () => ({ text: JSON.stringify({ paragraphs: [paragraph] }), usage: null });
  assert.equal((await analyzeCommentary(evidence, request)).text, paragraph.text);
  paragraph.evidence_ids = ['f1'];
  await assert.rejects(analyzeCommentary(evidence, request), /Unsupported commentary number/);
  paragraph.evidence_ids = ['f3'];
  await assert.rejects(analyzeCommentary(evidence, request), /Invalid commentary response/);
});

const { CommentaryWorker } = require('../dist/services/commentary');
const { CoachStore } = require('../dist/store');

test('the commentary worker stores one labeled result without another Slack delivery', async () => {
  const bundle = structuredClone(require('../../../tests/fixtures/cycling_sections_bundle.json'));
  bundle.activity.name = 'PRIVATE ROUTE NAME';
  const store = new CoachStore(':memory:', 77);
  try {
    store.enqueue(bundle);
    store.save(store.nextJob(), 'Already sent by the usual worker', false);
    let requests = 0;
    const worker = new CommentaryWorker(store, bundle.activity.start_date_local.slice(0, 10),
      {provider: 'openai', model: 'gpt-6.2-sol'}, async prompt => {
        requests++;
        assert.doesNotMatch(prompt, /PRIVATE ROUTE NAME|latlng/);
        return {text: JSON.stringify({paragraphs: [{text: '기록된 구간의 흐름을 살펴봤습니다.', evidence_ids: ['f1']}]}), usage: null};
      });
    await Promise.all([worker.tick(), worker.tick()]);
    await worker.tick();
    assert.equal(requests, 1);
    const [row] = store.workoutAnalyses({onlyCommentary: true, limit: 20});
    assert.equal(row.commentary_model, 'gpt-6.2-sol');
    assert.equal(row.analysis, 'Already sent by the usual worker');
    assert.equal(row.delivery_state, 'suppressed');
    assert.equal(store.saveCommentary(row.activity_id, 'anthropic', 'claude-sonnet-5-5', 'Duplicate'), false);
    assert.equal(store.workoutAnalyses({limit: 1})[0].commentary_model, 'gpt-6.2-sol');
    assert.equal(store.nextDelivery(), undefined);
    assert.equal(store.saveCommentary(row.activity_id,'openai','gpt-6.2-sol','Updated daily context',true),true);
    assert.equal(store.saveCommentary(row.activity_id,'openai','gpt-6.2-sol','Updated daily context',true),false);
    assert.equal(store.db.prepare('SELECT count(*) n FROM workout_commentary_history').get().n,1);
    assert.equal(store.db.prepare('SELECT text FROM workout_commentary_history').get().text,row.commentary);
    assert.equal(store.workoutAnalyses({limit:1})[0].commentary,'Updated daily context');
    assert.equal(store.nextDelivery(),undefined);

  } finally {store.close();}
});

test('daily commentary uses computed load, intensity and an evidence-based insight', async () => {
  const { commentaryEvidence, commentaryRequest } = require('../dist/services/commentary');
  const { validateBundle } = require('../dist/types/workout');
  const b = structuredClone(require('../../../tests/fixtures/cycling_sections_bundle.json'));
  const ftp=b.metrics.ftp_watts;
  b.cycling_sections.training = {
    ftp_watts:ftp,observed_seconds:300,zone_seconds:[180,90,0,0,0,0,30],
    work_kj:40,ride_type:'low_intensity',effort_count:1,sprint_count:1,
    sprint_candidates:[{start_seconds:280,end_seconds:290,average_watts:500,average_hr_bpm:150}],
  };
  validateBundle(b);
  const data=commentaryEvidence(b);
  assert.equal(data.daily,true);
  assert.ok(data.insights.length);
  assert.match(data.facts[2],/90.0%/);
  const { schema }=commentaryRequest(data);
  assert.ok(schema.required.includes('insight'));
  const output={
    paragraphs:[
      {text:'오늘 이 활동까지의 사이클 기록은 1건입니다.',evidence_ids:['f2']},
      {text:'Z1~2가 90.0%인 저강도 위주 기록입니다.',evidence_ids:['f3','f4']},
    ],
    insight:{text:'회복 목적이었다면 짧은 고출력 구간을 생략해도 좋겠습니다.',evidence_ids:['i1']},
  };
  const request=async()=>({text:JSON.stringify(output),usage:null});
  assert.match((await analyzeCommentary(data,request)).text,/인사이트 · 회복 목적/);
  output.insight.evidence_ids=['f3'];
  await assert.rejects(analyzeCommentary(data,request),/Invalid commentary response/);
  const bad=structuredClone(b);bad.cycling_sections.training.zone_seconds[0]=999;
  assert.throws(()=>validateBundle(bad),/Invalid cycling sections/);
  const gps=structuredClone(b);gps.cycling_sections.training.latlng=[];
  assert.throws(()=>validateBundle(gps),/Invalid cycling sections/);
});

test('day context preserves earlier race performance and excludes incomplete load comparisons', () => {
  const { cyclingTrainingEvidence } = require('../dist/services/cyclingTrainingEvidence');
  const b = structuredClone(require('../../../tests/fixtures/cycling_sections_bundle.json'));
  b.activity.start_date_local='2000-01-10T12:00:00';
  b.activity.is_indoor=true;
  b.activity.name='Synthetic followup';
  b.metrics.tss=15;
  b.cycling_sections.training={
    ftp_watts:b.metrics.ftp_watts, observed_seconds:300,zone_seconds:[180,90,0,0,0,0,30],
    work_kj:40,ride_type:'low_intensity',effort_count:1,sprint_count:1,
    sprint_candidates:[{start_seconds:280,end_seconds:290,average_watts:500,average_hr_bpm:150}],
  };
  const prior={sport:'cycling',distance:1000,moving_time:1800,is_indoor:true,
    name:'Race: Synthetic',tss:40,peak_20m_watts:250,prior_best_20m_watts:240};
  const oldDay={...prior,date:'2000-01-09T08:00:00',tss:35};
  const oldFollow={...prior,date:'2000-01-09T09:00:00',name:'Synthetic other',moving_time:600,tss:10};
  b.recent=[{...prior,date:'2000-01-10T08:00:00'},oldDay,oldFollow];
  const data=cyclingTrainingEvidence(b);
  assert.match(data.facts[0],/2건.*TSS 약 55/);
  assert.ok(data.facts.some(s=>s.includes('같은 날 앞선 기록상 레이스의 최고 20분 평균 약 250W')));
  assert.ok(data.insights.some(s=>s.includes('최고 20분 기록을 약 10W 높였고')));
  assert.ok(data.insights.some(s=>s.includes('2000-01-09')&&s.includes('시간당 TSS')));
  delete oldFollow.tss;
  assert.ok(!cyclingTrainingEvidence(b).insights.some(s=>s.includes('2000-01-09')));
});
