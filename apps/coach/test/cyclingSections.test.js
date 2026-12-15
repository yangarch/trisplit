const {test}=require('node:test');
const assert=require('node:assert/strict');
const fixture=require('../../../tests/fixtures/cycling_sections_bundle.json');
const swim=require('../../../tests/fixtures/swim_sections_bundle.json');
const routeFixture=require('../../../tests/fixtures/cycling_route_bundle.json');
const {validateBundle}=require('../dist/types/workout');
const {buildPrompt,workoutEvidence,renderAnalysis}=require('../dist/services/analysis');
const sample=()=>structuredClone(fixture);

test('Python-generated cycling sections and prior contract remain compatible',()=>{
  const b=sample();validateBundle(b);
  assert.ok(b.cycling_sections.power_references.length);
  delete b.cycling_sections;validateBundle(b);
});
test('nested GPS, free text, oversized lists, time and coverage mismatches fail',()=>{
  for(const mutate of [
    b=>b.cycling_sections.sections[0].lat=35,
    b=>b.cycling_sections.context.description='private',
    b=>b.cycling_sections.sections=Array(19).fill(b.cycling_sections.sections[0]),
    b=>b.cycling_sections.sections[0].end_seconds=99999,
    b=>b.cycling_sections.sections[0].power_coverage=.5,
    b=>b.cycling_sections.sections[0].average_hr_bpm=NaN,
    b=>b.cycling_sections.power_references[0].previous_activity_id=999,
    b=>b.cycling_sections.power_references[0].previous_date='2000-01-04T09:00:00',
    b=>b.cycling_sections.power_references[0].record.end_seconds+=1,
    b=>b.cycling_sections.power_references[0].record.latitude=35,
    b=>b.recent[0].collection_source='OTHER',
    b=>b.cycling_sections.context.power_provenance='estimated',
    b=>b.history_days=28,
  ]) {const b=sample();mutate(b);assert.throws(()=>validateBundle(b));}
});
test('calculated same-duration recorded-best percentages enter fact-led prompt',()=>{
  const b=sample();validateBundle(b);
  const e=workoutEvidence(b);
  assert.ok(e.findings.some(f=>f.text.includes('66.7%')));
  assert.match(buildPrompt(b),/interpretation은 null/);
  assert.match(buildPrompt(b),/능력 사용률이 아닙니다/);
  assert.ok(!JSON.stringify(e.cycling_sections).includes('"lat"'));
});
test('section facts can end without a compulsory interpretation',()=>{
  for(const b of [sample(),structuredClone(swim)]) {
    validateBundle(b);
    const facts=workoutEvidence(b).findings;
    const primary=facts.find(f=>f.primary);
    const secondary=facts.find(f=>f.id!==primary.id && /^(swim|cycling)_section_/.test(f.id));
    const input={observations:[primary.id,secondary.id],interpretation:null,next_step:null,question:null};
    assert.equal(renderAnalysis(input,facts),primary.text+'\n\n'+secondary.text);
    input.observations=[secondary.id];assert.ok(renderAnalysis(input,facts).startsWith(primary.text));
    input.observations=['summary'];assert.throws(()=>renderAnalysis(input,facts));
  }
});
test('reported generic closing and processing explanations are rejected',()=>{
  const facts=workoutEvidence(sample()).findings,primary=facts.find(f=>f.primary);
  for(const text of ['이런 변화가 전체 평균 파워만으로는 드러나지 않는 부분입니다.',
    '강습 메뉴와 출발 조건을 함께 봐야 하는 세션입니다.',
    '이 시간은 활동 종류 미확인으로 남겨두며 전부 휴식으로 처리하지 않습니다.']) {
    assert.throws(()=>renderAnalysis({observations:[primary.id],interpretation:{text,evidence_ids:[primary.id]},next_step:null,question:null},facts));
  }
  const factual='이번 구간의 평균 파워는 전체 평균 파워보다 높았습니다.';
  assert.match(renderAnalysis({observations:[primary.id],interpretation:{text:factual,evidence_ids:[primary.id]},next_step:null,question:null},facts),/평균 파워보다 높/);
});

test('ordered local route attestations have bounded error and historical windows',()=>{
  const good=structuredClone(routeFixture);validateBundle(good);
  assert.ok(good.cycling_sections.route_comparisons.length);
  for(const mutate of [
    b=>b.cycling_sections.route_comparisons[0].max_error_m=41,
    b=>b.cycling_sections.route_comparisons[0].anchor_count=2,
    b=>b.cycling_sections.route_comparisons[0].record.grade_pct=80,
    b=>b.cycling_sections.route_comparisons[0].previous_activity_id=b.activity.id,
    b=>b.cycling_sections.route_comparisons[0].coordinates=[],
    b=>b.cycling_sections.context.is_indoor=true,
  ]) {const b=structuredClone(good);mutate(b);assert.throws(()=>validateBundle(b));}
});

test('section advice is an optional calculated conditional, never invented target watts',()=>{
  const b=sample();b.activity.name='Zwift - Race: Synthetic';validateBundle(b);
  const facts=workoutEvidence(b).findings;
  const primary=facts.find(f=>f.primary),advice=facts.find(f=>f.recommendation);
  assert.ok(advice);assert.match(advice.text,/체감상 여유가 있었던 레이스라면/);
  const input={observations:[primary.id],interpretation:null,next_step:{recommendation_id:advice.id},question:null};
  assert.ok(renderAnalysis(input,facts).endsWith(advice.text));
  input.next_step={text:'tempo 260~280W로 주행하세요.',evidence_ids:[primary.id]};
  assert.throws(()=>renderAnalysis(input,facts));
  input.next_step={recommendation_id:'unknown'};assert.throws(()=>renderAnalysis(input,facts));
  input.next_step=null;input.question={text:'기록해 주세요.',evidence_ids:[primary.id]};
  assert.throws(()=>renderAnalysis(input,facts));
  assert.ok(!workoutEvidence(sample()).findings.some(f=>f.recommendation));
});
