export type DeliveryState = 'sent' | 'failed' | 'unknown';
export type DeliveryCause = 'timeout' | 'network_error' | 'rate_limited' | 'http_error' | 'interrupted' | 'unclassified';
export interface DeliveryResult {
  state: DeliveryState;
  cause: DeliveryCause | null;
  httpStatus: number | null;
  errorCode: string | null;
  retryAfterSeconds: number | null;
}

// Persist only known codes, never exception messages, webhook URLs or response bodies.
const providerCodes = new Set(['action_prohibited', 'channel_is_archived', 'invalid_payload',
  'invalid_token', 'no_active_hooks', 'no_service', 'no_service_id', 'no_team', 'no_text',
  'posting_to_general_channel_denied', 'team_disabled', 'too_many_attachments',
  'user_not_found', 'channel_not_found', 'rollup_error']);
const networkCodes = new Set(['ENOTFOUND', 'EAI_AGAIN', 'ECONNREFUSED', 'ECONNRESET',
  'ENETUNREACH', 'ETIMEDOUT', 'UND_ERR_CONNECT_TIMEOUT', 'CERT_HAS_EXPIRED',
  'ERR_TLS_CERT_ALTNAME_INVALID', 'UNABLE_TO_VERIFY_LEAF_SIGNATURE', 'DEPTH_ZERO_SELF_SIGNED_CERT']);

export function deliveryException(error: unknown): DeliveryResult {
  const e = error as { name?: unknown; code?: unknown; cause?: { code?: unknown } } | null;
  const code = e?.cause?.code ?? e?.code;
  return { state: 'unknown', cause: e?.name === 'TimeoutError' ? 'timeout'
      : typeof code === 'string' && networkCodes.has(code) ? 'network_error' : 'unclassified',
    httpStatus: null, errorCode: typeof code === 'string' && networkCodes.has(code) ? code : null,
    retryAfterSeconds: null };
}

export async function sendText(url: string, text: string): Promise<DeliveryResult> {
  try {
    const response = await fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: text.slice(0, 1900), content: text.slice(0, 1900) }),
      signal: AbortSignal.timeout(10000), redirect: 'error',
    });
    if (response.ok) return { state: 'sent', cause: null, httpStatus: response.status,
      errorCode: null, retryAfterSeconds: null };
    // A response establishes the HTTP error even if reading its optional body fails.
    let errorCode: string | null = null;
    try {
      const value = (await response.text()).trim();
      if (providerCodes.has(value)) errorCode = value;
    } catch { /* HTTP status is still available. */ }
    const header = response.headers?.get('retry-after') ?? '';
    const seconds = /^\d{1,10}$/.test(header) ? Number(header) : NaN;
    return { state: response.status >= 500 ? 'unknown' : 'failed',
      cause: response.status === 429 ? 'rate_limited' : 'http_error',
      httpStatus: response.status, errorCode,
      retryAfterSeconds: response.status === 429 && Number.isSafeInteger(seconds)
        && seconds <= 2147483647 ? seconds : null };
  } catch (error) { return deliveryException(error); }
}

export function deliveryGuidance(result: Pick<DeliveryResult, 'cause' | 'httpStatus' | 'errorCode'>) {
  let summary = '상세 오류 정보가 남아 있지 않습니다.';
  let action = '전송 시각의 서비스 로그와 연결 설정을 확인하세요.';
  if (result.cause === 'timeout') {
    summary = '10초 안에 전송 응답을 받지 못했습니다.';
    action = '네트워크 연결과 수신 서비스 상태를 확인하세요. 이 기록만으로 지연의 근본 원인은 확정할 수 없습니다.';
  } else if (result.cause === 'network_error') {
    summary = result.errorCode ? `연결 오류 ${result.errorCode}가 관측됐습니다.` : '전송 요청 중 연결 예외가 발생했습니다.';
    action = result.errorCode?.includes('CERT') || result.errorCode?.includes('VERIFY')
      ? '수신 주소의 인증서와 서버 시간을 확인하세요.'
      : result.errorCode === 'ENOTFOUND' || result.errorCode === 'EAI_AGAIN'
        ? '서버의 DNS 조회와 수신 주소 설정을 확인하세요.'
        : '서버의 외부 연결, 수신 주소와 수신 서비스 상태를 확인하세요.';
  } else if (result.cause === 'interrupted') {
    summary = '전송 처리 중 프로세스가 중단됐습니다.';
    action = '전송 시각의 재시작·종료 기록을 확인하세요.';
  } else if (result.cause === 'rate_limited') {
    summary = '수신 서비스가 전송 횟수 제한 응답(HTTP 429)을 보냈습니다.';
    action = '안내된 대기시간이 지난 뒤 전송 빈도를 낮춰 재시도하세요.';
  } else if (result.cause === 'http_error') {
    summary = `수신 서비스가 HTTP ${result.httpStatus} 오류를 반환했습니다.`;
    action = result.httpStatus && result.httpStatus >= 500
      ? '수신 서비스 상태를 확인하고 장애가 해소된 뒤 재시도하세요.'
      : '웹훅 설정·접근 권한과 요청 형식을 확인하고 수정하세요.';
  }
  if (['invalid_payload', 'no_text', 'too_many_attachments'].includes(result.errorCode ?? '')) {
    action = '메시지 JSON 형식·본문·첨부 개수를 수정한 뒤 재시도하세요.';
  } else if (['invalid_token', 'no_active_hooks', 'no_service', 'no_service_id'].includes(result.errorCode ?? '')) {
    action = '웹훅 활성 상태와 서버에 설정한 주소를 확인하고 필요한 경우 교체하세요.';
  } else if (['channel_is_archived', 'channel_not_found', 'user_not_found'].includes(result.errorCode ?? '')) {
    action = '발송 대상 채널의 존재·보관 상태와 앱 접근 권한을 수정하세요.';
  } else if (['action_prohibited', 'posting_to_general_channel_denied', 'team_disabled', 'no_team'].includes(result.errorCode ?? '')) {
    action = '워크스페이스와 채널의 사용 상태·관리자 전송 정책을 확인하세요.';
  }
  return { summary, action, deliveryCheck: '실제 채널에서 알림을 확인하고 미전송일 때만 다시 보내세요.' };
}
