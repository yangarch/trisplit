#!/usr/bin/env python3
"""
Gold 마트 → HTML 리포트 (인라인 SVG 차트).

`build_report.py` 가 만드는 마크다운은 **AI 상담 입력**용이고,
이 HTML 은 **사람이 브라우저·폰으로 보는** 용도다. 둘 다 같은 마트에서 나온다.

설계:
  · 의존성 0. CDN·JS 없음. LAN 에서 서빙하므로 외부 요청이 실패할 여지를 두지 않는다.
  · 차트는 인라인 SVG (scripts/svg_charts.py). 값을 직접 그려 넣는다 —
    폰에는 hover 가 없어 툴팁만으로는 읽을 수 없다.
  · 라이트/다크 자동 전환 (prefers-color-scheme).
  · 생성 시점에 숫자를 박는다. 별도 앱이 마트를 다시 조회하는 구조가 아니라
    "화면과 숫자가 어긋나는" 종류의 버그가 생기지 않는다.

사용법:
  source lakehouse/env.sh
  lakehouse/.venv/bin/python lakehouse/scripts/build_html.py --out /path/to/index.html
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

LAKEHOUSE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(LAKEHOUSE / "scripts"))
import status_text as stx  # noqa: E402
import svg_charts as sc  # noqa: E402
from review_pacing import from_spark as pacing_from_spark  # noqa: E402
import pacing_review  # noqa: E402
import report_dashboard as dashboard  # noqa: E402

# 컨테이너는 UTC 다. date.today() 를 쓰면 KST 00~09시 실행(아침 운동 업로드 직후)의
# 리포트 날짜가 하루 밀린다 — dbt 쪽 macros/today_kst.sql 과 같은 이유.
TODAY = datetime.now(ZoneInfo("Asia/Seoul")).date()
RECENT_DAYS = 21
SPORT_ICON = {"cycling": "사이클", "swimming": "수영", "running": "러닝"}
# "그 외" 요약용 — Strava type 을 사람이 읽는 말로. 없는 건 원문 그대로.
TYPE_KO = {"Walk": "걷기", "Hike": "하이킹", "Yoga": "요가", "WeightTraining": "웨이트",
           "Workout": "운동", "Elliptical": "일립티컬", "RockClimbing": "클라이밍"}

CSS = """
:root{
  --bg:#fbfbfa; --fg:#1d1d1b; --muted:#6b6b66; --line:#e3e3df; --card:#fff;
  --s0:#c2410c; --s1:#0e7490; --warn:#b45309; --good:#15803d;
  --z1:#94a3b8; --z2:#60a5fa; --z3:#34d399; --z4:#fbbf24; --z5:#fb923c; --z6:#f87171; --z7:#c084fc;
}
@media (prefers-color-scheme:dark){
  :root{ --bg:#16161a; --fg:#ececea; --muted:#9a9a94; --line:#2c2c31; --card:#1e1e23;
         --s0:#fb923c; --s1:#38bdf8; --warn:#fbbf24; --good:#4ade80; }
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
  font:15px/1.6 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Noto Sans KR",sans-serif}
.wrap{max-width:960px;margin:0 auto;padding:20px 16px 64px}
h1{font-size:1.5rem;margin:.2em 0 .1em}
h2{font-size:1.15rem;margin:2.2em 0 .6em;padding-bottom:.3em;border-bottom:1px solid var(--line)}
h3{font-size:1rem;margin:1.6em 0 .4em;color:var(--muted)}
.meta{color:var(--muted);font-size:.85rem;margin-bottom:.4em}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(118px,1fr));gap:10px;margin:18px 0}
.kpi,.card{min-width:0}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.kpi .n{font-size:1.35rem;font-weight:650;letter-spacing:-.02em}
.kpi .l{color:var(--muted);font-size:.85rem;margin-top:2px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin:12px 0;overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:.86rem}
th,td{padding:6px 8px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th:first-child,td:first-child{text-align:left}
th{color:var(--muted);font-weight:600;font-size:.85rem}
tbody tr:last-child td{border-bottom:none}
.note{background:var(--card);border:1px solid var(--line);border-radius:12px;
  padding:10px 14px;margin:14px 0;font-size:.88rem;color:var(--muted)}
.note b{color:var(--fg)}
.chart{width:100%;height:auto;display:block}
.chart .grid{stroke:var(--line);stroke-width:1}
.chart .tick{stroke:var(--muted);stroke-width:1}
.chart .axis{fill:var(--muted);font-size:11px}
.chart .val{fill:var(--muted);font-size:10px}
.chart .legend{fill:var(--fg);font-size:11px}
.chart .line{fill:none;stroke-width:2;stroke-linejoin:round}
.chart .pt{stroke:var(--bg);stroke-width:1}
.line.s0,.pt.s0{stroke:var(--s0)} .pt.s0{fill:var(--s0)} rect.sw.s0{fill:var(--s0)} rect.bar.s0{fill:var(--s0)}
.line.s1,.pt.s1{stroke:var(--s1)} .pt.s1{fill:var(--s1)} rect.sw.s1{fill:var(--s1)} rect.bar.s1{fill:var(--s1)}
.bar.z1{fill:var(--z1)}.bar.z2{fill:var(--z2)}.bar.z3{fill:var(--z3)}.bar.z4{fill:var(--z4)}
.bar.z5{fill:var(--z5)}.bar.z6{fill:var(--z6)}.bar.z7{fill:var(--z7)}
.line.d0,.pt.d0,.slope-lbl.d0{stroke:var(--s0)} .pt.d0{fill:var(--s0)} .slope-lbl.d0{fill:var(--s0);stroke:none}
.line.d1,.pt.d1{stroke:var(--s1)} .pt.d1{fill:var(--s1)} .slope-lbl.d1{fill:var(--s1);stroke:none}
.line.d2,.pt.d2{stroke:var(--z4)} .pt.d2{fill:var(--z4)} .slope-lbl.d2{fill:var(--z4);stroke:none}
.line.d3,.pt.d3{stroke:var(--good)} .pt.d3{fill:var(--good)} .slope-lbl.d3{fill:var(--good);stroke:none}
.line.d4,.pt.d4{stroke:var(--z7)} .pt.d4{fill:var(--z7)} .slope-lbl.d4{fill:var(--z7);stroke:none}
.line.d5,.pt.d5{stroke:var(--muted)} .pt.d5{fill:var(--muted)} .slope-lbl.d5{fill:var(--muted);stroke:none}
.slope-lbl{font-size:10px}
.leader{stroke-width:1;opacity:.5}
.empty{color:var(--muted);font-size:.88rem;margin:8px 0}
@media (max-width:480px){
  .wrap{padding:16px 12px 48px}
  h1{font-size:1.3rem}
  .kpi .n{font-size:1.15rem}
  th,td{padding:5px 6px;font-size:.8rem}
}
nav{display:flex;gap:14px;font-size:.9rem;margin:2px 0 6px}
nav a{color:var(--muted);text-decoration:none;padding-bottom:2px}
nav a.on{color:var(--fg);font-weight:650;border-bottom:2px solid var(--s0)}
.status{font-size:1rem;line-height:1.75;margin:10px 0 4px}
.feed td.nm{text-align:left;max-width:170px;overflow:hidden;text-overflow:ellipsis}
.feed .sym{color:var(--warn)}
.feed tr.today td{font-weight:650}
footer{margin-top:40px;padding-top:14px;border-top:1px solid var(--line);color:var(--muted);font-size:.85rem}
code{background:var(--card);border:1px solid var(--line);border-radius:4px;padding:1px 5px;font-size:.85em}
"""

CSS += """
:root{--cycling:#c2410c;--swimming:#0e7490;--running:#15803d;color-scheme:light dark}
@media(prefers-color-scheme:dark){:root{--cycling:#fb923c;--swimming:#38bdf8;--running:#4ade80}}
body{font-size:16px;font-variant-numeric:tabular-nums}
header{padding-bottom:24px;border-bottom:1px solid var(--line)}
h1{font-size:1.6rem;letter-spacing:-.025em}
nav{gap:8px;flex-wrap:wrap;margin:10px 0}
nav a{display:inline-flex;align-items:center;min-height:44px;padding:6px 12px;border-radius:6px}
nav a.on{color:var(--fg);border-bottom:none;background:var(--card);box-shadow:inset 0 -2px var(--s0)}
a{color:var(--s1);text-underline-offset:4px}
a:hover{text-decoration:underline}a:focus-visible,summary:focus-visible{outline:2px solid var(--s1);outline-offset:4px}
::selection{background:var(--s1);color:var(--bg)}
section{margin-top:36px}section h2{border:0;margin:0 0 6px;font-size:1.25rem}
.section-intro{margin:0 0 20px;font-size:1rem}.muted,.previous,.caption{color:var(--muted)}
.caption{font-size:.875rem;line-height:1.65;max-width:74ch;margin:12px 0}
.comparison{border-top:1px solid var(--line)}
.compare-row{display:grid;grid-template-columns:150px 1fr 1fr;gap:16px;align-items:center;padding:18px 0;border-bottom:1px solid var(--line)}
.compare-row h3{font-size:1rem;color:var(--fg);margin:0;font-weight:500}
.compare-values{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:baseline}
.compare-values strong{font-size:1.2rem;font-weight:650;letter-spacing:-.02em}
.previous{font-size:.875rem}.compare-row p{margin:0;font-size:.9rem}
.legend{display:flex;gap:20px;flex-wrap:wrap;font-size:.875rem;margin:16px 0}
.legend span,.sport-row h3{display:flex;align-items:center;gap:8px}
.swatch{display:inline-block;width:10px;height:10px;border-radius:2px;flex-shrink:0}
.cycling{background:var(--cycling)}.swimming{background:var(--swimming)}.running{background:var(--running)}
.weeks,.activity-days,.activity-day ul,.detail-list{list-style:none;padding:0;margin:0}
.week{display:grid;grid-template-columns:130px 1fr 180px;gap:12px;align-items:center;padding:10px 0;border-bottom:1px solid var(--line);font-size:.875rem}
.week-date{grid-column:1;grid-row:1}.week-total{grid-column:3;grid-row:1;text-align:right}
.week-track{grid-column:2;grid-row:1;display:flex;height:20px;background:var(--line);overflow:hidden;border-radius:3px}
.segment{display:block;height:100%;flex-shrink:0}.week.current{font-weight:650}
.sport-row{display:grid;grid-template-columns:150px 1fr;gap:16px;padding:20px 0;border-bottom:1px solid var(--line)}
.sport-row h3{font-size:1rem;color:var(--fg);margin:0;align-self:start}
.sport-row p{margin:0 0 6px}.sport-current{font-weight:600}
.sport-row .muted{font-size:.9rem}
.activity-day{display:grid;grid-template-columns:150px 1fr;gap:16px;padding:16px 0;border-bottom:1px solid var(--line)}
.activity-day>h3{display:flex;flex-direction:column;gap:4px;font-size:1rem;color:var(--fg);margin:0}
.activity-day>h3 span{font-size:.875rem;font-weight:400}.activity{padding:10px 0}.activity+.activity{border-top:1px solid var(--line)}
.activity h3{font-size:1rem;font-weight:600;color:var(--fg);margin:2px 0 6px;overflow-wrap:anywhere;line-height:1.5}
.activity p{margin:2px 0;font-size:.9rem}.sport-label{font-size:.875rem;color:var(--muted)}
.inline-commentary{margin-top:18px;padding:16px 18px;background:var(--card);border:1px solid var(--line);border-radius:8px}
.inline-commentary h4{font-size:1rem;margin:0 0 8px}
.inline-commentary .commentary-model{font-size:.82rem;color:var(--muted);margin-bottom:12px}
.inline-commentary .commentary-body{font-size:1rem;line-height:1.8;white-space:pre-wrap;overflow-wrap:anywhere;margin:0}
summary{cursor:pointer;padding:12px 0;min-height:44px;font-size:.9rem}
details{border-top:1px solid var(--line);margin-top:16px}details[open] summary{font-weight:600}
.detail-list li{padding:12px 0;border-bottom:1px solid var(--line)}.detail-list b,.detail-list span{display:block}.detail-list span{font-size:.9rem;margin-top:4px}
.data-context{margin-top:40px}.data-context h2{font-size:1rem}.data-context li{margin:10px 0;font-size:.9rem;line-height:1.7}
.sr-only,.skip-link:not(:focus){position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.skip-link:focus{display:block;padding:12px;background:var(--card)}
main.now{max-width:860px}.chart{min-width:600px}.card{scrollbar-color:var(--muted) var(--card)}
@media(max-width:640px){
 .wrap{padding:20px 20px 48px}header{padding-bottom:16px}section{margin-top:32px}
 h1{font-size:1.45rem}.meta{font-size:.8rem}nav{gap:0}nav a{padding:6px 10px}
 .compare-row{grid-template-columns:1fr;gap:5px;padding:16px 0}.compare-row h3{font-size:.875rem;color:var(--muted)}
 .compare-values strong{font-size:1.2rem}.compare-row p{font-size:.875rem}
 .week{grid-template-columns:1fr 1fr;row-gap:7px;padding:12px 0}.week-date{grid-column:1;grid-row:1}.week-total{grid-column:2;grid-row:1}
 .week-track{grid-column:1 / -1;grid-row:2;height:18px}.legend{gap:16px}
 .sport-row{grid-template-columns:1fr;gap:10px}.activity-day{grid-template-columns:1fr;gap:6px}
 .activity-day>h3{flex-direction:row;justify-content:space-between}.activity{padding:12px 0}
 .section-intro .muted{display:block;margin-top:4px}.detail-list span{line-height:1.8}
}
@media(prefers-reduced-motion:no-preference){a{transition:color 150ms ease-out,background-color 150ms ease-out}}

"""

DUR_LABELS = {5:"5초",15:"15초",30:"30초",60:"1분",120:"2분",300:"5분",480:"8분",
              720:"12분",1200:"20분",1800:"30분",3600:"1시간",7200:"2시간",
              10800:"3시간",14400:"4시간"}


def f(v, nd=1, dash="·"):
    return dash if v is None else f"{float(v):,.{nd}f}"


def table(headers: list[str], rows: list[list]) -> str:
    h = "".join(f"<th>{escape(x)}</th>" for x in headers)
    b = "".join(
        "<tr>" + "".join(f"<td>{'' if c is None else escape(str(c))}</td>" for c in r) + "</tr>"
        for r in rows
    )
    return f'<div class="card"><table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table></div>'


def head(title: str, active: str, meta_line: str) -> list[str]:
    """세 페이지 공통 머리말 — viewport · CSS · 제목 · 페이지 전환 링크."""
    # viewport 메타가 없으면 모바일 브라우저가 폭 980px 을 가정하고 축소해 버린다.
    tabs = [("index.html", "흐름", "now"), ("analysis.html", "상세 분석", "analysis"), ("records.html", "기록", "records")]
    nav = "".join(f'<a href="{h}" class="{"on" if k == active else ""}" {"aria-current=page" if k == active else ""}>{t}</a>' for h, t, k in tabs)
    coach_url = os.environ.get("TC_COACH_URL", "")
    if coach_url.startswith(("https://", "http://")):
        nav += f'<a href="{escape(coach_url, quote=True)}">운동 분석</a>'
    commentary_url = dashboard.coach_commentary_url(coach_url)
    if commentary_url:
        nav += f'<a href="{escape(commentary_url, quote=True)}">운동 해설</a>'
    return [
        '<!doctype html><html lang="ko"><head>',
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{escape(title)} {TODAY.isoformat()}</title>",
        f"<style>{CSS}</style>",
        '</head><body><a class="skip-link" href="#content">본문으로 이동</a><div class="wrap"><header>',
        f"<h1>{escape(title)}</h1>",
        f"<nav>{nav}</nav>",
        f'<div class="meta">{meta_line}</div></header><main id="content" class="{active}">',
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(LAKEHOUSE.parent / "reports/index.html"))
    args = ap.parse_args()

    from check_report_copy import require_review
    require_review()
    from spark_session import get_spark
    spark = get_spark("build-html")
    spark.sparkContext.setLogLevel("ERROR")
    q = lambda s: spark.sql(s).collect()  # noqa: E731
    P: list[str] = []
    w = P.append

    meta = q("""SELECT count(*) n, min(start_date_key) d0, max(start_date_key) d1,
                       count_if(is_duplicate) dups FROM tc.silver.activities""")[0]
    ftp = q("SELECT ftp_watts FROM tc.gold.ftp_log WHERE is_current")[0]["ftp_watts"]
    sports = {r["sport"]: r for r in q("SELECT * FROM tc.gold.mart_sport_totals")}

    meta_line = (f'{meta["d0"]} ~ {meta["d1"]} · 활동 {meta["n"]:,}건 '
                 f'(중복 {meta["dups"]}건 제외) · 생성 {TODAY.isoformat()}')
    activities = [r.asDict() for r in q(f"""SELECT a.activity_id, a.start_date_key,
        a.start_ts_utc, a.name, a.sport, a.distance_km, s.elapsed_time, s.moving_time,
        a.is_indoor, a.swim_measurement_status, a.np_computed, a.tss
        FROM tc.gold.mart_activity_feed a
        JOIN tc.silver.activities s ON a.activity_id = s.activity_id
        WHERE a.start_date_key BETWEEN DATE'{(TODAY-timedelta(days=55)).isoformat()}'
            AND DATE'{TODAY.isoformat()}' AND a.sport IN ('cycling','swimming','running')""")]
    fitness = [r.asDict() for r in q(f"""SELECT fitness_date, ctl, atl
        FROM tc.gold.mart_fitness_daily WHERE fitness_date <= DATE'{TODAY.isoformat()}'
        ORDER BY fitness_date DESC LIMIT 1""")]
    knees = q(f"""SELECT ride_date, knee_medial_l FROM tc.gold.mart_symptom_ride
        WHERE knee_medial_l IS NOT NULL AND ride_date <= DATE'{TODAY.isoformat()}'
        ORDER BY ride_date DESC LIMIT 1""")
    latest_activity = max((str(r['start_date_key']) for r in activities), default='없음')
    generated = datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y-%m-%d %H:%M KST')
    P.extend(head('훈련 리포트', 'now', f'갱신 {generated} · 최근 운동 {latest_activity}'))
    w(dashboard.render(activities, fitness, knees[0].asDict() if knees else None, TODAY, os.environ.get('TC_COACH_URL')))
    w('<footer>오늘을 포함한 최근 7일과 직전 7일을 비교합니다. '
      '<a href="analysis.html">상세 분석</a> · <a href="records.html">누적 기록</a></footer>')
    w('</main></div></body></html>')

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    pages = {
        'analysis.html': '\n'.join(build_analysis(q, spark, ftp, meta_line)),
        'records.html': '\n'.join(build_records(q, sports, meta_line)),
        out.name: '\n'.join(P),
    }
    for name, html in pages.items():
        target = out.parent / name
        temporary = target.with_suffix('.html.tmp')
        temporary.write_text(html, encoding='utf-8')
        temporary.replace(target)
        print(f'[✓] HTML: {target} ({len(html)/1024:.0f} KB)')
    spark.stop()
    return 0


def build_analysis(q, spark, ftp, meta_line) -> list[str]:
    """Preserve historical analysis outside the daily overview."""
    P: list[str] = []
    w = P.append
    P.extend(head("상세 분석", "analysis", meta_line))

    # ── 지금 상태 ── 누적(라이프타임)은 매번 볼 숫자가 아니라 기록 페이지로 뺐다.
    status = [r.asDict() for r in q("SELECT * FROM tc.gold.mart_training_status")]
    fit = q("""SELECT fitness_date, ctl, atl FROM tc.gold.mart_fitness_daily
               ORDER BY fitness_date DESC LIMIT 1""")
    w("<h2>최근 4주 요약</h2>")
    w(f'<p class="status">{escape(stx.status_paragraph(status, fit[0].asDict() if fit else None, None, TODAY))}</p>')
    order = {"cycling": 0, "swimming": 1, "running": 2}
    w(table(["종목", "최근 4주", "km", "시간", "직전 4주", "km", "마지막"],
            [[stx.SPORT_KO[r["sport"]], r["n_recent"], f(r["km_recent"]), f(r["h_recent"]),
              r["n_prev"], f(r["km_prev"]),
              (f'{r["days_since"]}일 전' if r["days_since"] else "오늘") if r["last_date"] else "·"]
             for r in sorted(status, key=lambda r: order[r["sport"]])]))

    # ── 최근 운동 ── 업로드 후 웹훅으로 약 10분이면 여기 뜬다 — "들어왔나" 확인용.
    since = TODAY - timedelta(days=RECENT_DAYS - 1)
    feed = q(f"""SELECT * FROM tc.gold.mart_activity_feed
                 WHERE start_date_key >= DATE'{since.isoformat()}'
                 ORDER BY start_date_key DESC, start_ts_utc DESC""")
    main_feed = [r for r in feed if r["sport"] in SPORT_ICON]
    others = [r for r in feed if r["sport"] not in SPORT_ICON]
    w(f"<h2 id='recent-activities'>최근 운동 <span class='meta'>{RECENT_DAYS}일</span></h2>")

    def key_metric(r) -> str:
        if r["sport"] == "cycling":
            bits = []
            if r["intensity_factor"] is not None:
                bits.append(f'IF {r["intensity_factor"]:.2f}')
            if r["tss"] is not None:
                bits.append(f'TSS {r["tss"]:.0f}')
            elif r["riduck_load"] is not None:
                bits.append(f'훈련량 {r["riduck_load"]}')
            return " · ".join(bits)
        if r["sport"] == "swimming":
            return stx.swim_pace_label(r)
        return stx.pace(r["pace_s_per_km"], "km")

    rows_html = []
    for r in main_feed:
        d = r["start_date_key"]
        cls = ' class="today"' if d == TODAY else ""
        sym = ' <span class="sym" title="증상 기록 있음">✎</span>' if r["symptom_rows"] else ""
        cells = [f"{d.month}/{d.day}({stx.weekday(d)})", SPORT_ICON[r["sport"]],
                 f'{escape(r["name"])}{sym}', f(r["distance_km"]),
                 f'{int(r["moving_min"] or 0)}분', escape(key_metric(r))]
        rows_html.append(f"<tr{cls}>" + "".join(
            f'<td class="nm">{c}</td>' if i == 2 else f"<td>{c}</td>" for i, c in enumerate(cells)) + "</tr>")
    if rows_html:
        hdr = "".join(f"<th>{h}</th>" for h in ["날짜", "", "이름", "km", "시간", "지표"])
        w(f'<div class="card feed"><table><thead><tr>{hdr}</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>')
    else:
        w(f'<p class="empty">최근 {RECENT_DAYS}일 사이클·수영·러닝 기록 없음</p>')
    if others:
        by = {}
        for r in others:
            k = TYPE_KO.get(r["type"], r["type"])
            n, km = by.get(k, (0, 0.0))
            by[k] = (n + 1, km + float(r["distance_km"] or 0))
        w('<div class="note">그 외 ' + ", ".join(
            f"{escape(k)} {n}회" + (f" {km:.1f}km" if km else "") for k, (n, km) in sorted(by.items(), key=lambda x: -x[1][0]))
          + ". ✎ = 증상 로그에 기록한 운동.</div>")

    review = q("""SELECT collection_source,device_name,swim_measurement_status,count(*) AS records
      FROM tc.gold.mart_swim_measurement_review
      GROUP BY collection_source,device_name,swim_measurement_status
      ORDER BY collection_source,device_name,swim_measurement_status""")
    if review:
        w('<h2>수영 측정 기준 확인</h2>')
        w('<p class="note">거리와 횟수는 유지합니다. 아래 기록의 페이스는 기준 확인 후 비교합니다.</p>')
        review_rows = []
        for r in review:
            label = '측정값 확인 필요' if r['swim_measurement_status'] == 'invalid' else '측정 기준 확인 필요'
            cells = [r['collection_source'], r['device_name'] or '(미기록)', label, str(r['records'])]
            review_rows.append('<tr>' + ''.join(f'<td>{escape(str(c))}</td>' for c in cells) + '</tr>')
        w('<div class="card"><table><thead><tr><th>수집 경로</th><th>장비</th><th>상태</th><th>기록 수</th></tr></thead><tbody>' + ''.join(review_rows) + '</tbody></table></div>')

    # ── 증상 · 피팅 ── (기록이 있을 때만)
    knee = q("""SELECT ride_date, knee_medial_l, name, setup_since
                FROM tc.gold.mart_symptom_ride
                WHERE knee_medial_l IS NOT NULL ORDER BY ride_date""")
    if knee:
        changes = q("""SELECT effective_date,
                              concat_ws(', ', collect_list(concat(item,
                                  CASE WHEN side IS NOT NULL AND trim(side) NOT IN ('', 'None') THEN concat('(', side, ')') ELSE '' END,
                                  ' ', after))) label
                       FROM tc.gold.fitting_changes
                       WHERE status IN ('적용','원복') AND target IN ('chichi','신발')
                       GROUP BY effective_date ORDER BY effective_date""")
        marks = [(str(r["effective_date"]), str(i + 1)) for i, r in enumerate(changes)]
        w("<h2>무릎 (좌 내측) · 피팅 <span class='meta'>증상 로그 × 피팅 변경</span></h2>")
        w(f'<div class="card">{sc.symptom_timeline([(str(r["ride_date"]), float(r["knee_medial_l"]), r["name"]) for r in knee], marks)}</div>')
        w('<div class="note">점 = 기록한 라이딩의 강도 (0 봤는데 없음 · 4 자세·페이스를 바꿈 · 7 중단). '
          '<b>기록 안 한 라이딩은 점이 없다</b> — 0 과 다르다. 점선 = 피팅 변경 적용일.</div>')

        ep = q("SELECT * FROM tc.gold.mart_fitting_epochs ORDER BY epoch_start NULLS FIRST")
        num_of = {m[0]: m[1] for m in marks}
        w(table(["구간", "변경", "라이딩", "무릎 기록", "평균", "최대", "4+",
                 "고토크 분/h", "클라임 rpm"],
                [[("기준" if r["epoch_start"] is None else f'[{num_of.get(str(r["epoch_start"]), "")}] {r["epoch_start"]}'),
                  (r["changes"] or "—")[:28] + (" ⚠️동시" if (r["n_changes"] or 1) > 1 else ""),
                  r["rides"], r["knee_rides"], f(r["knee_avg"]), r["knee_max"], r["knee_ge4_rides"],
                  f(r["grind_min_per_h_avg"]), f(r["climb_cadence_avg"], 0)] for r in ep]))

        cmp_ = q("""SELECT CASE WHEN knee_medial_l >= 4 THEN '4 이상' ELSE '0~3' END grp,
                           count(*) n, avg(grind_min_per_h) g, avg(climb_cadence) cc,
                           avg(distance_km) km, avg(intensity_factor) iff
                    FROM tc.gold.mart_symptom_ride WHERE knee_medial_l IS NOT NULL
                    GROUP BY 1 ORDER BY 1""")
        w("<h3>무릎 강도별 라이딩 부하</h3>")
        w(table(["무릎 강도", "라이딩", "고토크 분/h", "클라임 rpm", "평균 km", "IF"],
                [[r["grp"], r["n"], f(r["g"]), f(r["cc"], 0), f(r["km"], 0), f(r["iff"], 2)] for r in cmp_]))
        w('<div class="note">고토크 = 케이던스 75rpm 미만이면서 FTP 75% 이상인 시간. '
          '노트의 가설("클라임 고토크에서 자극, 케이던스 90+ 면 괜찮다")을 숫자로 본 것이다. '
          '기록 수가 적어 경향으로만 읽는다 — 판단은 대화에서.</div>')

    # ── 파워 커브 ──
    w("<h2>파워 커브</h2>")
    curve = q("SELECT * FROM tc.gold.mart_power_curve")
    series = {"전 기간": [], "최근 90일": []}
    key = {"all_time": "전 기간", "recent_90d": "최근 90일"}
    for r in curve:
        series[key[r["window_label"]]].append((r["duration_s"], float(r["best_watts"])))
    w(f'<div class="card">{sc.power_curve(series, labels=DUR_LABELS)}</div>')
    w('<div class="note">구간이 활동보다 길면 제외된다 — 10분 라이딩에서 '
      '"20분 최고 파워"가 나오면 그건 전체 평균일 뿐이다. '
      '그래서 <b>긴 구간은 유효 라이딩 수가 적다</b>.</div>')

    # ── FTP 추정 ──
    w("<h2>FTP 추정</h2>")
    est = q("SELECT * FROM tc.gold.mart_ftp_estimate ORDER BY window_label DESC")
    w(table(["범위", "20분 최고", "20분×0.95", "CP 모델", "W′", "ftp-log", "차이(CP)"],
            [[key.get(r["window_label"], r["window_label"]),
              f'{f(r["p20"],0)} W', f'{f(r["ftp_20min_x095"],0)} W',
              f'{f(r["cp_watts"],0)} W', f'{f(r["w_prime_joules"],0)} J',
              f'{r["ftp_log_watts"]} W',
              f'{f(r["diff_cp_vs_log"],0)} W'] for r in est]))
    a = next((r for r in est if r["window_label"] == "all_time"), None)
    if a and a["cp_watts"]:
        w(f'<div class="note"><b>두 방법이 {f(a["method_spread"],0)}W 안에서 일치</b>한다 '
          f'(20분×0.95 {f(a["ftp_20min_x095"],0)}W vs CP {f(a["cp_watts"],0)}W). '
          f'같은 파워 커브에 적용한 계산법의 비교이며 독립 검증은 아니다. '
          f'다만 두 방법 모두 <b>최대 노력 기록이 데이터에 있어야</b> 유효하다 — '
          f'없으면 하한으로 읽어야 한다. 판단 앵커는 <code>ftp-log.md</code>.</div>')

    # ── 존 분포 ──
    w("<h2>파워 존 분포 <span class='meta'>최근 90일</span></h2>")
    zones = q("""SELECT zone, zone_label, sum(seconds)/60.0 minutes,
                        100.0*sum(seconds)/sum(sum(seconds)) OVER () pct
                 FROM tc.gold.mart_power_zones
                 WHERE start_date_key >= date_add(current_date(), -90)
                 GROUP BY zone, zone_label ORDER BY zone""")
    w(f'<div class="card">{sc.zone_bars([(r["zone_label"], float(r["minutes"]), float(r["pct"])) for r in zones])}</div>')
    w(f'<div class="note">앵커 FTP {ftp}W 기준 Coggan 7존. '
      'Z1 에는 코스팅·정지(0W)가 포함된다 — 기성 도구와 같은 관행이다.</div>')

    # ── 지속력 ──
    w("<h2>장거리 분할 출력 <span class='meta'>3시간+ 라이딩, 기록 샘플 4분할 NP</span></h2>")
    dur = q("""SELECT name, start_date_key, distance_km, np_q1, np_q2, np_q3, np_q4,
                      durability_ratio, power_dropout
               FROM tc.gold.mart_ride_durability ORDER BY distance_km DESC LIMIT 6""")
    rides = [(f'{r["name"][:10]}', float(r["distance_km"]),
              [float(r[f"np_q{i}"]) if r[f"np_q{i}"] else None for i in (1, 2, 3, 4)],
              float(r["durability_ratio"])) for r in dur if r["durability_ratio"] is not None]
    w(f'<div class="card">{sc.durability_slopes(rides)}</div>')
    avg = q("SELECT avg(durability_ratio) a, count(durability_ratio) n FROM tc.gold.mart_ride_durability")[0]
    w(f'<div class="note">3시간+ {avg["n"]}건 평균 비율 <b>{f(avg["a"],3)}</b>. '
      '후반/초반의 기록된 NP 비율이다. 경로·경사·정차·주행 목적이 달라질 수 있어 '
      '이 비율만으로 체력 저하나 보급 문제를 확정하지 않는다. NP는 기록된 포인트 기준이며, '
      '비율 미산출 활동은 아래 표에서 확인한다.</div>')
    w(table(["일자", "라이딩", "km", "Q1", "Q2", "Q3", "Q4", "비율"],
            [[str(r["start_date_key"]), r["name"][:22], f(r["distance_km"], 0),
              f(r["np_q1"], 0), f(r["np_q2"], 0), f(r["np_q3"], 0), f(r["np_q4"], 0),
              "파워 끊김" if r["power_dropout"] else f(r["durability_ratio"], 3)] for r in dur]))

    w(pacing_review.html(pacing_from_spark(spark, float(ftp))))

    w('<footer>생성: <code>lakehouse/scripts/build_html.py</code> — '
      'Bronze/Silver/Gold(Iceberg) + dbt 마트 기반. 인라인 SVG, 외부 의존 없음.<br>'
      'AI 상담 입력용 마크다운: <code>reports/latest_overview.md</code></footer>')
    w("</main></div></body></html>")

    return P


def build_records(q, sports: dict, meta_line: str) -> list[str]:
    """기록 페이지 — 이번 달 · 올해 · 전체, 월별 · 연도별. 메인에서 뺀 라이프타임 숫자가 여기 산다."""
    P: list[str] = head("훈련 기록", "records", meta_line)
    w = P.append
    ps = q("SELECT * FROM tc.gold.mart_period_summary")
    this_m, this_y = TODAY.strftime("%Y-%m"), str(TODAY.year)
    pick = lambda t, p, sp: next((r for r in ps if r["period_type"] == t and r["period"] == p and r["sport"] == sp), None)  # noqa: E731
    order = ["cycling", "swimming", "running", "walking", "other"]
    ko = {**stx.SPORT_KO, "walking": "걷기", "other": "기타"}

    w("<h2>이번 달 · 올해 · 전체</h2>")
    rows = []
    for sp in order:
        cells = [ko[sp]]
        any_ = False
        for t, p in (("month", this_m), ("year", this_y), ("all", "all")):
            r = pick(t, p, sp)
            any_ |= bool(r)
            cells += [r["activities"] if r else "·", f(r["distance_km"]) if r else "·"]
        if any_:
            rows.append(cells)
    w(table(["종목", f"{TODAY.month}월 회", "km", f"{TODAY.year} 회", "km", "전체 회", "km"], rows))
    cyc_all = pick("all", "all", "cycling")
    if cyc_all:
        w(f'<div class="note">사이클 전체 {f(cyc_all["distance_km"])} km · {f(cyc_all["moving_h"])} h · '
          f'누적 고도 {f(cyc_all["elev_m"], 0)} m</div>')

    w("<h2>월별 <span class='meta'>최근 12개월 · km (회)</span></h2>")
    months = sorted({r["period"] for r in ps if r["period_type"] == "month"}, reverse=True)[:12]
    cols = [sp for sp in ("cycling", "swimming", "running") if any(r["sport"] == sp for r in ps)]
    mrows = []
    for m in months:
        cells = [m]
        for sp in cols:
            r = pick("month", m, sp)
            cells.append(f'{f(r["distance_km"])} ({r["activities"]})' if r else "·")
        mrows.append(cells)
    w(table(["월"] + [ko[c] for c in cols], mrows))

    w("<h2>연도별</h2>")
    ys = q("""SELECT year,
                     max(CASE WHEN sport='cycling' THEN distance_km END) c,
                     max(CASE WHEN sport='swimming' THEN distance_km END) s
              FROM tc.gold.mart_yearly_summary GROUP BY year ORDER BY year""")
    w(f'<div class="card">{sc.year_bars([(str(r["year"]), float(r["c"] or 0), float(r["s"] or 0)) for r in ys])}</div>')
    years = sorted({r["period"] for r in ps if r["period_type"] == "year"}, reverse=True)
    yrows = []
    for y in years:
        cells = [y]
        for sp in cols:
            r = pick("year", y, sp)
            cells.append(f'{f(r["distance_km"])} ({r["activities"]})' if r else "·")
        cy = pick("year", y, "cycling")
        cells.append(f'{f(cy["moving_h"])} h' if cy else "·")
        yrows.append(cells)
    w(table(["연도"] + [f"{ko[c]} km (회)" for c in cols] + ["사이클 시간"], yrows))

    # ── 종목별 ──
    w("<h2>종목별 누적 <span class='meta'>전체 기간</span></h2>")
    w(table(["종목", "활동", "거리 km", "시간 h", "고도 m"],
            [[ko.get(s, s), sports[s]["activities"], f(sports[s]["distance_km"]),
              f(sports[s]["moving_h"]), f(sports[s]["elev_m"], 0)]
             for s in order if s in sports]))

    # ── 중복 제외 ──
    dups = q("""SELECT d.start_date_key day, d.device_name ddev, d.distance_km dkm,
                       p.device_name pdev, p.distance_km pkm
                FROM tc.silver.activities d
                JOIN tc.silver.activities p ON d.duplicate_of_activity_id = p.activity_id
                WHERE d.is_duplicate ORDER BY d.start_date_key""")
    if dups:
        w("<h2>중복 제외 내역</h2>")
        w('<div class="note">헤드유닛 두 대가 같은 라이딩을 동시에 기록해 둘 다 올라간 건이다. '
          '겹치는 활동을 묶어 <b>가장 오래 기록된 쪽</b>을 남긴다.</div>')
        w(table(["일자", "남김", "버림"],
                [[str(r["day"]), f'{r["pdev"]} {f(r["pkm"])}km', f'{r["ddev"]} {f(r["dkm"])}km']
                 for r in dups]))

    w('<footer>메인(지금)에서 뺀 누적 기록. 생성: <code>scripts/build_html.py</code></footer>')
    w("</main></div></body></html>")
    return P


if __name__ == "__main__":
    raise SystemExit(main())
