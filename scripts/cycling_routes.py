"""Local ordered-path matching. Coordinates never leave this module's caller.

Matches are approximate same-route candidates, not named segments or records.
"""
from bisect import bisect_right
import math

from scripts.cycling_sections import number
from scripts.pacing_review import haversine

END_TOLERANCE_M = 30
PATH_TOLERANCE_M = 40
MEAN_TOLERANCE_M = 20
SPACING_M = 50


def coordinate(p):
    lat,lon=number(p.get('lat')),number(p.get('lon'))
    if lat is None or lon is None or not -90<=lat<=90 or not -180<=lon<=180 or (lat,lon)==(0,0):
        return None
    return lat,lon


def tracks(points):
    """Split pauses, invalid/duplicate points, GPS jumps and recording gaps."""
    by_time={}
    for p in points:
        t=number(p.get('t'))
        if t is not None and t>=0:
            by_time[t]=None if t in by_time else p
    result=[]
    part=[]
    for t,p in sorted(by_time.items()):
        xy=coordinate(p) if p else None
        moving=p.get('moving') if p and isinstance(p.get('moving'),bool) else None
        if moving is None and p:
            speed=number(p.get('speed_ms'))
            moving=speed>=.5 if speed is not None else None
        good=xy is not None and moving is True
        if not good:
            if len(part)>1:result.append(part)
            part=[]
            continue
        if part:
            gap=t-part[-1]['t']
            step=haversine(part[-1]['xy'],xy)
            if gap>5 or step>100:
                if len(part)>1:result.append(part)
                part=[]
        arc=part[-1]['arc']+haversine(part[-1]['xy'],xy) if part else 0
        part.append({'t':t,'xy':xy,'arc':arc})
    if len(part)>1:result.append(part)
    return result


def interpolate(part,key,value):
    i=bisect_right(part,value,key=lambda p:p[key])-1
    if i<0 or value>part[-1][key]:return None
    if value==part[-1][key]:return part[-1]
    a,b=part[i],part[i+1]
    if b[key]==a[key]:return None
    f=(value-a[key])/(b[key]-a[key])
    return {'t':a['t']+f*(b['t']-a['t']), 'arc':a['arc']+f*(b['arc']-a['arc']),
            'xy':tuple(x+f*(y-x) for x,y in zip(a['xy'],b['xy']))}


def route_for_window(parts,start,end):
    for part in parts:
        if part[0]['t']<=start<end<=part[-1]['t']:
            a,b=interpolate(part,'t',start),interpolate(part,'t',end)
            if a is None or b is None:continue
            length=b['arc']-a['arc']
            if not 300<=length<=25000:return None
            n=max(8,math.ceil(length/SPACING_M))
            return {'length_m':length,
                    'anchors':[interpolate(part,'arc',a['arc']+length*i/n)['xy'] for i in range(n+1)]}
    return None


def project(target,a,b):
    scale=math.cos(math.radians(target[0]))
    def xy(p):return ((p[1]-target[1])*111195*scale,(p[0]-target[0])*111195)
    u,v=xy(a),xy(b)
    dx,dy=v[0]-u[0],v[1]-u[1]
    denominator=dx*dx+dy*dy
    f=max(0,min(1,-(u[0]*dx+u[1]*dy)/denominator)) if denominator else 0
    return f,math.hypot(u[0]+f*dx,u[1]+f*dy)


def forward(a,b,c,d):
    scale=math.cos(math.radians(a[0]))
    x,y=(b[1]-a[1])*scale,b[0]-a[0]
    u,v=(d[1]-c[1])*scale,d[0]-c[0]
    norm=math.hypot(x,y)*math.hypot(u,v)
    return norm>0 and (x*u+y*v)/norm>=.5


def match_route(route,parts):
    """Align both endpoints, direction and the full ordered sampled path.

    Return the geometrically closest occurrence; never rank by time or watts.
    Endpoint projections give fractional elapsed times in the reference ride.
    """
    best=None
    anchors=route['anchors']
    length=route['length_m']
    for part in parts:
        starts=[]
        for a,b in zip(part,part[1:]):
            f,error=project(anchors[0],a['xy'],b['xy'])
            if error<=END_TOLERANCE_M:
                arc=a['arc']+f*(b['arc']-a['arc'])
                if not starts or arc-starts[-1][0]>END_TOLERANCE_M*2:
                    starts.append((arc,error))
                elif error<starts[-1][1]:
                    starts[-1]=(arc,error)
        for begin,_ in starts[:256]:
            low=begin+length*.9
            high=begin+length*1.1
            arcs=[p['arc'] for p in part]
            left=max(0,bisect_right(arcs,low)-1)
            right=min(len(part)-1,bisect_right(arcs,high))
            for j in range(left,right):
                a,b=part[j:j+2]
                f,error=project(anchors[-1],a['xy'],b['xy'])
                finish=a['arc']+f*(b['arc']-a['arc'])
                if error>END_TOLERANCE_M or not length*.9<=finish-begin<=length*1.1:continue
                mapped=[interpolate(part,'arc',begin+(finish-begin)*i/(len(anchors)-1)) for i in range(len(anchors))]
                if any(p is None for p in mapped):continue
                points=[p['xy'] for p in mapped]
                if not forward(anchors[0],anchors[1],points[0],points[1]):continue
                if not forward(anchors[-2],anchors[-1],points[-2],points[-1]):continue
                errors=[haversine(a,b) for a,b in zip(anchors,points)]
                mean=sum(errors)/len(errors)
                if max(errors)>PATH_TOLERANCE_M or mean>MEAN_TOLERANCE_M:continue
                candidate={'start_s':mapped[0]['t'],'end_s':mapped[-1]['t'],
                           'matched_distance_m':finish-begin,'max_error_m':max(errors),
                           'mean_error_m':mean,'anchor_count':len(anchors)}
                if best is None or (mean,candidate['start_s'])<(best['mean_error_m'],best['start_s']):best=candidate
    return best
