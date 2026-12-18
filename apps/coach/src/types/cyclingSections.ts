import type { WorkoutBundle } from './workout';

export interface CyclingSection {
  id: string; kind: 'peak_power'|'sustained_power_candidate'|'above_anchor_candidate'|'observed_lower_power'|'elevation_climb_candidate';
  start_seconds: number; end_seconds: number;
  average_watts: number|null; power_coverage: number;
  average_hr_bpm: number|null; hr_coverage: number;
  first_hr_bpm: number|null; last_hr_bpm: number|null;
  first_hr_coverage: number; last_hr_coverage: number;
  distance_m: number|null; net_gain_m: number|null; grade_pct: number|null;
}
export interface CyclingReference {
  current_id: string; previous_activity_id: number; previous_date: string; record: CyclingSection;
  basis: 'same_duration_recorded_best'; matching_activity_count: number;
}
export interface CyclingRouteComparison {
  current_id: string; previous_activity_id: number; previous_date: string; record: CyclingSection;
  basis: 'same_route_candidate'; max_error_m: number; mean_error_m: number; anchor_count: number;
}
export interface CyclingTraining {
  ftp_watts: number; observed_seconds: number; zone_seconds: number[];
  work_kj: number; ride_type: 'race'|'low_intensity'|'mixed_intensity'|'unclassified';
  effort_count: number; sprint_count: number;
  sprint_candidates: {start_seconds: number; end_seconds: number; average_watts: number; average_hr_bpm: number|null}[];
}
export interface CyclingSections {
  version: 1; history_days: 84;
  context: {is_indoor: boolean; collection_source: string|null;
    power_provenance: 'recorded'|'estimated'|'unknown'; equipment_match: 'unconfirmed'};
  sections: CyclingSection[];
  power_references: CyclingReference[];
  route_comparisons: CyclingRouteComparison[];
  training?: CyclingTraining;
}
const fail = (): never => {throw new Error('Invalid cycling sections');};
function object(v: unknown, keys: string[]): asserts v is Record<string,unknown> {
  if(!v || typeof v!=='object' || Array.isArray(v) || Object.keys(v).length!==keys.length
    || Object.keys(v).some(k=>!keys.includes(k)))fail();
}
const finite = (v: unknown): v is number => typeof v==='number' && Number.isFinite(v);
const ratio = (v: unknown): v is number => finite(v) && v>=0 && v<=1.000001;
const nullable = (v: unknown, zero=false): boolean => v===null || (finite(v) && (zero?v>=0:v>0));
const sectionKeys = ['id','kind','start_seconds','end_seconds','average_watts','power_coverage',
  'average_hr_bpm','hr_coverage','first_hr_bpm','last_hr_bpm','first_hr_coverage','last_hr_coverage',
  'distance_m','net_gain_m','grade_pct'];
function section(value: unknown, elapsed: number): asserts value is CyclingSection {
  object(value,sectionKeys);
  const s=value as unknown as CyclingSection;
  if(typeof s.id!=='string' || !/^[a-z0-9.-]{1,96}$/.test(s.id)
    || !['peak_power','sustained_power_candidate','above_anchor_candidate','observed_lower_power','elevation_climb_candidate'].includes(s.kind)
    || !finite(s.start_seconds) || !finite(s.end_seconds) || s.start_seconds<0
    || s.end_seconds<=s.start_seconds || s.end_seconds>elapsed+1e-6
    || ![s.power_coverage,s.hr_coverage,s.first_hr_coverage,s.last_hr_coverage].every(ratio)
    || !nullable(s.average_watts,true) || !nullable(s.average_hr_bpm)
    || !nullable(s.first_hr_bpm) || !nullable(s.last_hr_bpm)
    || (s.average_watts!==null && s.power_coverage<.98-1e-6)
    || (s.average_hr_bpm!==null && s.hr_coverage<.9-1e-6)
    || (s.first_hr_bpm!==null && s.first_hr_coverage<.9-1e-6)
    || (s.last_hr_bpm!==null && s.last_hr_coverage<.9-1e-6)
    || !nullable(s.distance_m) || !nullable(s.net_gain_m,true) || !nullable(s.grade_pct,true))fail();
  if(s.kind==='elevation_climb_candidate') {
    if(!s.distance_m || s.net_gain_m===null || s.grade_pct===null
      || Math.abs(s.grade_pct-100*s.net_gain_m/s.distance_m)>1e-5)fail();
  } else if(s.distance_m!==null || s.net_gain_m!==null || s.grade_pct!==null || s.average_watts===null)fail();
}

export function validateCyclingSections(value: unknown,bundle: WorkoutBundle): asserts value is CyclingSections {
  const hasTraining = !!value && typeof value === 'object' && Object.prototype.hasOwnProperty.call(value, 'training');
  object(value,['version','history_days','context','sections','power_references','route_comparisons',...(hasTraining?['training']:[])]);
  const s=value as unknown as CyclingSections;
  if(bundle.activity.sport!=='cycling' || bundle.history_days!==84 || s.version!==1 || s.history_days!==84)fail();
  object(s.context,['is_indoor','collection_source','power_provenance','equipment_match']);
  if(s.context.is_indoor!==bundle.activity.is_indoor || s.context.equipment_match!=='unconfirmed'
    || !['recorded','estimated','unknown'].includes(s.context.power_provenance)
    || (s.context.collection_source!==null && (typeof s.context.collection_source!=='string'
      || !/^[A-Za-z0-9_-]{1,64}$/.test(s.context.collection_source))))fail();
  if(!Array.isArray(s.sections) || !s.sections.length || s.sections.length>18
    || !Array.isArray(s.power_references) || s.power_references.length>12
    || !Array.isArray(s.route_comparisons) || s.route_comparisons.length>3)fail();
  for(const row of s.sections) {
    section(row,bundle.activity.elapsed_time);
    if((s.context.is_indoor && row.kind==='elevation_climb_candidate')
      || (s.context.power_provenance==='estimated' && row.average_watts!==null))fail();
  }
  if (hasTraining) {
    validateTraining(s.training, bundle, s.context.power_provenance);
  }
  const current=new Map(s.sections.map(r=>[r.id,r]));
  if(current.size!==s.sections.length)fail();
  for(const [pairs,route] of [[s.power_references,false],[s.route_comparisons,true]] as const) {
    if(new Set(pairs.map(p=>p?.current_id)).size!==pairs.length)fail();
    for(const pair of pairs) {
      object(pair,['current_id','previous_activity_id','previous_date','record','basis',
        ...(route?['max_error_m','mean_error_m','anchor_count']:['matching_activity_count'])]);
      const c=current.get(pair.current_id);
      const within=route && pair.previous_activity_id===bundle.activity.id;
      const previous=within ? {...bundle.activity,date:bundle.activity.start_date_local!,collection_source:s.context.collection_source}
        : bundle.recent.find(r=>r.id===pair.previous_activity_id);
      if(!c || !previous) throw new Error('Invalid cycling sections');
      if(previous.sport!=='cycling' || previous.is_indoor!==s.context.is_indoor
        || pair.previous_date!==previous.date || !s.context.collection_source
        || previous.collection_source!==s.context.collection_source || previous.elapsed_time==null)fail();
      section(pair.record,previous.elapsed_time!);
      if(route) {
        const p=pair as CyclingRouteComparison;
        if(s.context.is_indoor || p.basis!=='same_route_candidate'
          || (within && p.record.end_seconds>c.start_seconds)
          || c.kind!=='elevation_climb_candidate' || p.record.kind!=='elevation_climb_candidate'
          || !finite(p.max_error_m) || p.max_error_m<0 || p.max_error_m>40
          || !finite(p.mean_error_m) || p.mean_error_m<0 || p.mean_error_m>20 || p.mean_error_m>p.max_error_m
          || !Number.isInteger(p.anchor_count) || p.anchor_count<9 || p.anchor_count>501)fail();
      } else {
        const p=pair as CyclingReference;
        if(p.basis!=='same_duration_recorded_best' || s.context.power_provenance!=='recorded'
          || !['peak_power','sustained_power_candidate'].includes(c.kind) || p.record.kind!=='peak_power'
          || c.average_watts===null || p.record.average_watts===null || p.record.average_watts<=0
          || Math.abs((c.end_seconds-c.start_seconds)-(p.record.end_seconds-p.record.start_seconds))>1e-6
          || !Number.isInteger(p.matching_activity_count) || p.matching_activity_count<1 || p.matching_activity_count>600)fail();
      }
    }
  }
}

function validateTraining(value: unknown, bundle: WorkoutBundle, provenance: string): void {
  object(value,['ftp_watts','observed_seconds','zone_seconds','work_kj','ride_type','effort_count','sprint_count','sprint_candidates']);
  const t = value as unknown as CyclingTraining;
  if (provenance !== 'recorded' || !finite(t.ftp_watts) || t.ftp_watts <= 0
    || t.ftp_watts !== bundle.metrics.ftp_watts
    || !finite(t.observed_seconds) || t.observed_seconds <= 0 || t.observed_seconds > bundle.activity.elapsed_time + 1e-6
    || !Array.isArray(t.zone_seconds) || t.zone_seconds.length !== 7 || t.zone_seconds.some(n=>!finite(n)||n<0)
    || Math.abs(t.zone_seconds.reduce((a,b)=>a+b,0) - t.observed_seconds)>1e-5
    || !finite(t.work_kj) || t.work_kj < 0
    || !['race','low_intensity','mixed_intensity','unclassified'].includes(t.ride_type)
    || ![t.effort_count,t.sprint_count].every(n=>Number.isSafeInteger(n)&&n>=0&&n<=172800)
    || !Array.isArray(t.sprint_candidates) || t.sprint_candidates.length!==Math.min(24,t.sprint_count)) fail();
  for (const [i, effort] of t.sprint_candidates.entries()) {
    object(effort,['start_seconds','end_seconds','average_watts','average_hr_bpm']);
    if (!finite(effort.start_seconds) || !finite(effort.end_seconds) || effort.start_seconds<0
      || effort.end_seconds-effort.start_seconds<5 || effort.end_seconds>bundle.activity.elapsed_time+1e-6
      || (i>0 && effort.start_seconds<t.sprint_candidates[i-1].end_seconds)
      || !finite(effort.average_watts) || effort.average_watts<0 || !nullable(effort.average_hr_bpm)) fail();
  }
}
