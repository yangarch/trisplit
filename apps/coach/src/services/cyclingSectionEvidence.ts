import type { WorkoutBundle } from '../types/workout';
import type { CyclingSection } from '../types/cyclingSections';

const time=(s:number)=>`${Math.floor(s/60)}:${String(Math.round(s%60)).padStart(2,'0')}`;
const period=(s:number)=>s%60===0?`${s/60}분`:`${Math.round(s)}초`;
const watts=(s:CyclingSection)=>s.average_watts===null?'':`평균 약 ${Math.round(s.average_watts)}W`;
const heart=(s:CyclingSection)=>s.average_hr_bpm===null?'':`평균 심박 약 ${Math.round(s.average_hr_bpm)}bpm`;
export function cyclingSectionFindings(bundle:WorkoutBundle): Array<{id:string;text:string;primary?:true;recommendation?:true}> {
  const s=bundle.cycling_sections;
  if(!s)return [];
  const findings:Array<{id:string;text:string;primary?:true;recommendation?:true}>=[];
  for(const c of s.sections) {
    const duration=c.end_seconds-c.start_seconds;
    const intro=c.kind==='elevation_climb_candidate'
      ? `시작 후 ${time(c.start_seconds)}~${time(c.end_seconds)}의 업힐 후보는 약 ${(c.distance_m!/1000).toFixed(2)}km, 평균 경사 약 ${c.grade_pct!.toFixed(1)}%이며`
      : `시작 후 ${time(c.start_seconds)}~${time(c.end_seconds)}의 ${period(duration)} 구간은`;
    let text=`${intro} ${[watts(c),heart(c)].filter(Boolean).join(', ')}입니다.`;
    const reference=s.power_references.find(r=>r.current_id===c.id);
    if(reference && c.average_watts!==null && reference.record.average_watts!==null) {
      text+=` 직전 84일 같은 ${period(duration)}의 관측 최고 약 ${Math.round(reference.record.average_watts)}W(${reference.previous_date.slice(0,10)}) 대비 ${(100*c.average_watts/reference.record.average_watts).toFixed(1)}%입니다.`;
    }
    if(c.kind==='observed_lower_power' && c.first_hr_bpm!==null && c.last_hr_bpm!==null)
      text+=` 처음과 끝 ${period(Math.min(30,duration/2))} 평균 심박은 약 ${Math.round(c.first_hr_bpm)}→${Math.round(c.last_hr_bpm)}bpm입니다.`;
    findings.push({id:`cycling_section_${c.id}`,text});
    const pair=s.route_comparisons.find(p=>p.current_id===c.id);
    if(pair) {
      const p=pair.record;
      text=`같은 경로 후보의 ${pair.previous_activity_id===bundle.activity.id ? `이 운동 ${time(p.start_seconds)}~${time(p.end_seconds)}` : pair.previous_date.slice(0,10)} 기록은 약 ${period(p.end_seconds-p.start_seconds)}, 이번은 약 ${period(duration)}입니다. 이전 ${[watts(p),heart(p)].filter(Boolean).join(', ')}, 이번 ${[watts(c),heart(c)].filter(Boolean).join(', ')}입니다.`;
      findings.push({id:`cycling_section_route_${c.id}`,text});
    }
  }
  const steady=s.sections.filter(c=>c.kind==='sustained_power_candidate')
    .sort((a,b)=>(b.end_seconds-b.start_seconds)-(a.end_seconds-a.start_seconds))[0];
  const primary=s.route_comparisons[0] ? `cycling_section_route_${s.route_comparisons[0].current_id}`
    : s.context.is_indoor && steady ? `cycling_section_${steady.id}`
    : findings.find(f=>f.id==='cycling_section_peak-300s')?.id ?? findings[0]?.id;
  const first=findings.find(f=>f.id===primary);
  if(first)first.primary=true;
  const reference=steady && s.power_references.find(r=>r.current_id===steady.id);
  if(s.context.is_indoor && /(?:^|[-: ])race(?:[: -]|$)/i.test(bundle.activity.name)
    && steady && steady.average_watts!==null && reference?.record.average_watts
    && steady.average_watts/reference.record.average_watts<.9) {
    findings.push({id:'cycling_recommendation_pacing',recommendation:true,
      text:`체감상 여유가 있었던 레이스라면, 다음 비슷한 레이스에서 ${time(steady.start_seconds)}~${time(steady.end_seconds)}의 지속 구간 출력을 조금 높여보세요.`});
  }
  return findings;
}
