"""Seven-day report presentation over already-deduplicated, validated activities.

All sports use elapsed_time for the common volume measure: recorded session time,
including breaks. Active swimming time and pace remain separate measurements.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from html import escape
from urllib.parse import urlsplit, urlunsplit

SPORTS = {'cycling': '사이클', 'swimming': '수영', 'running': '러닝'}


def day(value):
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def period_label(start, end):
    return f'{start.month}/{start.day}–{end.month}/{end.day}'


def duration(seconds):
    if seconds is None:
        return '미기록'
    minutes = round(seconds / 60)
    h, m = divmod(minutes, 60)
    return f'{h}시간 {m}분' if h else f'{m}분'


def volume(rows):
    known = [r['elapsed_time'] for r in rows if r.get('elapsed_time') is not None]
    return {'seconds': sum(known) if known or not rows else None,
            'missing': len(rows) - len(known), 'records': len(rows),
            'days': len({day(r['start_date_key']) for r in rows})}


def distance(rows):
    known = [r['distance_km'] for r in rows if r.get('distance_km') is not None]
    return sum(known) if known or not rows else None


def change(current, previous, *, time=False, unit=''):
    if current is None or previous is None:
        return '측정값이 없어 비교할 수 없음'
    delta = current - previous
    if not delta:
        return '변화 없음'
    amount = duration(abs(delta)) if time else f'{abs(delta):g}{unit}'
    direction = '증가' if delta > 0 else '감소'
    if previous == 0:
        return f'{amount} {direction} · 직전 기록 없음'
    return f'{amount} {direction} ({delta / previous * 100:+.0f}%)'


def summarize(activities, today):
    """Eight disjoint seven-date windows ending today; no future or other sports."""
    first = today - timedelta(days=55)
    rows = [r for r in activities if r['sport'] in SPORTS
            and first <= day(r['start_date_key']) <= today]
    windows = []
    for i in range(8):
        start = first + timedelta(days=i * 7)
        end = start + timedelta(days=6)
        selected = [r for r in rows if start <= day(r['start_date_key']) <= end]
        sport = {s: volume([r for r in selected if r['sport'] == s]) for s in SPORTS}
        windows.append({'start': start, 'end': end, 'rows': selected,
                        'sports': sport, **volume(selected)})
    return {'windows': windows, 'current': windows[-1], 'previous': windows[-2], 'rows': rows}


def partial(v):
    return f' · 시간 미기록 {v["missing"]}건 제외' if v['missing'] else ''


def comparison(data):
    now, prev = data['current'], data['previous']
    rows = []
    current_seconds = None if now['missing'] else now['seconds']
    previous_seconds = None if prev['missing'] else prev['seconds']
    for label, a, b, detail in [
        ('기록 전체시간', duration(now['seconds']) + partial(now), duration(prev['seconds']) + partial(prev),
         change(current_seconds, previous_seconds, time=True)),
        ('운동한 날', f'{now["days"]}일', f'{prev["days"]}일', change(now['days'], prev['days'], unit='일')),
        ('운동 기록', f'{now["records"]}건', f'{prev["records"]}건', change(now['records'], prev['records'], unit='건')),
    ]:
        rows.append(f'<div class="compare-row"><h3>{label}</h3><div class="compare-values">'
                    f'<strong>{a}</strong><span class="previous">직전 {b}</span></div>'
                    f'<p>{detail}</p></div>')
    return ('<section aria-labelledby="comparison-title"><h2 id="comparison-title">최근 7일의 변화</h2>'
            f'<p class="section-intro">{period_label(now["start"], now["end"])}'
            f' <span class="muted">/ 직전 {period_label(prev["start"], prev["end"])}</span></p>'
            '<div class="comparison">' + ''.join(rows) + '</div>'
            '<p class="caption">사이클·수영·러닝 기준. 기록 전체시간은 휴식·정차를 포함합니다. '
            '같은 날 나뉜 파일은 각각 1건, 운동한 날은 1일로 셉니다. 시간은 분 단위로 반올림하며 오늘은 진행 중입니다.</p></section>')


def trend(data):
    maximum = max((w['seconds'] or 0 for w in data['windows']), default=0)
    items = []
    for i, w in enumerate(data['windows']):
        segments = []
        labels = []
        for s, label in SPORTS.items():
            v = w['sports'][s]
            width = (v['seconds'] or 0) / maximum * 100 if maximum else 0
            segments.append(f'<span class="segment {s}" style="width:{width:.4f}%"></span>')
            if v['records']:
                labels.append(f'{label} {duration(v["seconds"])}{partial(v)}')
        cls = ' current' if i == 7 else ''
        items.append(f'<li class="week{cls}"><span class="week-date">{period_label(w["start"], w["end"])}'
                     f'{" · 최근" if i == 7 else ""}</span>'
                     f'<span class="week-total">{duration(w["seconds"])} · {w["days"]}일{partial(w)}</span>'
                     f'<div class="week-track" aria-hidden="true">{"".join(segments)}</div>'
                     f'<span class="sr-only">{" / ".join(labels) or "운동 기록 없음"}</span></li>')
    legend = ''.join(f'<span><i class="swatch {s}" aria-hidden="true"></i>{label}</span>' for s, label in SPORTS.items())
    details = []
    for w in reversed(data['windows']):
        detail = ' / '.join(f'{label} {duration(w["sports"][s]["seconds"])}{partial(w["sports"][s])}'
                            for s, label in SPORTS.items())
        details.append(f'<li><b>{period_label(w["start"], w["end"])}</b><span>{detail}</span></li>')
    return ('<section aria-labelledby="trend-title"><h2 id="trend-title">최근 8주의 흐름</h2>'
            '<p class="section-intro">기록 전체시간과 운동한 날</p>'
            f'<div class="legend">{legend}</div><ol class="weeks">{"".join(items)}</ol>'
            '<details><summary>종목별 시간 수치 보기</summary>'
            f'<ul class="detail-list">{"".join(details)}</ul></details></section>')


def sport_context(data):
    now, prev = data['current'], data['previous']
    items = []
    for s, label in SPORTS.items():
        a = [r for r in now['rows'] if r['sport'] == s]
        b = [r for r in prev['rows'] if r['sport'] == s]
        v, p = now['sports'][s], prev['sports'][s]
        km = distance(a)
        distance_label = '거리 미기록' if km is None else (f'{km * 1000:,.0f}m' if s == 'swimming' else f'{km:,.1f}km')
        current = f'{v["days"]}일 · {v["records"]}건 · {distance_label}' if a else '최근 7일 기록 없음'
        observation = change(v['days'], p['days'], unit='일')
        notes = []
        missing_distance = sum(r.get('distance_km') is None for r in a)
        if missing_distance:
            notes.append(f'거리 미기록 {missing_distance}건은 거리 합계에서 제외했습니다.')
        if a:
            notes.append(f'기록 전체시간 {duration(v["seconds"])}{partial(v)} · 직전 {duration(p["seconds"])}{partial(p)}')
        if s == 'cycling' and a:
            indoor = sum(r.get('is_indoor') is True for r in a)
            outdoor = sum(r.get('is_indoor') is False for r in a)
            notes.append(f'실내 {indoor}건 · 야외 {outdoor}건' + (f' · 환경 미기록 {len(a)-indoor-outdoor}건' if indoor+outdoor<len(a) else ''))
            measured = [r for r in a if r.get('tss') is not None]
            if measured:
                notes.append(f'파워 기반 TSS 합 {sum(r["tss"] for r in measured):.0f} · {len(measured)}/{len(a)}건 산출')
        elif s == 'swimming' and a:
            separated = sum(r.get('swim_measurement_status') == 'rest_separated' for r in a)
            included = sum(r.get('swim_measurement_status') == 'rest_included' for r in a)
            unverified = len(a) - separated - included
            notes.append(f'휴식 분리 {separated}건 · 휴식 포함 {included}건' + (f' · 기준 확인 {unverified}건' if unverified else ''))
            notes.append('페이스 비교 기준: 같은 시간 처리와 강습 여부.')
        elif s == 'running' and not a:
            recent = [r for r in data['rows'] if r['sport'] == s]
            if recent:
                notes.append(f'최근 기록 {max(day(r["start_date_key"]) for r in recent).isoformat()}')
        items.append(f'<article class="sport-row"><h3><i class="swatch {s}" aria-hidden="true"></i>{label}</h3>'
                     f'<div><p class="sport-current">{current}</p><p class="muted">운동한 날: 직전 {p["days"]}일 → {v["days"]}일 · {observation}</p>'
                     + ''.join(f'<p class="caption">{escape(n)}</p>' for n in notes) + '</div></article>')
    return '<section aria-labelledby="sport-title"><h2 id="sport-title">종목별로 보면</h2>' + ''.join(items) + '</section>'


def activity_metric(r):
    if r['sport'] == 'cycling':
        return f'NP {r["np_computed"]:.0f}W' if r.get('np_computed') is not None else '파워 지표 없음'
    if r['sport'] == 'swimming':
        status = r.get('swim_measurement_status')
        if status not in ('rest_separated', 'rest_included'):
            return '페이스 측정 기준 확인 필요'
        if not r.get('distance_km') or r.get('moving_time') is None:
            return '페이스 미기록'
        value = round(r['moving_time'] / (r['distance_km'] * 10))
        m, s = divmod(value, 60)
        if status == 'rest_separated':
            swim_minutes, swim_seconds = divmod(round(r['moving_time']), 60)
            return f'휴식 제외 {swim_minutes}분 {swim_seconds}초 · {m}:{s:02d}/100m'
        return f'{m}:{s:02d}/100m · 휴식 포함'
    if not r.get('distance_km') or r.get('moving_time') is None:
        return '페이스 미기록'
    m, s = divmod(round(r['moving_time'] / r['distance_km']), 60)
    return f'{m}:{s:02d}/km'


def recent_activities(data):
    groups = defaultdict(list)
    for r in sorted(data['current']['rows'], key=lambda r: str(r.get('start_ts_utc') or ''), reverse=True):
        groups[day(r['start_date_key'])].append(r)
    items = []
    for d in sorted(groups, reverse=True):
        rows = []
        for r in groups[d]:
            km = r.get('distance_km')
            distance_text = '거리 미기록' if km is None else (f'{km*1000:,.0f}m' if r['sport']=='swimming' else f'{km:,.1f}km')
            rows.append(f'<li class="activity"><span class="sport-label">{SPORTS[r["sport"]]}</span>'
                        f'<h3>{escape(r.get("name") or "이름 없는 운동")}</h3>'
                        f'<p>{distance_text} · 전체 {duration(r.get("elapsed_time"))}</p>'
                        f'<p class="muted">{activity_metric(r)}</p></li>')
        items.append(f'<li class="activity-day"><h3><time datetime="{d.isoformat()}">{d.month}/{d.day}'
                     f'({"월화수목금토일"[d.weekday()]})</time><span class="muted">{len(groups[d])}건</span></h3>'
                     f'<ul>{"".join(rows)}</ul></li>')
    return ('<section aria-labelledby="recent-title"><h2 id="recent-title">최근 운동</h2>'
            + (f'<ul class="activity-days">{"".join(items)}</ul>' if items else '<p class="empty">최근 7일의 세 종목 기록이 없습니다. 위 8주 흐름에서 이전 기록을 볼 수 있습니다.</p>')
            + '<p><a class="text-link" href="analysis.html#recent-activities">최근 21일 전체 기록 보기</a></p></section>')


def context(data, fitness, knee, today):
    fitness = [r for r in fitness if day(r['fitness_date']) <= today]
    fit = max(fitness, key=lambda r: day(r['fitness_date']), default=None)
    notes = []
    if fit and fit.get('ctl') is not None and fit.get('atl') is not None:
        notes.append(f'훈련부하 자료 {day(fit["fitness_date"]).isoformat()} 기준: CTL {fit["ctl"]:.0f} · ATL {fit["atl"]:.0f}.')
    else:
        notes.append('훈련부하 자료가 없습니다.')
    if knee:
        age = (today - day(knee['ride_date'])).days
        notes.append(f'무릎 증상 연결 기록 {day(knee["ride_date"]).isoformat()} ({age}일 전).')
    else:
        notes.append('운동에 연결된 무릎 증상 기록이 없습니다.')
    recent = data['previous']['rows'] + data['current']['rows']
    unknown = sum(r['sport']=='swimming' and r.get('swim_measurement_status') not in ('rest_separated','rest_included') for r in recent)
    if unknown:
        notes.append(f'최근 14일 수영 {unknown}건은 페이스 측정 기준 확인이 필요합니다. 거리와 횟수에는 포함했습니다.')
    missing = sum(r.get('elapsed_time') is None for r in recent)
    if missing:
        notes.append(f'최근 14일 {missing}건의 전체시간이 없어 시간 변화율을 표시하지 않습니다.')
    return ('<section class="data-context" aria-labelledby="context-title"><h2 id="context-title">자료 기준</h2>'
            '<details><summary>부하·증상·측정 기준 확인</summary><ul>'
            + ''.join(f'<li>{escape(n)}</li>' for n in notes) + '</ul></details></section>')


def coach_commentary_url(coach_url, activity_id=None):
    if not coach_url:
        return None
    parsed = urlsplit(coach_url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password:
        return None
    path = "/workout-commentary"
    if activity_id is not None:
        aid = str(activity_id)
        if not aid.isdecimal():
            return None
        path += "/" + aid
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def inline_commentary(coach_url, activity_id):
    detail = coach_commentary_url(coach_url, activity_id)
    if not detail or activity_id is None:
        return ''
    host = urlsplit(detail)
    api = urlunsplit((host.scheme, host.netloc, f'/api/report-commentary/{activity_id}', '', ''))
    login = urlunsplit((host.scheme, host.netloc, '/login', 'next=report', ''))
    return (
        f'<div class="inline-commentary" data-url="{escape(api, quote=True)}" '
        f'data-login="{escape(login, quote=True)}">'
        '<h4>운동 해설</h4><p class="muted" aria-live="polite" data-status>해설 불러오는 중…</p>'
        '<div data-result hidden><p data-model class="commentary-model"></p><p data-body class="commentary-body"></p></div>'
        f'<noscript><a href="{escape(detail, quote=True)}">운동 해설 보기</a></noscript></div>'
        """<script>
(() => {
  const card = document.querySelector('.inline-commentary');
  const status = card.querySelector('[data-status]');
  function showLogin() {
    status.textContent = '';
    const link = document.createElement('a');
    link.href = card.dataset.login;
    link.textContent = '로그인하고 해설 보기';
    status.append(link);
  }
  fetch(card.dataset.url, {credentials: 'include', cache: 'no-store'})
    .then(async response => {
      if (response.status === 401) { showLogin(); return; }
      if (response.status === 404) {
        status.textContent = '이 운동의 해설을 준비 중입니다.';
        return;
      }
      if (!response.ok) throw new Error('Commentary unavailable');
      const result = await response.json();
      if (typeof result.text !== 'string' || typeof result.model !== 'string') throw new Error('Invalid response');
      card.querySelector('[data-model]').textContent = result.model;
      card.querySelector('[data-body]').textContent = result.text;
      status.hidden = true;
      card.querySelector('[data-result]').hidden = false;
    })
    .catch(() => { status.textContent = '해설을 불러오지 못했습니다. 새로고침해 주세요.'; });
})();
</script>""")
def latest_ride(data, coach_url):
    rides = [row for row in data['rows'] if row['sport'] == 'cycling']
    if not rides:
        return ''
    r = max(rides, key=lambda item: (
        day(item['start_date_key']), str(item.get('start_ts_utc') or ''),
        int(item.get('activity_id') or 0)))
    km = r.get('distance_km')
    distance_text = '거리 미기록' if km is None else (f'{km*1000:,.0f}m' if r['sport']=='swimming' else f'{km:,.1f}km')
    commentary = inline_commentary(coach_url, r.get('activity_id'))
    return ('<section aria-labelledby="latest-title"><h2 id="latest-title">가장 최근 라이딩</h2>'
            '<div class="activity"><span class="sport-label">' + SPORTS[r['sport']] + '</span>'
            f'<h3>{escape(r.get("name") or "이름 없는 운동")}</h3>'
            f'<p>{day(r["start_date_key"]).isoformat()} · {distance_text} · 전체 {duration(r.get("elapsed_time"))}</p>'
            f'<p class="muted">{activity_metric(r)}</p>{commentary}</div></section>')


def render(activities, fitness, knee, today, coach_url=None):
    data = summarize(activities, today)
    return ''.join([latest_ride(data, coach_url), comparison(data), trend(data), sport_context(data),
                    recent_activities(data), context(data, fitness, knee, today)])
