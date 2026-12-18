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
  } finally {store.close();}
});
