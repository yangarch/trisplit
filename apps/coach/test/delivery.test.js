const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const Database = require('better-sqlite3');
const { CoachStore } = require('../dist/store');
const { CoachWorker, sendText } = require('../dist/services/worker');
const { createApp } = require('../dist/app');

const sent = () => ({state:'sent',cause:null,httpStatus:200,errorCode:null,retryAfterSeconds:null});
const limited = () => ({state:'failed',cause:'rate_limited',httpStatus:429,errorCode:null,retryAfterSeconds:30});
function saved(store, id=1) {
  // Only the fields read by the queue/store; no real workout or model fixture.
  const bundle={activity:{id,name:'Synthetic workout',sport:'running',start_date_local:'2026-01-01T10:00:00',distance:1000}};
  store.enqueue(bundle);store.save(store.nextJob(),'Synthetic analysis',true);
}

test('delivery diagnostics preserve observed status and safe codes without raw secrets', async () => {
  const fetch=global.fetch;
  try {
    for (const [status,body,cause,state,code] of [
      [400,'invalid_payload','http_error','failed','invalid_payload'],
      [403,'action_prohibited','http_error','failed','action_prohibited'],
      [404,'channel_not_found','http_error','failed','channel_not_found'],
      [500,'rollup_error','http_error','unknown','rollup_error'],
      [400,'https://hooks.slack.com/services/DO_NOT_STORE_PRIVATE_VALUE','http_error','failed',null],
    ]) {
      global.fetch=async()=>new Response(body,{status});
      const result=await sendText('http://example.invalid','SYNTHETIC_PRIVATE_TEXT');
      assert.deepEqual(result,{state,cause,httpStatus:status,errorCode:code,retryAfterSeconds:null});
      assert.doesNotMatch(JSON.stringify(result),/DO_NOT_STORE|SYNTHETIC_PRIVATE/);
    }
    global.fetch=async()=>new Response('',{status:429,headers:{'Retry-After':'30'}});
    assert.deepEqual(await sendText('http://example.invalid','x'),limited());
    global.fetch=async()=>new Response('',{status:429,headers:{'Retry-After':'not-a-duration'}});
    assert.equal((await sendText('http://example.invalid','x')).retryAfterSeconds,null);
    global.fetch=async()=>{throw new DOMException('PRIVATE_TIMEOUT_MESSAGE','TimeoutError');};
    assert.equal((await sendText('http://example.invalid','x')).cause,'timeout');
    global.fetch=async()=>{throw Object.assign(new Error('PRIVATE_URL_AND_TOKEN'),{cause:{code:'ENOTFOUND'}});};
    const network=await sendText('http://example.invalid','x');
    assert.equal(network.errorCode,'ENOTFOUND');assert.equal(network.state,'unknown');
    assert.doesNotMatch(JSON.stringify(network),/PRIVATE/);
    global.fetch=async()=>{throw new Error('PRIVATE_UNCLASSIFIED_ERROR');};
    const unclassified=await sendText('http://example.invalid','x');
    assert.equal(unclassified.cause,'unclassified');assert.doesNotMatch(JSON.stringify(unclassified),/PRIVATE/);
    global.fetch=async()=>({ok:false,status:503,text:async()=>{throw new Error('private body');},headers:new Headers()});
    assert.equal((await sendText('http://example.invalid','x')).httpStatus,503);
  } finally {global.fetch=fetch;}
});

test('manual recovery keeps failure history, respects cooldown and never repeats analysis', async () => {
  const store=new CoachStore(':memory:',42);saved(store);let sends=0,analyses=0;
  const worker=new CoachWorker(store,async()=>{analyses++;return 'must not run';},async()=>++sends===1?limited():sent());
  try {
    await worker.tick();
    const issue=store.deliveryIssues()[0];
    assert.equal(issue.http_status,429);assert.match(issue.action,/대기시간/);
    assert.ok(Date.parse(issue.retry_not_before)>Date.now());
    assert.equal(store.retry(1,'delivery'),false);
    await worker.tick();assert.equal(sends,1);
    store.db.prepare("UPDATE coach_delivery_attempts SET finished_at='2020-01-01T00:00:00.000Z'").run();
    assert.equal(store.retry(1,'delivery'),true);assert.equal(store.retry(1,'delivery'),false);
    await worker.tick();await worker.tick();
    assert.equal(sends,2);assert.equal(analyses,0);assert.equal(store.deliveryIssues().length,0);
    const attempts=store.deliveryAttempts(1);
    assert.equal(attempts.length,2);assert.equal(attempts[0].state,'sent');assert.equal(attempts[0].cause,null);assert.match(attempts[0].action,/추가 조치가 필요하지/);assert.equal(attempts[1].http_status,429);
    assert.equal(store.retry(1,'delivery'),false);
  } finally {store.close();}
});

test('existing delivery schema migrates and interrupted attempts remain diagnosable across restart', () => {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'coach-diagnostics-'));const file=path.join(dir,'test.db');
  const legacy=new Database(file);
  legacy.exec("CREATE TABLE coach_deliveries(activity_id INTEGER PRIMARY KEY,state TEXT NOT NULL,error TEXT,updated_at TEXT DEFAULT CURRENT_TIMESTAMP)");legacy.close();
  let store=new CoachStore(file,42);saved(store);store.nextDelivery();store.close();
  store=new CoachStore(file,42);
  try {
    const issue=store.deliveryIssues()[0];
    assert.equal(issue.state,'unknown');assert.equal(issue.cause,'interrupted');
    assert.match(issue.action,/재시작/);assert.equal(store.nextDelivery(),undefined);
    assert.equal(store.deliveryAttempts(1).length,1);
    assert.equal(store.db.prepare('PRAGMA integrity_check').get().integrity_check,'ok');
  } finally {store.close();fs.rmSync(dir,{recursive:true,force:true});}
});

test('diagnostic API and browser recovery require authentication, confirmation and cooldown', async () => {
  const store=new CoachStore(':memory:',42);saved(store);
  await new CoachWorker(store,async()=>'',async()=>limited()).tick();
  const key='a'.repeat(32),secret='b'.repeat(32);
  const app=createApp(store,{ingestToken:key,adminToken:key,sessionSecret:secret,secureCookie:false,since:'2026-01-01',reportUrl:''});
  const server=app.listen(0,'127.0.0.1');await new Promise(resolve=>server.once('listening',resolve));
  const url=`http://127.0.0.1:${server.address().port}`;
  const auth={Authorization:`Bearer ${key}`,'Content-Type':'application/json'};
  try {
    assert.equal((await fetch(url+'/api/deliveries/1/attempts')).status,403);
    assert.equal((await fetch(url+'/deliveries',{redirect:'manual'})).status,302);
    const status=await (await fetch(url+'/api/status',{headers:auth})).json();
    assert.equal(status.delivery_issues[0].http_status,429);
    const history=await (await fetch(url+'/api/deliveries/1/attempts',{headers:auth})).json();
    assert.equal(history.attempts.length,1);
    assert.equal((await fetch(url+'/api/retry/delivery/1',{method:'POST',headers:auth,body:'{}'})).status,400);
    const early=await fetch(url+'/api/retry/delivery/1',{method:'POST',headers:auth,body:'{"confirm_checked":true}'});
    assert.equal(early.status,409);assert.equal((await early.json()).error,'retry_not_ready');
    const login=await fetch(url+'/login',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:`token=${key}&next=/deliveries`,redirect:'manual'});
    assert.equal(login.headers.get('location'),'/deliveries');
    const cookie=login.headers.get('set-cookie').split(';')[0];
    const html=await (await fetch(url+'/deliveries',{headers:{Cookie:cookie}})).text();
    assert.match(html,/HTTP: 429/);assert.match(html,/전송 횟수 제한/);assert.match(html,/<button disabled>/);
    const csrf=html.match(/name="csrf" value="([a-f0-9]+)"/)[1];
    const post=values=>fetch(url+'/deliveries/1/retry',{method:'POST',headers:{Cookie:cookie,'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams(values),redirect:'manual'});
    assert.equal((await post({csrf:'wrong',confirm_checked:'yes'})).status,403);
    assert.equal((await post({csrf})).status,400);
    assert.equal((await post({csrf,confirm_checked:'yes'})).status,409);
    store.db.prepare("UPDATE coach_delivery_attempts SET finished_at='2020-01-01T00:00:00.000Z'").run();
    assert.equal((await post({csrf,confirm_checked:'yes'})).status,303);
    let sends=0;
    await new CoachWorker(store,async()=>'',async()=>{sends++;return sent();}).tick();
    assert.equal(sends,1);assert.equal(store.deliveryAttempts(1).length,2);
    assert.equal((await (await fetch(url+'/api/status',{headers:auth})).json()).delivery_issues.length,0);
    assert.equal((await post({csrf,confirm_checked:'yes'})).status,409);
  } finally {server.closeAllConnections();await new Promise(resolve=>server.close(resolve));store.close();}
});
