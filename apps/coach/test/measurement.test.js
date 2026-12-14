const { test } = require('node:test');
const assert = require('node:assert/strict');
const { buildPrompt, swimEvidence } = require('../dist/services/analysis');
const { validateBundle } = require('../dist/types/workout');

function bundle() {
  return {
    schema_version:1,
    activity:{id:10,name:'Synthetic',sport:'swimming',type:'Swim',sport_type:'Swim',distance:1000,
      moving_time:1200,elapsed_time:1800,average_speed:1,max_speed:2,average_heartrate:null,
      max_heartrate:null,start_date_local:'2026-02-04T07:00:00',is_indoor:false,
      device_name:'Synthetic new watch',total_elevation_gain:null},
    metrics:{np_computed:null,intensity_factor:null,tss:null,ftp_watts:null,ftp_date:null,
      swim_rest_included:false,pool_length_m:25,swim_measurement_status:'rest_separated'},
    laps:[{distance:1000,moving_time:1200,elapsed_time:1200,average_speed:1000/1200},
      {distance:0,moving_time:600,elapsed_time:600,average_speed:0}],
    streams:{},recent:[],stream_summary:{},
    provenance:{pipeline_run:'synthetic',exported_at:'synthetic',quality_checked:true,source:'trisplit-gold',limitations:[]},
  };
}
const evidence = b => JSON.parse(buildPrompt(b).split('\n관측 자료 JSON:\n')[1]);

test('unreviewed measurement preserves volume but cannot create active pace or comparisons', () => {
  const b=bundle();
  b.recent=[{id:1,sport:'swimming',type:'Swim',date:'2026-02-03T07:00:00',distance:1000,
    moving_time:1200,average_speed:1,average_heartrate:null,is_indoor:false,swim_rest_included:false,
    pool_length_m:25,swim_measurement_status:'unverified'},
    {id:2,sport:'swimming',type:'Swim',date:'2026-02-03T06:00:00',distance:1000,
    moving_time:1200,average_speed:1,average_heartrate:null,is_indoor:false,swim_rest_included:false,
    pool_length_m:25,swim_measurement_status:'rest_separated'}];
  validateBundle(b);
  assert.deepEqual(evidence(b).comparable_sessions.map(r=>r.id),[2]);
  const week=evidence(b).recorded_volume_by_7_day_window[0].swimming;
  assert.equal(week.sessions,2);assert.equal(week.distance_m,2000);
  assert.equal(week.unverified_recorded_seconds,1200);
  b.metrics.swim_measurement_status='unverified';
  assert.equal(swimEvidence(b).pace_s_per_100m,null);
  assert.equal(swimEvidence(b).swim_seconds,null);
  assert.match(swimEvidence(b).timing_basis,/requires review/);
  assert.deepEqual(evidence(b).comparable_sessions,[]);
  b.metrics.swim_measurement_status='rest_separated';
  assert.equal(swimEvidence(b).pace_s_per_100m,120);
});

test('measurement status is bounded and old bundles retain their contract', () => {
  const b=bundle();validateBundle(b);
  b.metrics.swim_measurement_status='guessed';assert.throws(()=>validateBundle(b));
  delete b.metrics.swim_measurement_status;validateBundle(b);
  assert.equal(swimEvidence(b).pace_s_per_100m,120);
  b.metrics.swim_measurement_status=null;assert.throws(()=>validateBundle(b));
});
