import { WorkoutBundle } from '../types/workout';

const time = (seconds: number) => {
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}분 ${whole % 60}초`;
};
const rounded = (value: number) => Math.round(value);
const race = (name?: string) => /(?:^|[-: ])race(?:[: -]|$)/i.test(name ?? '');

type DayRide = {date: string; moving_time: number; distance: number; tss?: number | null;
  intensity_factor?: number | null; peak_20m_watts?:number; prior_best_20m_watts?:number; is_indoor: boolean; name?: string};

/** Daily context ends at the activity being analyzed. Future rides are excluded. */
export function cyclingTrainingEvidence(bundle: WorkoutBundle) {
  const training = bundle.cycling_sections?.training;
  if (!training) return undefined;
  const {activity, metrics} = bundle;
  const date = activity.start_date_local!.slice(0,10);
  const today: DayRide[] = [...bundle.recent.filter(r=>r.sport==='cycling' && r.date.slice(0,10)===date),
    {...activity,date:activity.start_date_local!,tss:metrics.tss,intensity_factor:metrics.intensity_factor}];
  today.sort((a,b)=>a.date.localeCompare(b.date));
  const allLoad = (rides: DayRide[]) => rides.every(r=>r.tss!=null)
    ? rides.reduce((sum,r)=>sum+r.tss!,0) : null;
  const totalTime = (rides: DayRide[]) => rides.reduce((sum,r)=>sum+r.moving_time,0);
  const tss=allLoad(today);
  const ratio=100*(training.zone_seconds[0]+training.zone_seconds[1])/training.observed_seconds;
  const facts=[
    `오늘 이 활동까지의 사이클 기록 ${today.length}건, 합산 이동 시간 ${time(totalTime(today))}, 거리 ${(today.reduce((sum,r)=>sum+r.distance,0)/1000).toFixed(1)}km.${tss===null?'':` 합산 TSS 약 ${rounded(tss)}.`}`,
    `현재 라이딩의 FTP 기준 ${training.ftp_watts}W. 파워 관측 시간 ${time(training.observed_seconds)}, Z1~2 합계 ${ratio.toFixed(1)}%. 각 존의 시간은 ${training.zone_seconds.map((s,i)=>`Z${i+1} ${time(s)}`).join(', ')}.`,
    `현재 라이딩의 기록 분류: ${{race:'기록상 레이스',low_intensity:'저강도 위주',mixed_intensity:'혼합 강도',unclassified:'분류 보류'}[training.ride_type]}. 의도와 체감은 미확인.`,
    `현재 라이딩의 고출력 후보는 5초 이동평균 FTP 105% 이상의 지속 구간 ${training.effort_count}건, FTP 150% 이상의 짧은 고출력 후보 ${training.sprint_count}건.`,
    `현재 라이딩에서 관측한 일량은 ${rounded(training.work_kj)}kJ.`,
  ];
  const windows = (bundle.cycling?.time_windows ?? []).filter(w=>w.average_watts!=null && w.power_coverage>=.98);
  if (windows.length>=2) {
    const timeline = windows.map(w=>`${time(w.start_seconds)}~${time(w.end_seconds)} 평균 ${rounded(w.average_watts!)}W${w.average_heartrate==null?'':`·${rounded(w.average_heartrate)}bpm`}`);
    // A length of up to 12 windows is already enforced by the input contract.
    for (let i=0;i<timeline.length;i+=6) facts.push('현재 라이딩의 시간대별 관측: '+timeline.slice(i,i+6).join(', ')+'.');
  }
  const insights: string[]=[];
  const earlier=today.slice(0,-1);
  const previous=earlier[earlier.length-1];
  if (previous) {
    facts.push(`같은 날 앞선 라이딩 ${race(previous.name)?'기록상 레이스':'기록'}의 이동 시간 ${time(previous.moving_time)}${previous.tss==null?'':`, TSS 약 ${rounded(previous.tss)}`}. 현재 라이딩${metrics.tss==null?'':`의 TSS 약 ${rounded(metrics.tss)}`}.`);
  }
  const priorRace = [...earlier].reverse().find(r=>race(r.name) && r.peak_20m_watts!=null);
  if (priorRace) {
    const power=rounded(priorRace.peak_20m_watts!);
    const best=priorRace.prior_best_20m_watts;
    facts.push(`같은 날 앞선 기록상 레이스의 최고 20분 평균 약 ${power}W${best==null?'':`, 해당 레이스 직전 84일 같은 환경·수집 경로의 관측 최고 약 ${rounded(best)}W`}.`);
    if (best!=null && priorRace.peak_20m_watts!>best && training.ride_type==='low_intensity') {
      insights.push(`앞선 레이스에서 최고 20분 기록을 약 ${rounded(priorRace.peak_20m_watts!-best)}W 높였고, 이후 기록은 Z1~2 ${ratio.toFixed(1)}%였다. 이날 훈련의 핵심 성과는 레이스의 지속 출력이며 후속 운동은 저강도 위주였다는 구성이 확인됨.`);
    }
  }
  if (training.observed_seconds/activity.elapsed_time>=.98 && training.ride_type==='low_intensity' && training.sprint_count>0) {
    const peak=bundle.cycling_sections?.sections.find(s=>s.id==='peak-15s')?.average_watts;
    insights.push(`현재 라이딩은 Z1~2 ${ratio.toFixed(1)}%인 저강도 위주 기록에 짧은 고출력 후보가 ${training.sprint_count}건${peak==null?'':`, 최고 15초 약 ${rounded(peak)}W`} 있었다. 회복 목적이었다면 다음에는 짧은 고출력을 생략하고 낮은 강도를 유지하는 선택지를 제안할 수 있다.`);
  }
  // Compare with a prior day containing the same number of indoor/outdoor and
  // named-race rides. Require complete comparable TSS and a closed prior day.
  const priorDays = new Map<string, DayRide[]>();
  // The oldest date can be clipped by the rolling 84-day cutoff.
  const fromDate = new Date(Date.parse(date+'T00:00:00Z')-84*86400000).toISOString().slice(0,10);
  for (const r of bundle.recent) {
    if (r.sport!=='cycling' || r.date.slice(0,10)>=date || r.date.slice(0,10)<=fromDate) continue;
    const key=r.date.slice(0,10);
    priorDays.set(key,[...(priorDays.get(key)??[]),r]);
  }
  const pattern=(rides:DayRide[])=>rides.map(r=>`${r.is_indoor}:${race(r.name)}`).sort().join('|');
  const match=[...priorDays.entries()].filter(([,rides])=>pattern(rides)===pattern(today)
    && allLoad(rides)!==null && totalTime(rides)>0).sort(([a],[b])=>b.localeCompare(a))[0];
  if (match && tss!==null && totalTime(today)>0) {
    const [day,rides]=match;
    const old=allLoad(rides)!;
    const delta=totalTime(today)-totalTime(rides);
    const relation=delta<0?'짧음':'김';
    const deltaLoad=tss-old;
    const currentRate = tss/totalTime(today)*3600;
    const previousRate = old/totalTime(rides)*3600;

    const loadText=deltaLoad<0?'낮음':deltaLoad>0?'높음':'같음';
    insights.push(`오늘 이 활동까지의 이동 시간 ${time(totalTime(today))}, TSS 약 ${rounded(tss)}. 같은 실내외·레이스 수·기록 수의 직전 비교일 ${day}는 ${time(totalTime(rides))}, TSS 약 ${rounded(old)}. 이전 대비 이동 시간은 ${delta===0?'같음':`${time(Math.abs(delta))} ${relation}`}, 합산 TSS는 ${deltaLoad===0?'같음':`약 ${rounded(Math.abs(deltaLoad))} ${loadText}`}. 시간당 TSS는 과거 약 ${rounded(previousRate)}에서 오늘 약 ${rounded(currentRate)}. ${previousRate>0?`시간당 TSS 변화 ${(100*(currentRate/previousRate-1)).toFixed(1)}%.`:''} 같은 시간에 누적한 훈련부하 차이로 해석할 수 있음.`);
  }
  const best = bundle.cycling_sections!.sections.find(s=>s.id==='peak-1200s');
  const reference = bundle.cycling_sections!.power_references.find(r=>r.current_id==='peak-1200s');
  if (best?.average_watts!=null && reference?.record.average_watts!=null
    && best.average_watts>reference.record.average_watts) {
    insights.push(`직전 84일 동일 실내외 환경·수집 경로의 20분 관측 최고가 약 ${rounded(reference.record.average_watts)}W에서 ${rounded(best.average_watts)}W로 약 ${rounded(best.average_watts-reference.record.average_watts)}W 높아졌다. 해당 기록을 향후 비슷한 레이스의 지속 출력 비교 기준으로 활용할 수 있다.`);
  }
  if (training.sprint_candidates.length) {
    const fastest=[...training.sprint_candidates].sort((a,b)=>b.average_watts-a.average_watts)[0];
    facts.push(`기록된 짧은 고출력 후보 중 평균 파워가 높은 구간은 시작 후 ${time(fastest.start_seconds)}~${time(fastest.end_seconds)}, 평균 약 ${rounded(fastest.average_watts)}W${fastest.average_hr_bpm===null?'':`, 평균 심박 약 ${rounded(fastest.average_hr_bpm)}bpm`}.`);
  }
  if (training.observed_seconds/bundle.activity.elapsed_time<.98) facts.push('파워 분포는 실제 측정된 시간만 포함하며 전체 운동 시간을 대표하지 않을 수 있음.');
  return {facts, insights};
}
