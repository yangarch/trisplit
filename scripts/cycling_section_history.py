"""Streaming canonical cycling history -> bounded coordinate-free contract.

Targets must be added before historical rides. Each reference timeline is used
once then discarded; only summaries and comparisons survive. No model calls.
"""
from datetime import datetime,timedelta
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from itertools import groupby,islice
import re

from scripts import cycling_sections as c,cycling_routes as routes,cycling_training


def wall(row):
    return datetime.fromisoformat(str(row['raw']['start_date_local'])[:19])


def source(row):
    s=(row['raw'].get('_intervals') or {}).get('source')
    return s if isinstance(s,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,64}',s) else None


def metadata(row):
    return {'elapsed_time':row['elapsed_time'],'date':wall(row).date().isoformat(),
            'is_indoor':bool(row['is_indoor']),
            'device_watts':False if row.get('power_dropout') else row.get('device_watts')}


def compact(row,timeline,kind=None):
    a,b=row['start_s'],row['end_s']
    edges=timeline.hr_edges(a,b)
    return {'id':row['id'],'kind':kind or row['kind'],
            'start_seconds':a,'end_seconds':b,
            'average_watts':row['average_watts'],'power_coverage':row['power_coverage'],
            'average_hr_bpm':row['average_heartrate'],'hr_coverage':row['heartrate_coverage'],
            'first_hr_bpm':edges['first']['average_heartrate'],'last_hr_bpm':edges['last']['average_heartrate'],
            'first_hr_coverage':edges['first']['coverage'],'last_hr_coverage':edges['last']['coverage'],
            'distance_m':row.get('distance_m'),'net_gain_m':row.get('net_gain_m'),
            'grade_pct':row.get('average_grade_pct')}


def representative(rows,n):
    if len(rows)<=n:return rows
    # Keep long efforts and the final occurrence, so late efforts remain visible.
    picked={r['id']:r for r in sorted(rows,key=lambda r:(-r['duration_s'],r['start_s']))[:n-1]}
    picked[rows[-1]['id']]=rows[-1]
    if len(picked)<n:
        for r in rows:
            picked[r['id']]=r
            if len(picked)==n:break
    return sorted(picked.values(),key=lambda r:r['start_s'])


def route_pair(target,row,timeline,parts,section):
    path=target['paths'].get(section['id'])
    if path is None:return None
    match=routes.match_route(path,parts)
    if match is None:return None
    start,end=match['start_s'],match['end_s']
    if not 0<=start<end<=timeline.span:return None
    first,last=timeline.geometry_at(start),timeline.geometry_at(end)
    if first is None or last is None or last[0]<=first[0] or last[1]<first[1]:return None
    if timeline.total('geo_s',start,end)<(end-start)*.98:return None
    distance,gain=last[0]-first[0],last[1]-first[1]
    if (abs(distance/section['distance_m']-1)>.15
            or abs(100*gain/distance-section['grade_pct'])>1.5):return None
    record=compact({'id':'route-reference','kind':'elevation_climb_candidate',
                    **timeline.window(start,end),'distance_m':distance,'net_gain_m':gain,
                    'average_grade_pct':100*gain/distance},timeline)
    return {'current_id':section['id'],'previous_activity_id':int(row['activity_id']),
            'previous_date':wall(row).isoformat(),'record':record,'basis':'same_route_candidate',
            'max_error_m':match['max_error_m'],'mean_error_m':match['mean_error_m'],
            'anchor_count':match['anchor_count']}


class CyclingHistory:
    def __init__(self,targets,training=False):
        self.rows={int(r['activity_id']):r for r in targets if r['sport']=='cycling'}
        self.current={}
        self.seen=set()
        self.closed=False
        self.finished=None
        self.training=training

    def add(self,row,points):
        if self.finished is not None:raise ValueError('Cycling history already finalized')
        aid=int(row['activity_id'])
        if aid in self.seen:return
        self.seen.add(aid)
        points=list(islice(points,1_000_001))
        if len(points)>1_000_000:raise ValueError('Too many cycling points')
        if row['sport']!='cycling':return
        timeline=c.Timeline(metadata(row),points)
        if aid in self.rows:
            if self.closed:raise ValueError('Cycling targets must precede historical rows')
            anchor=({'watts':row['ftp_watts'],'effective_date':str(row['ftp_date']) if row.get('ftp_date') else None,
                     'source':'user_log'} if c.positive(row.get('ftp_watts')) else None)
            evidence=c.summarize(metadata(row),points,anchor)
            climbs,_=c.climb_windows(timeline,not row['is_indoor'],limit=None)
            selected=(evidence['peak_power_windows']+representative(evidence['sustained_power_blocks'],3)
                      +representative(evidence['effort_candidates'],2)+representative(climbs,3)
                      +representative(evidence['lower_power_followups'],2))
            sections=[compact(s,timeline) for s in selected]
            parts=routes.tracks(points) if row['is_indoor'] is False else []
            paths={s['id']:routes.route_for_window(parts,s['start_seconds'],s['end_seconds'])
                   for s in sections if s['kind']=='elevation_climb_candidate'}
            profile = None
            if self.training and evidence['ftp_anchor'] and evidence['ftp_anchor']['usable_for_classification']:
                profile = cycling_training.profile(timeline, anchor['watts'], name=row.get('name') or '',
                                                   effort_count=evidence['effort_candidate_count'])
            self.current[aid]={'row':row,'timeline':timeline,'parts':parts,'paths':paths,
                'bundle':{'version':1,'history_days':84,
                          'context':{'is_indoor':bool(row['is_indoor']),'collection_source':source(row),
                                     'power_provenance':timeline.power_provenance,
                                     'equipment_match':'unconfirmed'},
                          'sections':sections,'power_references':[],'route_comparisons':[],
                          **({'training':profile} if profile is not None else {})},
                'best':{},'matched':{},'counts':{}}
        else:
            self.closed=True
            self._reference(row,timeline,routes.tracks(points) if row['is_indoor'] is False else [])

    def _reference(self,row,timeline,parts):
        peak_cache={}
        for target in self.current.values():
            now,prior=wall(target['row']),wall(row)
            if not now-timedelta(days=84)<=prior<now or int(row['activity_id'])==int(target['row']['activity_id']):continue
            if (not source(row) or source(row)!=source(target['row'])
                    or bool(row['is_indoor'])!=bool(target['row']['is_indoor'])):continue
            if timeline.power_provenance=='recorded' and target['timeline'].power_provenance=='recorded':
                for section in target['bundle']['sections']:
                    if section['kind'] not in ('peak_power','sustained_power_candidate'):continue
                    duration=section['end_seconds']-section['start_seconds']
                    if duration not in peak_cache:
                        peaks=c.peak_windows(timeline,(duration,))
                        peak_cache[duration]=peaks[0] if peaks else None
                    peak=peak_cache[duration]
                    if peak is None or peak['average_watts']<=0:continue
                    sid=section['id']
                    target['counts'][sid]=target['counts'].get(sid,0)+1
                    best=target['best'].get(sid)
                    if best is None or (peak['average_watts'],prior)>(best['record']['average_watts'],datetime.fromisoformat(best['previous_date'])):
                        target['best'][sid]={'current_id':sid,'previous_activity_id':int(row['activity_id']),
                            'previous_date':prior.isoformat(),'record':compact(peak,timeline),
                            'basis':'same_duration_recorded_best'}
            if row['is_indoor']:continue
            a,b=row.get('gear_id'),target['row'].get('gear_id')
            if a and b and a!=b:continue
            for section in target['bundle']['sections']:
                path=target['paths'].get(section['id'])
                if path is None:continue
                pair=route_pair(target,row,timeline,parts,section)
                if pair is None:continue
                best=target['matched'].get(section['id'])
                if best is None or pair['previous_date']>best['previous_date']:
                    target['matched'][section['id']]=pair

    def finish(self):
        if self.finished is not None:return self.finished
        # Other exported targets are legitimate earlier reference activities too.
        for ref in list(self.current.values()):
            self._reference(ref['row'],ref['timeline'],ref['parts'])
        result={}
        for aid,target in self.current.items():
            if not target['row']['is_indoor'] and source(target['row']):
                for section in target['bundle']['sections']:
                    if section['id'] not in target['paths'] or section['id'] in target['matched']:continue
                    earlier=[[p for p in part if p['t']<=section['start_seconds']] for part in target['parts']]
                    pair=route_pair(target,target['row'],target['timeline'],[p for p in earlier if len(p)>1],section)
                    if pair is not None and pair['record']['end_seconds']<=section['start_seconds']:
                        target['matched'][section['id']]=pair
            b=target['bundle']
            b['power_references']=[dict(p,matching_activity_count=target['counts'][sid]) for sid,p in target['best'].items()]
            b['route_comparisons']=list(target['matched'].values())
            if b['sections']:result[aid]=b
        self.finished=result
        return result


def from_spark(spark,rows,targets,training=False):
    """One ordered, bounded canonical Silver query. GPS stays in this adapter."""
    targets=[r for r in targets if r['sport']=='cycling']
    if not targets:return {}
    if len(targets)>32:raise ValueError('Too many cycling section targets')
    by_id={int(r['activity_id']):r for r in rows if r['sport']=='cycling'}
    if len(by_id)>600:raise ValueError('Too many historical cycling activities')
    ids=','.join(str(i) for i in by_id)
    target_ids=','.join(str(int(r['activity_id'])) for r in targets)
    engine=CyclingHistory(targets,training=training)
    points=spark.sql(f"""SELECT activity_id,CAST(point_ts AS DOUBLE) AS epoch_s,
          watts,heartrate,cadence,moving,speed_ms,distance_m,ele_m,lat,lon
        FROM tc.silver.trackpoints
        WHERE activity_id IN ({ids}) AND NOT is_duplicate_activity
        ORDER BY CASE WHEN activity_id IN ({target_ids}) THEN 0 ELSE 1 END,
                 activity_id,point_ts,point_idx""").toLocalIterator()
    for aid,group in groupby(points,key=lambda p:int(p['activity_id'])):
        row=by_id[aid]
        epoch=float(row['cycling_start_epoch_s'])
        records=({'t':p['epoch_s']-epoch,**{k:v for k,v in p.asDict().items() if k not in ('activity_id','epoch_s')}}
                 for p in group if p['epoch_s'] is not None)
        engine.add(row,records)
    return engine.finish()
