const { test } = require('node:test');
const assert = require('node:assert/strict');
const fixture = require('../../../tests/fixtures/swim_sections_bundle.json');
const { validateBundle } = require('../dist/types/workout');
const { buildPrompt, swimEvidence, renderAnalysis } = require('../dist/services/analysis');
const { CoachStore } = require('../dist/store');
const bundle = () => structuredClone(fixture);
const evidence = b => JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);

test('Python synthetic section bundle is accepted and old bundles stay compatible', () => {
  const b=bundle();validateBundle(b);
  assert.equal(b.swim_sections.records.length,2);
  assert.equal(b.swim_sections.comparisons.length,2);
  delete b.swim_sections;validateBundle(b);
  b.swim_sections=null;assert.throws(()=>validateBundle(b));
});

test('unknown nested fields, oversized arrays and duplicate references are rejected', () => {
  const changes=[
    b=>b.swim_sections.records[0].latitude=37,
    b=>b.swim_sections.reviews[0].record.token='secret',
    b=>b.swim_sections.context.diary='secret',
    b=>b.swim_sections.repetitions[0].records[0].raw_fit='secret',
    b=>b.swim_sections.unmeasured[0].longitude=127,
    b=>b.swim_sections.records=Array(9).fill(b.swim_sections.records[0]),
    b=>b.swim_sections.comparisons.push(b.swim_sections.comparisons[0]),
    b=>b.swim_sections.reviews[0].reasons=['untrusted text'],
  ];
  for(const change of changes){const b=bundle();change(b);assert.throws(()=>validateBundle(b));}
});

test('historical identities, pool, devices and timer bases must match', () => {
  const changes=[
    b=>b.swim_sections.context.device_name='Other watch',
    b=>b.swim_sections.context.pool_length_m=50,
    b=>b.recent[0].device_name='Other watch',
    b=>b.recent[0].swim_session_type='lesson',
    b=>b.swim_sections.comparisons[0].previous_activity_id=42,
    b=>b.swim_sections.comparisons[0].previous_record.timing_basis='length_timer',
    b=>b.swim_sections.comparisons[0].previous_record.distance_basis='source',
    b=>b.swim_sections.comparisons[0].previous_date='2000-01-04T09:00:00',
    b=>b.history_days=28,
  ];
  for(const change of changes){const b=bundle();change(b);assert.throws(()=>validateBundle(b));}
});

test('unsafe times, HR coverage and non-swimming payloads cannot enter the prompt', () => {
  const changes=[
    b=>b.swim_sections.records[0].end_seconds=9999,
    b=>b.swim_sections.records[0].timer_seconds=NaN,
    b=>b.swim_sections.records[0].hr_coverage=0.5,
    b=>b.swim_sections.records[0].average_hr_bpm=-1,
    b=>{b.activity.sport='cycling';b.activity.type='Ride';},
  ];
  for(const change of changes){const b=bundle();change(b);assert.throws(()=>validateBundle(b));}
});

test('section comparison findings calculate from supplied candidates and retain limitations', () => {
  const b=bundle();validateBundle(b);
  const e=evidence(b);
  const c=e.findings.find(f=>f.id==='swim_section_comparison_0');
  assert.match(c.text,/24\.25/);assert.match(c.text,/20\.25/);assert.match(c.text,/4\.00/);
  assert.match(c.text,/2000-01-02/);
  assert.equal(e.swim_sections.context_limit,'menu_equipment_start_unconfirmed');
  assert.ok(e.findings.some(f=>f.id.startsWith('swim_section_unmeasured_')));
  assert.ok(e.findings.some(f=>f.id.startsWith('swim_section_review_')));
  assert.ok(e.findings.some(f=>f.id.startsWith('swim_section_repetition_')));
  const primary=e.findings.find(f=>f.primary);
  assert.match(primary.text,/50m/);
  assert.ok(!e.findings.some(f=>f.id==='swim_comparison'));
});

test('section mode keeps zero-distance activity unknown instead of producing rest and active pace', () => {
  const b=bundle();
  b.laps=[{distance:150,moving_time:200,elapsed_time:200,average_speed:0.75},
    {distance:0,moving_time:200,elapsed_time:200,average_speed:0}];
  validateBundle(b);
  assert.equal(swimEvidence(b).rest_seconds,null);
  assert.equal(swimEvidence(b).swim_seconds,null);
  assert.equal(swimEvidence(b).pace_s_per_100m,null);
  assert.ok(!evidence(b).findings.some(f=>f.id==='swim_rest_pattern'));
  delete b.swim_sections;
  assert.equal(swimEvidence(b).rest_seconds,200); // Older contract behavior remains.
});

test('structured interpretation must use section comparison instead of only aggregate findings', () => {
  const b=bundle(), facts=evidence(b).findings;
  const primary=facts.find(f=>f.primary);
  const result={observations:['summary'],interpretation:{text:'구간 후보의 차이를 확인했습니다.',evidence_ids:['summary']},next_step:null,question:null};
  assert.throws(()=>renderAnalysis(result,facts),/historical/);
  result.interpretation.evidence_ids=[primary.id];
  assert.match(renderAnalysis(result,facts),/구간 후보/);
  b.swim_sections.comparisons=[];
  result.interpretation.evidence_ids=['summary'];
  assert.throws(()=>renderAnalysis(result,evidence(b).findings),/swim section/);
});

test('primary segment fact is rendered and must ground the interpretation', () => {
  const facts=evidence(bundle()).findings, primary=facts.find(f=>f.primary);
  const result={observations:['summary'],interpretation:{text:'기기 분류 구간의 차이입니다.',evidence_ids:['swim_section_comparison_0']},next_step:null,question:null};
  assert.throws(()=>renderAnalysis(result,facts),/primary/);
  result.interpretation.evidence_ids=[primary.id];
  assert.ok(renderAnalysis(result,facts).startsWith(primary.text+'\n\n'));
  assert.match(facts.find(f=>f.id==='swim_section_repetition_0').text,/첫 랩은 약 20\.25초, 마지막 랩은 약 23\.00초/);
});

test('validated optional payload keeps queue deduplication with no worker or notifications', () => {
  const b=bundle();validateBundle(b);
  const store=new CoachStore(':memory:',1);
  try{
    assert.equal(store.enqueue(b),'queued');
    assert.equal(store.enqueue(b),'already_queued');
  }finally{store.close();}
});
