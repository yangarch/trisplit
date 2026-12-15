import type { WorkoutBundle } from '../types/workout';
import type { SwimSectionRecord } from '../types/swimSections';

const names = { freestyle:'자유형', backstroke:'배영', breaststroke:'평영', butterfly:'접영' };
const seconds = (s: number) => `약 ${s.toFixed(2)}초`;
function hr(c: Pick<SwimSectionRecord, 'average_hr_bpm'|'max_hr_bpm'>): string {
  return [c.average_hr_bpm !== null ? `구간 평균 심박 약 ${Math.round(c.average_hr_bpm)}bpm` : '',
    c.max_hr_bpm !== null ? `최대 심박 약 ${Math.round(c.max_hr_bpm)}bpm` : ''].filter(Boolean).join(', ');
}

export function swimSectionFindings(bundle: WorkoutBundle): Array<{id: string; text: string; primary?: true}> {
  const s = bundle.swim_sections;
  if (!s) return [];
  const findings: Array<{id: string; text: string; primary?: true}> = [];
  const current = new Map(s.records.map(c => [c.id,c]));
  s.records.forEach((c, i) => findings.push({id:`swim_section_record_${i}`,
    text:`이번 기기 기록의 ${names[c.swim_stroke]} ${c.distance_m}m 최단 후보는 ${seconds(c.timer_seconds)}입니다.${hr(c) ? ` ${hr(c)}입니다.` : ''}`}));
  s.comparisons.forEach((pair, i) => {
    const c=current.get(pair.current_id)!, p=pair.previous_record;
    const delta=c.timer_seconds-p.timer_seconds;
    const heart=c.average_hr_bpm !== null && p.average_hr_bpm !== null
      ? ` 같은 구간 평균 심박은 약 ${Math.round(p.average_hr_bpm)}→${Math.round(c.average_hr_bpm)}bpm입니다.` : '';
    findings.push({id:`swim_section_comparison_${i}`, text:`기록 조건이 맞는 직전 ${pair.previous_date.slice(0,10)}의 ${names[c.swim_stroke]} ${c.distance_m}m 후보는 ${seconds(p.timer_seconds)}, 이번은 ${seconds(c.timer_seconds)}로 ${delta === 0 ? '시간 차이가 없습니다' : `${seconds(Math.abs(delta))} ${delta < 0 ? '짧습니다' : '길습니다'}`}.${heart}`});
  });
  s.reviews.slice(0,2).forEach((r,i) => findings.push({id:`swim_section_review_${i}`,
    text:`기기 분류 ${names[r.record.swim_stroke]} ${r.record.distance_m}m에 ${seconds(r.record.timer_seconds)}가 기록됐으나, ${r.reasons.includes('short_relative_to_session_peers') ? '같은 운동의 동일 영법·거리 기록 대비 매우 짧아 메뉴·길이 감지를 확인할' : '구간 연결·시간·분류를 확인할'} 후보입니다.`}));
  s.repetitions.slice(0,2).forEach((b,i) => {
    const first=b.records[0];
    const last=b.records[b.records.length-1];
    findings.push({id:`swim_section_repetition_${i}`, text:`기기에 ${names[first.swim_stroke]} ${first.distance_m}m 규격으로 이어 기록된 ${b.records.length}개 랩의 시간은 ${b.records.map(c=>seconds(c.timer_seconds)).join(', ')}입니다. 첫 랩은 ${seconds(first.timer_seconds)}, 마지막 랩은 ${seconds(last.timer_seconds)}입니다.`});
  });
  s.unmeasured.slice(0,2).forEach((u,i) => findings.push({id:`swim_section_unmeasured_${i}`,
    text:`FIT 기록 시작 후 약 ${Math.round(u.start_seconds)}~${Math.round(u.end_seconds)}초 구간은 거리 미측정/0으로 기록됐습니다.${hr(u) ? ` ${hr(u)}입니다.` : ''} 활동 종류는 미확인입니다.`}));
  // Prefer full recorded laps, then longer distances. Do not rank by dramatic HR changes.
  const rank = (c: SwimSectionRecord) => (c.timing_basis === 'native_lap_timer' ? 0 : 10) + (c.distance_m === 50 ? 0 : 1);
  const pair = s.comparisons.map((p,i)=>({i,c:current.get(p.current_id)!})).sort((a,b)=>rank(a.c)-rank(b.c) || a.i-b.i)[0];
  const best = s.records.map((c,i)=>({i,c})).sort((a,b)=>rank(a.c)-rank(b.c) || a.i-b.i)[0];
  const primaryId = pair ? `swim_section_comparison_${pair.i}` : best ? `swim_section_record_${best.i}` : findings[0]?.id;
  const primary = findings.find(f=>f.id === primaryId);
  if (primary) primary.primary=true;
  return findings;
}
