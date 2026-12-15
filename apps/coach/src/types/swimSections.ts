import type { WorkoutBundle } from './workout';

export interface SwimSectionRecord {
  id: string; swim_stroke: 'freestyle' | 'backstroke' | 'breaststroke' | 'butterfly';
  distance_m: 25 | 50; timing_basis: 'length_timer' | 'length_timer_sum' | 'native_lap_timer';
  distance_basis: 'source' | 'pool_length_inferred' | 'source_and_pool_length';
  start_seconds: number; end_seconds: number; timer_seconds: number;
  average_hr_bpm: number | null; max_hr_bpm: number | null; hr_coverage: number;
}
export interface SwimSections {
  version: 1; history_days: 84; context_limit: 'menu_equipment_start_unconfirmed';
  context: { pool_length_m: number; device_name: string; collection_source: string;
    measurement_status: 'rest_separated' | 'rest_included'; rest_included: boolean;
    session_type: 'lesson' | 'free_swim' | null };
  records: SwimSectionRecord[];
  reviews: Array<{ record: SwimSectionRecord; reasons: string[] }>;
  comparisons: Array<{ current_id: string; previous_activity_id: number; previous_date: string;
    previous_record: SwimSectionRecord; matching_activity_count: number }>;
  repetitions: Array<{ records: SwimSectionRecord[] }>;
  unmeasured: Array<{ id: string; distance_m: 0 | null; start_seconds: number; end_seconds: number;
    average_hr_bpm: number | null; max_hr_bpm: number | null; hr_coverage: number }>;
}

const recordKeys = ['id','swim_stroke','distance_m','timing_basis','distance_basis','start_seconds','end_seconds',
  'timer_seconds','average_hr_bpm','max_hr_bpm','hr_coverage'];
const reasons = new Set(['short_relative_to_session_peers','overlapping_lengths','missing_parent_lap',
  'ambiguous_parent_lap','duplicate_length_index','duplicate_lap_index','broken_length_linkage',
  'missing_length_linkage','invalid_timer','missing_timer','lap_length_distance_disagreement',
  'lap_stroke_disagreement','native_lap_timing_unavailable','lap_length_timing_disagreement',
  'timer_elapsed_difference','measurement_review_required']);
function keys(value: unknown, allowed: string[]): boolean {
  return !!value && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).length === allowed.length && Object.keys(value).every(k => allowed.includes(k));
}
const positive = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n) && n > 0;
const hrValue = (n: unknown) => n === null || positive(n);
const fail = (): never => { throw new Error('Invalid swim sections'); };
function window(c: {start_seconds: number; end_seconds: number}, elapsed: number): boolean {
  return Number.isFinite(c.start_seconds) && c.start_seconds >= 0 && positive(c.end_seconds)
    && c.end_seconds > c.start_seconds && c.end_seconds <= elapsed + 2;
}
function hr(c: {average_hr_bpm: number | null; max_hr_bpm: number | null; hr_coverage: number}): boolean {
  return Number.isFinite(c.hr_coverage) && c.hr_coverage >= 0 && c.hr_coverage <= 1
    && hrValue(c.average_hr_bpm) && hrValue(c.max_hr_bpm)
    && (c.hr_coverage >= 0.9 || (c.average_hr_bpm === null && c.max_hr_bpm === null));
}
function record(c: SwimSectionRecord, elapsed: number, review = false): boolean {
  return keys(c, recordKeys) && typeof c.id === 'string' && c.id.length <= 80
    && /^lengths-\d+(?:-\d+)?-(25|50)m$/.test(c.id) && c.id.endsWith(`-${c.distance_m}m`)
    && ['freestyle','backstroke','breaststroke','butterfly'].includes(c.swim_stroke)
    && [25,50].includes(c.distance_m) && ['length_timer','length_timer_sum','native_lap_timer'].includes(c.timing_basis)
    && ['source','pool_length_inferred','source_and_pool_length'].includes(c.distance_basis)
    && window(c, elapsed) && positive(c.timer_seconds) && c.timer_seconds <= elapsed + 2
    && (review || Math.abs(c.timer_seconds - (c.end_seconds - c.start_seconds)) < 1) && hr(c);
}

/** Strict optional contract; raw FIT, GPS, diaries and unknown nested fields are rejected. */
export function validateSwimSections(value: unknown, bundle: WorkoutBundle): asserts value is SwimSections {
  const s = value as SwimSections;
  if (!keys(s, ['version','history_days','context_limit','context','records','reviews','comparisons','repetitions','unmeasured'])
    || bundle.activity.sport !== 'swimming' || bundle.history_days !== 84 || s.version !== 1 || s.history_days !== 84
    || s.context_limit !== 'menu_equipment_start_unconfirmed'
    || !keys(s.context, ['pool_length_m','device_name','collection_source','measurement_status','rest_included','session_type'])
    || !positive(s.context.pool_length_m) || s.context.pool_length_m !== bundle.metrics.pool_length_m
    || typeof s.context.device_name !== 'string' || !s.context.device_name.trim()
    || s.context.device_name !== bundle.activity.device_name
    || typeof s.context.collection_source !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(s.context.collection_source)
    || !['rest_separated','rest_included'].includes(s.context.measurement_status)
    || s.context.measurement_status !== bundle.metrics.swim_measurement_status
    || s.context.rest_included !== bundle.metrics.swim_rest_included
    || ![null,'lesson','free_swim'].includes(s.context.session_type)
    || s.context.session_type !== (bundle.metrics.swim_session_type ?? null)
    || !Array.isArray(s.records) || s.records.length > 8 || !Array.isArray(s.reviews) || s.reviews.length > 4
    || !Array.isArray(s.comparisons) || s.comparisons.length > 8
    || !Array.isArray(s.repetitions) || s.repetitions.length > 3
    || !Array.isArray(s.unmeasured) || s.unmeasured.length > 4) fail();
  const elapsed = bundle.activity.elapsed_time;
  if (s.records.some(c => !record(c, elapsed))
      || new Set(s.records.map(c => c.id)).size !== s.records.length
      || new Set(s.records.map(c => `${c.swim_stroke}:${c.distance_m}`)).size !== s.records.length) fail();
  const current = new Map(s.records.map(c => [c.id,c]));
  for (const review of s.reviews) {
    if (!keys(review, ['record','reasons']) || !record(review.record, elapsed, true)
      || current.has(review.record.id) || !Array.isArray(review.reasons) || !review.reasons.length
      || review.reasons.length > 16 || new Set(review.reasons).size !== review.reasons.length
      || review.reasons.some(r => !reasons.has(r))) fail();
  }
  if (new Set(s.reviews.map(r => r.record.id)).size !== s.reviews.length
      || new Set(s.comparisons.map(c => c?.current_id)).size !== s.comparisons.length) fail();
  for (const c of s.comparisons) {
    if (!keys(c, ['current_id','previous_activity_id','previous_date','previous_record','matching_activity_count'])) fail();
    const target = current.get(c.current_id);
    const previous = bundle.recent.find(r => r.id === c.previous_activity_id && r.date === c.previous_date);
    if (!target || !previous || previous.sport !== 'swimming' || previous.elapsed_time == null || !positive(previous.elapsed_time)
      || previous.pool_length_m !== s.context.pool_length_m || previous.device_name !== s.context.device_name
      || previous.swim_measurement_status !== s.context.measurement_status
      || previous.swim_rest_included !== s.context.rest_included
      || (previous.swim_session_type ?? null) !== s.context.session_type
      || !record(c.previous_record, previous.elapsed_time)
      || !['swim_stroke','distance_m','timing_basis','distance_basis'].every(k =>
        c.previous_record[k as keyof SwimSectionRecord] === target[k as keyof SwimSectionRecord])
      || !Number.isInteger(c.matching_activity_count) || c.matching_activity_count < 1
      || c.matching_activity_count > bundle.recent.length) fail();
  }
  const repeated = new Set<string>();
  for (const block of s.repetitions) {
    if (!keys(block, ['records']) || !Array.isArray(block.records) || block.records.length < 2 || block.records.length > 8) fail();
    for (let i = 0; i < block.records.length; i++) {
      const c = block.records[i], first = block.records[0], prior = block.records[i-1];
      const shared = current.get(c?.id);
      if (!record(c, elapsed) || c.timing_basis !== 'native_lap_timer' || repeated.has(c.id)
        || c.swim_stroke !== first.swim_stroke || c.distance_m !== first.distance_m
        || (i > 0 && (c.start_seconds < prior.end_seconds || c.start_seconds - prior.end_seconds > 300))
        || (shared && recordKeys.some(k => c[k as keyof SwimSectionRecord] !== shared[k as keyof SwimSectionRecord]))) fail();
      repeated.add(c.id);
    }
  }
  for (const u of s.unmeasured) {
    if (!keys(u, ['id','distance_m','start_seconds','end_seconds','average_hr_bpm','max_hr_bpm','hr_coverage'])
      || typeof u.id !== 'string' || u.id.length > 80 || !/^(length|lap)-\d+$/.test(u.id)
      || (u.distance_m !== null && u.distance_m !== 0) || !window(u, elapsed) || !hr(u)) fail();
  }
  if (new Set(s.unmeasured.map(u => u.id)).size !== s.unmeasured.length) fail();
}
