import { CyclingSections, validateCyclingSections } from './cyclingSections';
import { StravaActivity, StravaLap, StravaStreams } from './strava';
import { SwimSections, validateSwimSections } from './swimSections';

export type SwimMeasurementStatus = 'rest_separated' | 'rest_included' | 'unverified' | 'invalid';
export type Sport = 'cycling' | 'running' | 'swimming';
export const HISTORY_WEEK_MS = 7 * 24 * 60 * 60 * 1000;

// The producer supplies local wall time without an offset. Parse on a UTC
// clock so the deployment host's timezone cannot shift a weekly boundary.
export function wallTimeMs(value: string): number {
  return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/.test(value) ? Date.parse(`${value}Z`) : NaN;
}

export interface WorkoutActivity extends Omit<StravaActivity, 'average_heartrate' | 'max_heartrate' | 'average_speed' | 'max_speed'> {
  sport: Sport;
  is_indoor: boolean;
  device_name: string | null;
  total_elevation_gain: number | null;
  average_heartrate: number | null;
  max_heartrate: number | null;
  average_speed: number | null;
  max_speed: number | null;
}
export interface WorkoutBundle {
  schema_version: 1;
  history_days?: 28 | 84;
  activity: WorkoutActivity;
  metrics: {
    np_computed: number | null;
    intensity_factor: number | null;
    tss: number | null;
    ftp_watts: number | null;
    ftp_date: string | null;
    swim_rest_included: boolean;
    swim_measurement_status?: SwimMeasurementStatus;
    pool_length_m?: number | null;
    swim_session_type?: 'lesson' | 'free_swim' | null;
  };
  laps: StravaLap[];
  streams: StravaStreams;
  recent: Array<{
    id: number; sport: Sport; date: string; distance: number; moving_time: number;
    average_speed: number | null; average_heartrate: number | null;
    is_indoor: boolean; swim_rest_included: boolean;
    swim_measurement_status?: SwimMeasurementStatus;
    type?: string; np_computed?: number | null; pool_length_m?: number | null;
    collection_source?: string | null; tss?: number; intensity_factor?: number; peak_20m_watts?: number; prior_best_20m_watts?: number; name?: string; elapsed_time?: number | null; device_name?: string | null;
    swim_session_type?: 'lesson' | 'free_swim' | null;
  }>;
  cycling?: {
    resolution_seconds: 30;
    block_threshold_watts: number | null;
    sustained_blocks: PowerWindow[];
    time_windows: PowerWindow[];
  };
  swim_sections?: SwimSections;
  cycling_sections?: CyclingSections;
  stream_summary: Record<string, number | null>;
  provenance: {
    pipeline_run: string;
    exported_at: string;
    quality_checked: true;
    source: 'trisplit-gold';
    limitations: string[];
  };
}

export interface PowerWindow {
  start_seconds: number; end_seconds: number;
  power_seconds: number; power_coverage: number; average_watts: number | null;
  heartrate_seconds: number; average_heartrate: number | null;
}

const measurementStatus = (v: unknown) => v === undefined || ['rest_separated','rest_included','unverified','invalid'].includes(v as string);
const SPORTS = new Set(['cycling', 'running', 'swimming']);
const optionalPositive = (v: unknown) => v == null || (typeof v === 'number' && Number.isFinite(v) && v > 0);
const TYPES: Record<Sport, Set<string>> = {
  cycling: new Set(['Ride', 'VirtualRide', 'EBikeRide', 'GravelRide', 'MountainBikeRide']),
  running: new Set(['Run', 'TrailRun', 'VirtualRun']),
  swimming: new Set(['Swim', 'OpenWaterSwim']),
};

/** Only the allowlisted producer contract enters the queue or model prompt. */
export function validateBundle(value: unknown): asserts value is WorkoutBundle {
  if (!value || typeof value !== 'object') throw new Error('Invalid bundle');
  const b = value as WorkoutBundle;
  const a = b.activity;
  if (b.schema_version !== 1 || !a || !SPORTS.has(a.sport) || !TYPES[a.sport]?.has(a.type)
      || !Number.isSafeInteger(a.id) || a.id <= 0 || typeof a.name !== 'string' || a.name.length > 500
      || !a.start_date_local || !Number.isFinite(wallTimeMs(a.start_date_local)) || typeof a.is_indoor !== 'boolean'
      || ![a.distance, a.moving_time, a.elapsed_time].every(n => Number.isFinite(n) && n >= 0)
      || [a.average_speed,a.max_speed,a.average_heartrate,a.max_heartrate,a.total_elevation_gain]
        .some(n => n !== null && (!Number.isFinite(n) || n < 0))
      || (a.device_name !== null && (typeof a.device_name !== 'string' || a.device_name.length > 500))
      || (b.history_days !== undefined && b.history_days !== 28 && b.history_days !== 84)
      || !Array.isArray(b.laps) || !Array.isArray(b.recent) || b.recent.length > (b.history_days === 84 ? 600 : 200)
      || !b.streams || !b.metrics || !b.stream_summary
      || b.provenance?.quality_checked !== true || b.provenance.source !== 'trisplit-gold'
      || typeof b.provenance.pipeline_run !== 'string' || !b.provenance.pipeline_run
      || !Array.isArray(b.provenance.limitations)) throw new Error('Invalid workout contract');
  if (b.laps.length > 2000 || b.laps.some(l => !l || ![l.distance, l.moving_time, l.elapsed_time, l.average_speed]
    .every(n => Number.isFinite(n) && n >= 0))) throw new Error('Invalid laps');
  for (const [key, values] of Object.entries(b.streams)) {
    if (!['time', 'distance', 'velocity_smooth', 'heartrate'].includes(key) || !Array.isArray(values)
        || values.length > 100000 || values.some(v => v !== null && !Number.isFinite(v))) throw new Error('Invalid streams');
  }
  if (a.sport !== 'swimming' && Object.keys(b.streams).length) throw new Error('Raw streams are swimming-only');
  const cutoff = wallTimeMs(a.start_date_local);
  if (new Set(b.recent.map(r => r?.id)).size !== b.recent.length
    || b.recent.some(r => !r || !SPORTS.has(r.sport) || typeof r.date !== 'string'
      || !Number.isSafeInteger(r.id) || r.id <= 0 || !Number.isFinite(wallTimeMs(r.date))
      || wallTimeMs(r.date) < cutoff - (b.history_days ?? 28) / 7 * HISTORY_WEEK_MS
      || ![r.distance, r.moving_time].every(n => Number.isFinite(n) && n >= 0)
      || [r.average_speed,r.average_heartrate].some(n => n !== null && (!Number.isFinite(n) || n < 0))
      || !measurementStatus(r.swim_measurement_status) || (r.swim_measurement_status !== undefined && r.sport !== 'swimming')
      || typeof r.is_indoor !== 'boolean' || typeof r.swim_rest_included !== 'boolean'
      || (r.type !== undefined && !TYPES[r.sport].has(r.type))
      || (r.name !== undefined && (typeof r.name !== 'string' || r.name.length > 500))
      || (r.device_name != null && (typeof r.device_name !== 'string' || r.device_name.length > 500))
      || (r.elapsed_time != null && (!Number.isFinite(r.elapsed_time) || r.elapsed_time < 0))
      || (r.swim_session_type != null && (r.sport !== 'swimming' || !['lesson', 'free_swim'].includes(r.swim_session_type)))
      || !optionalPositive(r.pool_length_m) || (r.pool_length_m != null && r.sport !== 'swimming')
      || (r.np_computed != null && (r.sport !== 'cycling' || !Number.isFinite(r.np_computed) || r.np_computed < 0))
      || r.date >= a.start_date_local! || r.id === a.id)) throw new Error('Invalid historical context');
  // Unknown fields are forbidden, including coordinates, tokens and descriptions.
  const allowed: Record<string, string[]> = {
    root: ['schema_version', 'history_days', 'activity', 'metrics', 'laps', 'streams', 'recent', 'cycling', 'swim_sections', 'cycling_sections', 'stream_summary', 'provenance'],
    activity: ['id', 'name', 'sport', 'type', 'sport_type', 'distance', 'moving_time', 'elapsed_time',
      'average_speed', 'max_speed', 'average_heartrate', 'max_heartrate', 'start_date_local',
      'is_indoor', 'device_name', 'total_elevation_gain'],
    metrics: ['np_computed', 'intensity_factor', 'tss', 'ftp_watts', 'ftp_date', 'swim_rest_included', 'swim_measurement_status', 'pool_length_m', 'swim_session_type'],
    provenance: ['pipeline_run', 'exported_at', 'quality_checked', 'source', 'limitations'],
  };
  for (const [part, fields] of Object.entries(allowed)) {
    const obj = part === 'root' ? b : (b as unknown as Record<string, unknown>)[part];
    if (!obj || Object.keys(obj).some(k => !fields.includes(k))) throw new Error(`Unknown ${part} field`);
  }
  for (const key of ['np_computed', 'intensity_factor', 'tss', 'ftp_watts'] as const)
    if (b.metrics[key] !== null && (!Number.isFinite(b.metrics[key]) || b.metrics[key]! < 0)) throw new Error('Invalid metrics');
  if (!measurementStatus(b.metrics.swim_measurement_status)
      || (b.metrics.swim_measurement_status !== undefined && a.sport !== 'swimming')
      || typeof b.metrics.swim_rest_included !== 'boolean'
      || !optionalPositive(b.metrics.pool_length_m) || (b.metrics.pool_length_m != null && a.sport !== 'swimming')
      || (b.metrics.swim_session_type != null && (a.sport !== 'swimming' || !['lesson', 'free_swim'].includes(b.metrics.swim_session_type)))
      || (b.metrics.ftp_date !== null && (typeof b.metrics.ftp_date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(b.metrics.ftp_date)))
      || b.provenance.limitations.length > 30 || b.provenance.limitations.some(s => typeof s !== 'string' || s.length > 1000)) throw new Error('Invalid metadata');
  const lapKeys = ['id', 'name', 'distance', 'moving_time', 'elapsed_time', 'average_speed', 'max_speed', 'average_heartrate', 'lap_index'];
  const recentKeys = ['id', 'sport', 'date', 'distance', 'moving_time', 'average_speed', 'average_heartrate', 'is_indoor', 'swim_rest_included', 'swim_measurement_status', 'type', 'np_computed', 'pool_length_m', 'name', 'elapsed_time', 'device_name', 'swim_session_type', 'collection_source', 'tss', 'intensity_factor', 'peak_20m_watts', 'prior_best_20m_watts'];
  if (b.laps.some(l => Object.keys(l).some(k => !lapKeys.includes(k)))
      || b.recent.some(r => Object.keys(r).some(k => !recentKeys.includes(k)))
      || Object.entries(b.stream_summary).some(([k, v]) => !/^(recorded_seconds|elapsed_seconds|time_coverage|(first|second)_(watts|heartrate|speed_ms)(_seconds)?)$/.test(k)
        || (v !== null && !Number.isFinite(v)))) throw new Error('Invalid evidence field');
  if (b.recent.some(r => r.collection_source != null && (typeof r.collection_source !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(r.collection_source)))) throw new Error('Invalid collection source');
  if (b.recent.some(r => [r.tss,r.intensity_factor].some(v=>v!==undefined
    && (r.sport!=='cycling'||!Number.isFinite(v)||v<0)))) throw new Error('Invalid historical training load');
  if (b.recent.some(r => [r.peak_20m_watts,r.prior_best_20m_watts].some(v=>v!==undefined
    && (r.sport!=='cycling'||r.date.slice(0,10)!==a.start_date_local!.slice(0,10)||!Number.isFinite(v)||v<0))
    || (r.prior_best_20m_watts!==undefined && (r.peak_20m_watts===undefined||r.prior_best_20m_watts<=0)))) {
    throw new Error('Invalid same-day cycling performance');
  }
  if (b.cycling_sections !== undefined) validateCyclingSections(b.cycling_sections,b);
  if (b.cycling !== undefined) validateCyclingEvidence(b.cycling, a);
  if (b.swim_sections !== undefined) validateSwimSections(b.swim_sections, b);
}

function validateCyclingEvidence(c: NonNullable<WorkoutBundle['cycling']>, a: WorkoutActivity): void {
  const fields = ['resolution_seconds', 'block_threshold_watts', 'sustained_blocks', 'time_windows'];
  const windowFields = ['start_seconds', 'end_seconds', 'power_seconds', 'power_coverage',
    'average_watts', 'heartrate_seconds', 'average_heartrate'];
  if (!c || a.sport !== 'cycling' || Object.keys(c).length !== fields.length || Object.keys(c).some(k => !fields.includes(k))
    || c.resolution_seconds !== 30 || !optionalPositive(c.block_threshold_watts)
    || !Array.isArray(c.sustained_blocks) || c.sustained_blocks.length > 32
    || !Array.isArray(c.time_windows) || c.time_windows.length > 12) throw new Error('Invalid cycling evidence');
  for (const windows of [c.sustained_blocks, c.time_windows]) {
    let previousEnd = 0;
    for (const w of windows) {
      if (!w || Object.keys(w).length !== windowFields.length || Object.keys(w).some(k => !windowFields.includes(k))
        || ![w.start_seconds, w.end_seconds, w.power_seconds, w.power_coverage, w.heartrate_seconds]
          .every(v => Number.isFinite(v) && v >= 0)
        || w.start_seconds < previousEnd || w.end_seconds <= w.start_seconds || w.end_seconds > a.elapsed_time
        || w.power_coverage > 1.000001 || w.power_seconds > w.end_seconds - w.start_seconds + 0.000001
        || w.heartrate_seconds > w.end_seconds - w.start_seconds + 0.000001
        || (w.average_watts !== null && (!Number.isFinite(w.average_watts) || w.average_watts < 0))
        || !optionalPositive(w.average_heartrate)
        || (w.power_seconds === 0) !== (w.average_watts === null)
        || (w.heartrate_seconds === 0) !== (w.average_heartrate === null)
        || Math.abs(w.power_coverage - w.power_seconds / (w.end_seconds - w.start_seconds)) > 0.000001)
        throw new Error('Invalid power window');
      previousEnd = w.end_seconds;
    }
  }
}
