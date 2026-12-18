import express from 'express';
import cookieParser from 'cookie-parser';
import { createHmac, timingSafeEqual } from 'crypto';
import { AnalysisWithCommentary, CoachStore } from './store';
import { validateBundle } from './types/workout';
import { swimNoteRoutes, validSwimCatalog } from './swimNoteRoutes';

export interface AppConfig {
  ingestToken: string; adminToken: string; sessionSecret: string;
  secureCookie: boolean; since: string; reportUrl: string;
  swimReviews?: boolean;
  publicCommentary?: boolean;
}
const equal = (a: string, b: string) => !!b && Buffer.byteLength(a) === Buffer.byteLength(b)
  && timingSafeEqual(Buffer.from(a), Buffer.from(b));
const escape = (s: unknown) => String(s ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]!));

export function createApp(store: CoachStore, config: AppConfig): express.Express {
  const app = express();
  app.disable('x-powered-by');
  app.set('trust proxy', 1);
  app.use((_req, res, next) => {
    res.set('Cache-Control', 'no-store');
    res.set('X-Robots-Tag', 'noindex, nofollow, noarchive');
    res.set('X-Content-Type-Options', 'nosniff');
    res.set('Referrer-Policy', 'no-referrer');
    res.set('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'");
    next();
  });
  app.use(express.json({ limit: '8mb' }));
  app.use('/swim-notes', express.urlencoded({ extended: false, limit: '64kb' }));
  app.use(express.urlencoded({ extended: false, limit: '4kb' }));
  app.use(cookieParser(config.sessionSecret));
  app.get('/health', (_req, res) => { res.json({ status: 'ok', service: 'trisplit-coach', schema_version: 1 }); });
  const apiAuth: express.RequestHandler = (req, res, next) => {
    if (!equal(req.headers.authorization ?? '', `Bearer ${config.ingestToken}`)) { res.sendStatus(403); return; }
    next();
  };
  app.post('/api/workouts', apiAuth, (req, res) => {
    try { validateBundle(req.body); } catch { res.status(400).json({ error: 'Invalid workout contract' }); return; }
    const bundle = req.body;
    if (bundle.activity.start_date_local!.slice(0, 10) < config.since) {
      res.status(200).json({ status: 'before_cutover' }); return;
    }
    res.status(200).json({ status: store.enqueue(bundle) });
  });
  app.get('/api/status', apiAuth, (_req, res) => { res.json(store.status()); });
  app.get('/api/deliveries/:id/attempts', apiAuth, (req, res) => {
    const id = Number(req.params.id);
    if (!Number.isSafeInteger(id) || id <= 0) { res.sendStatus(400); return; }
    res.json({ attempts: store.deliveryAttempts(id) });
  });
  app.post('/api/swim-catalog', apiAuth, (req, res) => {
    if (!validSwimCatalog(req.body)) { res.sendStatus(400); return; }
    store.saveSwimCatalog(req.body);
    res.json({ status: 'stored', count: req.body.length });
  });
  app.post('/api/retry/:kind/:id', apiAuth, (req, res) => {
    const id = Number(req.params.id);
    const kind = req.params.kind;
    if (!Number.isSafeInteger(id) || id <= 0 || !['analysis', 'delivery'].includes(kind)
        || (kind === 'delivery' && req.body.confirm_checked !== true)) { res.sendStatus(400); return; }
    const retryAt = kind === 'delivery' ? store.deliveryRetryAt(id) : null;
    if (retryAt && Date.parse(retryAt) > Date.now()) {
      res.status(409).json({ error: 'retry_not_ready', retry_not_before: retryAt }); return;
    }
    res.json({ retried: store.retry(id, kind as 'analysis' | 'delivery') });
  });
  const page = (body: string) => `<!doctype html><html lang="ko"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>Training Companion</title>
    <style>body{font:16px/1.7 system-ui,sans-serif;background:#f4f5f7;color:#202936;margin:0}
    main{max-width:760px;margin:40px auto;padding:0 20px}h1{font-size:26px}article,form{background:white;padding:24px;border-radius:12px;margin:20px 0}
    h2{font-size:18px;margin:0}nav{display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px}
    nav a{display:inline-block;padding:6px 0}nav a[aria-current=page]{font-weight:700}
    .analysis-card{overflow-wrap:anywhere}.analysis-card p:last-child{margin-bottom:0}
    .workout-meta{display:block;margin:6px 0 12px}.model{color:#174967;background:#edf4f9;border-radius:6px;padding:2px 6px;display:inline-block}
    .latest{border-top:3px solid #236387}.pagination{margin:24px 0}.logout{background:none;padding:0;margin:28px 0}
    h3{font-size:16px}.analysis-card footer{margin-top:12px}
    @media(max-width:520px){main{margin:20px auto;padding:0 14px}article,form{padding:16px}}
    small{color:#637080}p{white-space:pre-wrap}a{color:#236387}input,button,textarea{font:inherit;padding:10px;max-width:100%;box-sizing:border-box}
    textarea,input[type=url]{width:100%;display:block;margin:4px 0 12px}article form{margin:6px 0;padding:6px 0}</style><main>${body}</main></html>`;
  const returnTo = (v: unknown) => v === 'report' && config.reportUrl ? 'report' : typeof v === 'string' && /^\/(?:swim-notes(?:\/\d{1,16})?|deliveries|workout-commentary(?:\/\d{1,16})?)$/.test(v) ? v : '/dashboard';
  const login = (next?: unknown) => page(`<h1>Training Companion</h1><p>사이클 · 러닝 · 수영 분석 기록</p><form method="post" action="/login"><label>접속 토큰 <input name="token" type="password" required autocomplete="current-password"></label> <input type="hidden" name="next" value="${returnTo(next)}"><button>로그인</button></form>`);
  app.get('/', (req, res) => {
    if (req.signedCookies.coach_owner === String(store.ownerId)) { res.redirect('/dashboard'); return; }
    res.send(login());
  });
  app.get('/login', (req, res) => {
    if (req.query.next === 'report' && config.reportUrl && req.signedCookies.coach_owner === String(store.ownerId)) {
      res.redirect(config.reportUrl); return;
    }
    res.send(login(req.query.next));
  });
  // No token in URLs, and legacy unsigned athlete_id cookies grant no access.
  app.post('/login', (req, res) => {
    if (!equal(typeof req.body.token === 'string' ? req.body.token : '', config.adminToken)) { res.sendStatus(403); return; }
    res.cookie('coach_owner', String(store.ownerId), {
      signed: true, httpOnly: true, secure: config.secureCookie, sameSite: 'strict', maxAge: 7 * 86400000,
    });
    const next = returnTo(req.body.next);
    res.redirect(next === 'report' ? config.reportUrl : next);
  });
  app.post('/logout', (_req, res) => { res.clearCookie('coach_owner'); res.redirect('/'); });
  const coachNav = (current: 'dashboard' | 'commentary') => {
    const report = config.reportUrl ? `<a href="${escape(config.reportUrl)}">훈련 리포트</a>` : '';
    return `<nav aria-label="운동 대시보드">
      <a href="/dashboard"${current === 'dashboard' ? ' aria-current="page"' : ''}>대시보드</a>
      <a href="/workout-commentary"${current === 'commentary' ? ' aria-current="page"' : ''}>운동 해설</a>
      <a href="/swim-notes">수영 후기</a><a href="/deliveries">알림 상태</a>${report}</nav>`;
  };
  const logout = '<form class="logout" method="post" action="/logout"><button>로그아웃</button></form>';
  const deliveryNames: Record<string, string> = {pending:'전송 대기',sending:'전송 중',sent:'전송 완료',failed:'오류 확인 필요',unknown:'전달 여부 확인 필요',suppressed:'알림 미사용'};
  const names: Record<string, string> = { swimming: '수영', running: '러닝', cycling: '사이클' };
  const modelNames: Record<string, string> = { 'gpt-6.2-sol': 'GPT-6.2 Sol', 'gpt-6.3-astra': 'GPT-6.3 Astra',
    'claude-sonnet-4-6': 'Claude Sonnet 4.6', 'claude-sonnet-5-5': 'Claude Sonnet 5.5' };
  // Only the configured report origin can read the commentary API in a browser.
  // Public commentary is an explicit owner setting; all other reads retain authentication.
  let reportOrigin: string | undefined;
  if (config.reportUrl) reportOrigin = new URL(config.reportUrl).origin;
  app.get('/api/report-commentary/:id', (req, res) => {
    res.vary('Origin');
    if (!reportOrigin || req.get('Origin') !== reportOrigin) { res.sendStatus(403); return; }
    res.set('Access-Control-Allow-Origin', reportOrigin);
    res.set('Access-Control-Allow-Credentials', 'true');
    if (!config.publicCommentary && req.signedCookies.coach_owner !== String(store.ownerId)) { res.sendStatus(401); return; }
    const id = Number(req.params.id);
    if (!Number.isSafeInteger(id) || id <= 0) { res.sendStatus(400); return; }
    const [row] = store.workoutAnalyses({id, limit: 1});
    if (!row?.commentary) { res.sendStatus(404); return; }
    res.json({ text: row.commentary, model: modelNames[row.commentary_model ?? ''] ?? row.commentary_model });
  });
  const card = (a: AnalysisWithCommentary, latest = false, showDelivery = false, publicView = false) => {
    const distance = a.distance === null ? '거리 미기록'
      : a.sport === 'swimming' ? `${Math.round(a.distance)}m` : `${(a.distance / 1000).toFixed(1)}km`;
    const model = a.commentary_model && (modelNames[a.commentary_model] ?? a.commentary_model);
    return `<article class="analysis-card${latest ? ' latest' : ''}">
      <h3>${escape(a.activity_name || names[a.sport])}</h3>
      <small class="workout-meta">${escape(names[a.sport])} · ${escape(a.activity_date?.slice(0, 16).replace('T', ' '))} · ${distance}
        ${model ? ` · <span class="model">${escape(model)}</span>` : ''}</small>
      ${a.commentary ? `<p>${escape(a.commentary)}</p>` : `<p>${escape(a.analysis)}</p>`}
      ${a.commentary && showDelivery ? `<details><summary>기존 분석</summary><p>${escape(a.analysis)}</p></details>` : ''}
      <footer>${showDelivery ? `<small>알림 ${escape(deliveryNames[a.delivery_state ?? ''] ?? '이력 없음')}</small>` : ''}
      ${!publicView && a.sport === 'swimming' ? ` <a href="/swim-notes/${a.activity_id}">수영 후기</a>` : ''}</footer></article>`;
  };
  app.get('/dashboard', (req, res) => {
    if (req.signedCookies.coach_owner !== String(store.ownerId)) { res.redirect('/'); return; }
    const [latest, ...recent] = store.workoutAnalyses({limit: 200});
    res.send(page(`<h1>Training Companion</h1>${coachNav('dashboard')}
      <h2>최근 운동</h2>${latest ? card(latest, true, true) : '<p>아직 분석 기록이 없습니다.</p>'}
      ${recent.length ? `<h2>이전 분석</h2>${recent.map(a => card(a, false, true)).join('')}` : ''}${logout}`));
  });
  app.get(['/workout-commentary', '/workout-commentary/:id'], (req, res) => {
    const signedIn = req.signedCookies.coach_owner === String(store.ownerId);
    if (!signedIn && !config.publicCommentary) {
      res.redirect(`/login?next=${encodeURIComponent(returnTo(req.path))}`); return;
    }
    const publicView = !signedIn;
    const report = config.reportUrl ? `<a href="${escape(config.reportUrl)}">훈련 리포트</a>` : '';
    const nav = publicView ? `<nav><a href="/workout-commentary" aria-current="page">운동 해설</a>
      ${report}<a href="/login">로그인</a></nav>` : coachNav('commentary');
    if (req.params.id) {
      const id = Number(req.params.id);
      if (!Number.isSafeInteger(id) || id <= 0) { res.sendStatus(404); return; }
      const [analysis] = store.workoutAnalyses({id, onlyCommentary: publicView, limit: 1});
      res.status(analysis ? 200 : 404).send(page(`<h1>운동 해설</h1>${nav}
        ${analysis ? card(analysis, true, false, publicView) : '<p>이 운동의 분석은 아직 없습니다.</p>'}${signedIn ? logout : ''}`));
      return;
    }
    const n = Number(req.query.page ?? 1);
    if (!Number.isSafeInteger(n) || n < 1 || n > Math.floor(Number.MAX_SAFE_INTEGER / 20)) {
      res.sendStatus(400); return;
    }
    const rows = store.workoutAnalyses({onlyCommentary: true, limit: 21, offset: (n - 1) * 20});
    const pagination = `<nav class="pagination" aria-label="해설 기록 페이지">
      ${n > 1 ? `<a href="/workout-commentary?page=${n - 1}">이전 페이지</a>` : ''}
      ${rows.length > 20 ? `<a href="/workout-commentary?page=${n + 1}">다음 페이지</a>` : ''}</nav>`;
    res.send(page(`<h1>운동 해설</h1>${nav}
      ${rows.slice(0, 20).map(a => card(a, false, false, publicView)).join('') || '<p>이 페이지에 해설이 없습니다.</p>'}${pagination}${signedIn ? logout : ''}`));
  });
  const deliveryCsrf = createHmac('sha256', config.sessionSecret).update(`deliveries:${store.ownerId}`).digest('hex');
  app.get('/deliveries', (req, res) => {
    if (req.signedCookies.coach_owner !== String(store.ownerId)) { res.redirect('/login?next=/deliveries'); return; }
    const cards = store.deliveryIssues().map(issue => {
      const waiting = !!issue.retry_not_before && Date.parse(issue.retry_not_before) > Date.now();
      return `<article><h2>활동 ${escape(issue.activity_id)} · ${escape(issue.state)}</h2>
        <p>${escape(issue.summary)}</p>
        <small>발생: ${escape(issue.finished_at ?? issue.updated_at)} · HTTP: ${escape(issue.http_status ?? '응답 없음')}
        · 오류 코드: ${escape(issue.error_code ?? issue.cause)}</small>
        <p>${escape(issue.action)}</p><p>${escape(issue.deliveryCheck)}</p>
        ${issue.retry_not_before ? `<p>재시도 가능 시각: ${escape(issue.retry_not_before)}</p>` : ''}
        <form method="post" action="/deliveries/${issue.activity_id}/retry">
          <input type="hidden" name="csrf" value="${deliveryCsrf}">
          <label><input type="checkbox" name="confirm_checked" value="yes" required> 실제 채널을 확인했고 알림이 전송되지 않았습니다.</label>
          <button${waiting ? ' disabled' : ''}>확인 후 다시 보내기</button>
        </form></article>`;
    }).join('');
    res.send(page(`<h1>알림 상태</h1><nav><a href="/dashboard">분석 기록</a></nav>
      <p>오류 원인을 확인하고 조치한 뒤 재전송을 요청하세요. 재전송은 기존 분석 결과를 사용합니다.</p>
      ${req.query.queued === '1' ? '<p>재전송 요청을 접수했습니다. 분석 기록에서 알림 상태를 확인하세요.</p>' : ''}
      ${cards || '<p>현재 확인이 필요한 알림이 없습니다.</p>'}`));
  });
  app.post('/deliveries/:id/retry', (req, res) => {
    if (req.signedCookies.coach_owner !== String(store.ownerId) || !equal(typeof req.body.csrf === 'string' ? req.body.csrf : '', deliveryCsrf)) {
      res.sendStatus(403); return;
    }
    const id = Number(req.params.id);
    if (!Number.isSafeInteger(id) || id <= 0 || req.body.confirm_checked !== 'yes') { res.sendStatus(400); return; }
    const retryAt = store.deliveryRetryAt(id);
    if (retryAt && Date.parse(retryAt) > Date.now()) {
      res.status(409).send(page(`<h1>전송 대기 중</h1><p>${escape(retryAt)} 이후 다시 시도하세요.</p><a href="/deliveries">알림 상태로 돌아가기</a>`)); return;
    }
    if (!store.retry(id, 'delivery')) {
      res.status(409).send(page('<h1>재전송 대상이 없습니다.</h1><a href="/deliveries">알림 상태로 돌아가기</a>')); return;
    }
    res.redirect(303, '/deliveries?queued=1');
  });
  const csrf = createHmac('sha256', config.sessionSecret).update(`swim-notes:${store.ownerId}`).digest('hex');
  app.use('/swim-notes', (req, res, next) => {
    if (req.signedCookies.coach_owner === String(store.ownerId)) { next(); return; }
    if (req.method !== 'GET') { res.sendStatus(403); return; }
    res.redirect(`/login?next=${encodeURIComponent(returnTo(req.originalUrl.split('?')[0]))}`);
  }, swimNoteRoutes(store, page, escape, csrf, config.swimReviews));
  app.use((_err: unknown, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    // Do not echo submitted health data, model requests, or credentials.
    res.status(400).json({ error: 'Request could not be processed' });
  });
  return app;
}
