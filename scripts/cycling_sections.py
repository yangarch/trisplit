"""Current-ride power/HR and climb evidence, including indoor rides.

No network, GPS output, model calls or inferred workout targets. All windows
use elapsed seconds and integrate only sample intervals of at most five seconds.
"""
from __future__ import annotations

from bisect import bisect_right
from array import array
from datetime import date
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.pacing_review import number as pacing_number, prefix

VERSION = 1
PEAK_DURATIONS = (15, 30, 60, 180, 300, 1200)
MAX_GAP_S = 5
MIN_POWER_COVERAGE = .98
MIN_HR_COVERAGE = .9
EFFORT_SMOOTHING_S = 5
EFFORT_RATIO = 1.05
EFFORT_MIN_CLASSIFIED_S = 15
MAX_EFFORTS = 24
SUSTAINED_BIN_S = 30
SUSTAINED_RATIO = .8
SUSTAINED_MIN_S = 180
HILL_BIN_S = 30
HILL_MIN_S = 120
HILL_MIN_DISTANCE_M = 300
HILL_MIN_GAIN_M = 20
HILL_MIN_GRADE_PCT = 2


def number(value):
    return None if isinstance(value, bool) else pacing_number(value)


def positive(value, zero=False):
    n = number(value)
    return n if n is not None and (n >= 0 if zero else n > 0) else None


class Timeline:
    """Piecewise constant sensor values; linear distance/elevation within gaps.

    Prefix integrals retain fractional seconds. Duplicate timestamps invalidate
    that sample rather than choosing a conflicting sensor value. No last-sample
    extrapolation or interpolation across recording pauses is performed.
    """
    def __init__(self, meta, points):
        self.indoor = meta.get('is_indoor') is True
        self.power_provenance = ('estimated' if meta.get('device_watts') is False
                                 else 'recorded' if meta.get('device_watts') is True else 'unknown')
        self.points = {}
        invalid = duplicates = count = 0
        for point in points:
            count += 1
            if count > 1_000_000:
                raise ValueError('Too many cycling samples')
            t = number(point.get('t'))
            if t is None or not 0 <= t <= 172800:
                invalid += 1
                continue
            if t in self.points:
                duplicates += 1
                self.points[t] = {}
            else:
                self.points[t] = point
        elapsed = number(meta.get('elapsed_time'))
        if meta.get('elapsed_time') is not None and (elapsed is None or not 0 < elapsed <= 172800):
            raise ValueError('Elapsed time must be positive and at most 48 hours')
        self.span = elapsed if elapsed is not None else max(self.points, default=0)
        self.outside = sum(t > self.span for t in self.points)
        self.points = {t:p for t,p in self.points.items() if t <= self.span}
        self.times = sorted({0.0, self.span, *self.points})
        keys = ('power_s', 'power_ws', 'hr_s', 'hr_sum', 'cadence_s', 'cadence_sum',
                'moving_s', 'motion_known_s', 'stopped_s', 'geo_s')
        self.rates = {key:[] for key in keys}
        areas = {key:[] for key in keys}
        for a,b in zip(self.times, self.times[1:]):
            dt, p = b-a, self.points.get(a, {})
            rates = dict.fromkeys(keys, 0.0)
            if dt <= MAX_GAP_S and a in self.points and b in self.points:
                w = positive(p.get('watts'), zero=True)
                hr, cadence = positive(p.get('heartrate')), positive(p.get('cadence'), zero=True)
                if w is not None and self.power_provenance != 'estimated':
                    rates.update(power_s=1, power_ws=w)
                if hr is not None:
                    rates.update(hr_s=1, hr_sum=hr)
                if cadence is not None:
                    rates.update(cadence_s=1, cadence_sum=cadence)
                motion = p.get('moving') if isinstance(p.get('moving'), bool) else None
                speed = positive(p.get('speed_ms'), zero=True)
                if motion is None:
                    motion = speed >= .5 if speed is not None else (cadence > 0 if cadence is not None else None)
                if motion is not None:
                    rates.update(motion_known_s=1, moving_s=float(motion), stopped_s=float(not motion))
                if self.geo_pair(a,b) is not None:
                    rates['geo_s'] = 1
            for key in keys:
                self.rates[key].append(rates[key])
                areas[key].append(rates[key]*dt)
        self.sums = {key:prefix(values) for key,values in areas.items()}
        self.quality = {'input_samples':count, 'invalid_time_samples':invalid,
                        'duplicate_timestamps':duplicates, 'samples_after_elapsed':self.outside,
                        'elapsed_s':self.span, 'last_sample_s':max(self.points, default=None),
                        'power_provenance':self.power_provenance}

    def geo_pair(self, a, b):
        left, right = self.points.get(a, {}), self.points.get(b, {})
        d0, d1 = positive(left.get('distance_m'), zero=True), positive(right.get('distance_m'), zero=True)
        z0, z1 = number(left.get('ele_m')), number(right.get('ele_m'))
        if (b-a > MAX_GAP_S or d0 is None or d1 is None or d1 < d0
                or z0 is None or z1 is None):
            return None
        return d0,d1,z0,z1

    def integral(self, key, t):
        t = min(self.span, max(0, t))
        if t >= self.span:
            return self.sums[key][-1]
        i = bisect_right(self.times, t)-1
        return self.sums[key][i] + self.rates[key][i]*(t-self.times[i])

    def total(self, key, start, end):
        return self.integral(key,end)-self.integral(key,start)

    def geometry_at(self, t):
        p = self.points.get(t)
        if p is not None:
            d,z = positive(p.get('distance_m'), zero=True), number(p.get('ele_m'))
            return (d,z) if d is not None and z is not None else None
        i = bisect_right(self.times,t)-1
        if i < 0 or i >= len(self.times)-1:
            return None
        a,b = self.times[i:i+2]
        pair = self.geo_pair(a,b)
        if pair is None:
            return None
        d0,d1,z0,z1 = pair
        f = (t-a)/(b-a)
        return d0+(d1-d0)*f, z0+(z1-z0)*f

    def power_eligible(self, start, end):
        duration = end-start
        if duration <= 0 or self.total('power_s',start,end) < duration*MIN_POWER_COVERAGE-1e-8:
            return False
        return self.indoor or (self.total('stopped_s',start,end) < 1e-8
                               and self.total('moving_s',start,end) >= duration*.95-1e-8)

    def window(self, start, end):
        duration = end-start
        if not 0 <= start < end <= self.span:
            raise ValueError('Window must be inside the activity')
        def mean(sum_key, duration_key, minimum):
            seconds = self.total(duration_key,start,end)
            return self.total(sum_key,start,end)/seconds if seconds >= duration*minimum-1e-8 and seconds > 0 else None
        return {'start_s':start, 'end_s':end, 'duration_s':duration,
                'average_watts':mean('power_ws','power_s',MIN_POWER_COVERAGE),
                'power_coverage':self.total('power_s',start,end)/duration,
                'recorded_work_kj':(self.total('power_ws',start,end)/1000
                                    if self.total('power_s',start,end)>0 else None),
                'average_heartrate':mean('hr_sum','hr_s',MIN_HR_COVERAGE),
                'heartrate_coverage':self.total('hr_s',start,end)/duration,
                'average_cadence':mean('cadence_sum','cadence_s',MIN_HR_COVERAGE),
                'cadence_coverage':self.total('cadence_s',start,end)/duration,
                'moving_fraction':self.total('moving_s',start,end)/duration,
                'motion_known_fraction':self.total('motion_known_s',start,end)/duration,
                'stopped_s':self.total('stopped_s',start,end)}

    def hr_edges(self, start, end):
        width = min(30, (end-start)/2)
        first, last = self.window(start,start+width), self.window(end-width,end)
        a,b = first['average_heartrate'], last['average_heartrate']
        return {'first':{'start_s':start, 'end_s':start+width,
                         'average_heartrate':a, 'coverage':first['heartrate_coverage']},
                'last':{'start_s':end-width, 'end_s':end,
                        'average_heartrate':b, 'coverage':last['heartrate_coverage']},
                'last_minus_first_bpm':b-a if a is not None and b is not None else None}


def peak_windows(timeline, durations=PEAK_DURATIONS):
    result = []
    if timeline.total('power_s',0,timeline.span)==0:
        return result
    grid=None
    for duration in durations:
        if duration > timeline.span:
            continue
        best = None
        if float(duration).is_integer():
            if not hasattr(timeline,'_peak_grid'):
                timeline._peak_grid={key:array('d',(timeline.integral(key,t) for t in range(math.floor(timeline.span)+1)))
                                     for key in ('power_s','power_ws','moving_s','stopped_s')}
            grid=timeline._peak_grid
            width=int(duration)
            for start in range(math.floor(timeline.span)-width+1):
                end=start+width
                seconds=grid['power_s'][end]-grid['power_s'][start]
                if seconds<duration*MIN_POWER_COVERAGE-1e-8:continue
                if not timeline.indoor and (grid['stopped_s'][end]-grid['stopped_s'][start]>=1e-8
                    or grid['moving_s'][end]-grid['moving_s'][start]<duration*.95-1e-8):continue
                watts=(grid['power_ws'][end]-grid['power_ws'][start])/seconds
                if best is None or watts>best[0]+1e-9:best=watts,start,end
            starts=()
        else:
            starts=range(math.floor(timeline.span-duration)+1)
        # A fractional final window is considered in addition to the one-second grid.
        for start in (*starts, timeline.span-duration):
            end = start+duration
            if timeline.power_eligible(start,end):
                seconds = timeline.total('power_s',start,end)
                watts = timeline.total('power_ws',start,end)/seconds
                if best is None or watts > best[0]+1e-9:
                    best = watts,start,end
        if best:
            result.append({'id':f'peak-{duration}s', 'kind':'peak_power',
                           **timeline.window(best[1],best[2])})
    return result


def effort_windows(timeline, ftp):
    if ftp is None:
        return [],0
    raw, first = [],None
    for end in range(EFFORT_SMOOTHING_S, math.floor(timeline.span)+2):
        start = end-EFFORT_SMOOTHING_S
        high = (end <= timeline.span and timeline.power_eligible(start,end)
                and timeline.total('power_ws',start,end)/timeline.total('power_s',start,end) >= ftp*EFFORT_RATIO)
        if high and first is None:
            first = end
        if not high and first is not None:
            if end-first >= EFFORT_MIN_CLASSIFIED_S:
                left = max(first-EFFORT_SMOOTHING_S, raw[-1][1] if raw else 0)
                right = end-1
                if timeline.power_eligible(left,right):
                    raw.append((left,right))
            first = None
    rows = []
    for i,(start,end) in enumerate(raw[:MAX_EFFORTS]):
        rows.append({'id':f'effort-{i+1}', 'kind':'above_anchor_candidate',
                     **timeline.window(start,end), 'heart_rate_edges':timeline.hr_edges(start,end)})
    return rows,len(raw)


def lower_power_followups(timeline, efforts, ftp):
    result = []
    if ftp is None:
        return result
    for i,effort in enumerate(efforts):
        start = effort['end_s']
        # Do not inspect beyond a truncated effort list: a hidden next effort
        # could otherwise be called a lower-power followup.
        if i+1 == len(efforts) and len(efforts) == MAX_EFFORTS:
            continue
        end = min(timeline.span,start+120,
                  efforts[i+1]['start_s'] if i+1 < len(efforts) else timeline.span)
        if end-start < 15:
            continue
        row = timeline.window(start,end)
        if row['average_watts'] is not None and row['average_watts'] <= ftp*.7:
            result.append({'id':f'followup-{effort["id"]}', 'after_section_id':effort['id'],
                           'kind':'observed_lower_power', **row,
                           'heart_rate_edges':timeline.hr_edges(start,end)})
    return result


def sustained_blocks(timeline, ftp):
    """The existing coach's 30s / 80%-anchor / 3min block policy, with
    the same elapsed-time, duplicate, gap and stop checks as short efforts.
    These blocks may overlap the separate above-anchor candidates.
    """
    if ftp is None:
        return [],0
    raw,first=[],None
    for start in range(0,math.floor(timeline.span)+SUSTAINED_BIN_S,SUSTAINED_BIN_S):
        end=start+SUSTAINED_BIN_S
        high=(end<=timeline.span and timeline.power_eligible(start,end)
              and timeline.total('power_ws',start,end)/timeline.total('power_s',start,end) >= ftp*SUSTAINED_RATIO)
        if high and first is None:
            first=start
        if not high and first is not None:
            if start-first>=SUSTAINED_MIN_S:
                raw.append((first,start))
            first=None
    return [{'id':f'sustained-{i+1}', 'kind':'sustained_power_candidate',
             **timeline.window(a,b), 'heart_rate_edges':timeline.hr_edges(a,b)}
            for i,(a,b) in enumerate(raw[:MAX_EFFORTS])],len(raw)


def repetitions(efforts):
    groups, group = [],[]
    def save():
        if len(group) >= 3:
            groups.append({'section_ids':[e['id'] for e in group],
                           'duration_s':[e['duration_s'] for e in group],
                           'average_watts':[e['average_watts'] for e in group]})
    for effort in efforts:
        compatible = (not group or (.8 <= effort['duration_s']/group[0]['duration_s'] <= 1.25
                                    and effort['start_s']-group[-1]['end_s'] <= 600))
        if not compatible:
            save()
            group = []
        group.append(effort)
    save()
    return groups


def climb_windows(timeline, outdoor, limit=8):
    if not outdoor:
        return [],0
    raw, start = [],None
    for a in range(0, math.floor(timeline.span)+HILL_BIN_S, HILL_BIN_S):
        b = a+HILL_BIN_S
        left = timeline.geometry_at(a) if a < timeline.span else None
        right = timeline.geometry_at(b) if b <= timeline.span else None
        qualifies = False
        if left is not None and right is not None:
            distance, gain = right[0]-left[0],right[1]-left[1]
            qualifies = (distance >= 30 and gain/distance*100 >= HILL_MIN_GRADE_PCT
                         and timeline.total('geo_s',a,b) >= HILL_BIN_S-1e-8
                         and timeline.total('moving_s',a,b) >= HILL_BIN_S-1e-8)
        if qualifies and start is None:
            start = a
        if not qualifies and start is not None:
            end = a
            first,last = timeline.geometry_at(start),timeline.geometry_at(end)
            distance,gain = last[0]-first[0],last[1]-first[1]
            if end-start >= HILL_MIN_S and distance >= HILL_MIN_DISTANCE_M and gain >= HILL_MIN_GAIN_M:
                raw.append((start,end,distance,gain))
            start = None
    rows = [{'id':f'climb-{i+1}', 'kind':'elevation_climb_candidate',
             **timeline.window(start,end), 'distance_m':distance, 'net_gain_m':gain,
             'average_grade_pct':100*gain/distance, 'heart_rate_edges':timeline.hr_edges(start,end)}
            for i,(start,end,distance,gain) in enumerate(raw[:limit] if limit is not None else raw)]
    return rows,len(raw)


def summarize(meta, points, ftp_anchor=None):
    """Coordinates and free-text source fields are deliberately not copied.

    ftp_anchor: caller-selected watts, effective_date (optional ISO date), source
    ('user_log' or 'manual'). The anchor is never inferred from these streams.
    """
    if meta.get('is_indoor') is not None and not isinstance(meta['is_indoor'],bool):
        raise ValueError('is_indoor must be boolean or missing')
    if meta.get('device_watts') is not None and not isinstance(meta['device_watts'],bool):
        raise ValueError('device_watts must be boolean or missing')
    activity_date=meta.get('date')
    if activity_date is not None:
        if not isinstance(activity_date,str) or date.fromisoformat(activity_date).isoformat()!=activity_date:
            raise ValueError('Activity date must be ISO date')
    anchor,ftp = None,None
    if ftp_anchor is not None:
        if not isinstance(ftp_anchor,dict) or set(ftp_anchor)-{'watts','effective_date','source'}:
            raise ValueError('Unexpected FTP anchor fields')
        ftp = positive(ftp_anchor.get('watts'))
        if ftp is None or ftp_anchor.get('source') not in ('user_log','manual'):
            raise ValueError('A positive explicit FTP anchor and source are required')
        effective = ftp_anchor.get('effective_date')
        if effective is not None:
            if not isinstance(effective,str) or date.fromisoformat(effective).isoformat() != effective:
                raise ValueError('FTP effective date must be ISO date')
        usable = effective is None or (activity_date is not None and effective <= activity_date)
        anchor = {'watts':ftp, 'effective_date':effective, 'source':ftp_anchor['source'],
                  'usable_for_classification':usable}
        if not usable:
            ftp = None
    timeline = Timeline(meta,points)
    peaks = peak_windows(timeline)
    efforts,effort_count = effort_windows(timeline,ftp)
    sustained,sustained_count=sustained_blocks(timeline,ftp)
    climbs,climb_count = climb_windows(timeline,meta.get('is_indoor') is False)
    quality = timeline.quality
    if timeline.span > 0:
        quality.update(power_coverage=timeline.total('power_s',0,timeline.span)/timeline.span,
                       heartrate_coverage=timeline.total('hr_s',0,timeline.span)/timeline.span)
    return {'evidence_version':VERSION, 'is_indoor':meta.get('is_indoor'), 'ftp_anchor':anchor,
            'quality':quality, 'peak_power_windows':peaks, 'effort_candidates':efforts,
            'effort_candidate_count':effort_count, 'efforts_truncated':effort_count>len(efforts),
            'sustained_power_blocks':sustained, 'sustained_block_count':sustained_count,
            'sustained_blocks_truncated':sustained_count>len(sustained),
            'lower_power_followups':(lower_power_followups(timeline,efforts,ftp)
                                     +lower_power_followups(timeline,sustained,ftp)),
            'observed_repetition_groups':(repetitions(efforts)+repetitions(sustained)),
            'climb_candidates':climbs, 'climb_candidate_count':climb_count,
            'climbs_truncated':climb_count>len(climbs),
            'policy':{'time_basis':'elapsed_seconds', 'sample_hold_max_s':MAX_GAP_S,
                      'peak_stride_s':1, 'power_min_coverage':MIN_POWER_COVERAGE,
                      'heartrate_min_coverage':MIN_HR_COVERAGE,
                      'effort_trailing_mean_s':EFFORT_SMOOTHING_S, 'effort_ftp_ratio':EFFORT_RATIO,
                      'effort_min_classified_s':EFFORT_MIN_CLASSIFIED_S,
                      'sustained_bin_s':SUSTAINED_BIN_S, 'sustained_ftp_ratio':SUSTAINED_RATIO,
                      'sustained_min_s':SUSTAINED_MIN_S,
                      'followup_max_s':120, 'followup_max_ftp_ratio':.7,
                      'climb_bin_s':HILL_BIN_S, 'climb_min_s':HILL_MIN_S,
                      'climb_min_grade_pct':HILL_MIN_GRADE_PCT,
                      'climb_min_distance_m':HILL_MIN_DISTANCE_M, 'climb_min_gain_m':HILL_MIN_GAIN_M}}
