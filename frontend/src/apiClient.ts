export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

const preflights = new Map<string, Promise<unknown>>();
const analyses = new Map<string, Promise<unknown>>();
const uncertain = new Map<string, string>();

export async function api<T>(path: string, body?: object, key?: string, signal?: AbortSignal, method?: 'DELETE' | 'PATCH', timeoutMs?: number): Promise<T> {
  // Generation and recovery can wait for several sequential specialist calls.
  // Progress reads and pause commands must stay responsive.
  const executing = body && path.includes('/changes/') && (path.endsWith('/patches/generate')
    || (path.endsWith('/execution/actions') && 'action' in body && body.action !== 'pause'));
  if (executing && timeoutMs === undefined) timeoutMs = 120_000;
  if (path.endsWith('/spec-gaps') && body && 'automatic' in body && body.automatic &&
      'depth' in body && body.depth === 'handoff_ready' && 'semantic' in body && body.semantic === false) {
    const id = JSON.stringify([path, body]);
    const running = preflights.get(id);
    if (running) return running as Promise<T>;
    const task = request<T>(path, body, key, undefined, method, timeoutMs);
    preflights.set(id, task);
    try { return await task; } finally { preflights.delete(id); }
  }
  const professional = path.endsWith('/spec-gaps') && body && 'semantic' in body && body.semantic;
  if (!body || method || !key || !(professional || path.endsWith('/impact'))) {
    return request<T>(path, body, key, signal, method, timeoutMs);
  }
  const signature = JSON.stringify([path, body]);
  const running = analyses.get(signature);
  if (running) return running as Promise<T>;
  const originalKey = uncertain.get(signature) ?? key;
  const lookup = professional && 'kind' in body ? path + '?kind=' + body.kind : path;
  async function reconcile() {
    const result = await request<T & { pending?: boolean }>(lookup, undefined, undefined, signal, undefined, 10000, originalKey);
    return result.pending ? undefined : result;
  }
  async function perform() {
    try {
      if (uncertain.has(signature)) {
        const saved = await reconcile();
        if (saved) return saved;
      }
      return await request<T>(path, body, originalKey, signal, undefined, timeoutMs ?? 45000);
    } catch (cause) {
      if (signal?.aborted || cause instanceof ApiError && cause.status < 500) throw cause;
      const saved = await reconcile().catch(() => undefined);
      if (saved) return saved;
      uncertain.set(signature, originalKey);
      throw new DOMException('检查结果尚未确认。重试时会先核对原请求。', 'TimeoutError');
    }
  }
  const task = perform();
  analyses.set(signature, task);
  try {
    const result = await task;
    uncertain.delete(signature);
    return result;
  } catch (cause) {
    if (cause instanceof ApiError && cause.status < 500) uncertain.delete(signature);
    throw cause;
  } finally {
    analyses.delete(signature);
  }
}

async function request<T>(path: string, body?: object, key?: string, signal?: AbortSignal, method?: 'DELETE' | 'PATCH', timeoutMs = 10000, analysisKey?: string): Promise<T> {
  const timeout = AbortSignal.timeout(timeoutMs);
  const requestSignal = signal ? AbortSignal.any([signal, timeout]) : timeout;
  const payload = body === undefined ? undefined : JSON.stringify(body);
  function requestFailure(error: unknown): never {
    if (requestSignal.aborted) {
      if (requestSignal.reason === timeout.reason) throw new DOMException('请求超时，请重试。', 'TimeoutError');
      throw requestSignal.reason;
    }
    if (error instanceof TypeError) throw new Error('无法连接到服务，请检查网络或本地服务。', { cause: error });
    throw error;
  }

  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      method: method ?? (body === undefined ? 'GET' : 'POST'),
      headers: analysisKey ? { 'X-Analysis-Key': analysisKey } : body === undefined ? undefined : { 'Content-Type': 'application/json', ...(key ? { 'Idempotency-Key': key } : {}) },
      body: payload,
      signal: requestSignal,
    });
  } catch (error) { requestFailure(error); }

  let result = null;
  if (response.headers.get('content-type')?.includes('application/json')) {
    try { result = await response.json(); }
    catch (error) {
      if (requestSignal.aborted || (response.ok && !(error instanceof SyntaxError))) requestFailure(error);
    }
  }
  if (!response.ok) {
    const details = result?.error?.issues ?? result?.detail;
    const issues = Array.isArray(details)
      ? details.map(issue => {
        const location = issue?.path ?? (Array.isArray(issue?.loc) ? issue.loc.join('.') : '');
        return `${location} ${issue?.message ?? issue?.msg ?? ''}`.trim();
      }).filter(Boolean)
      : [];
    const fallback = response.status >= 500 ? `服务处理请求失败（HTTP ${response.status}）` : `请求失败（HTTP ${response.status}）`;
    const message = result?.error?.message ?? (typeof result?.detail === 'string' ? result.detail : fallback);
    throw new ApiError([message, ...issues].join('。'), response.status, result?.error?.code);
  }
  if (result === null) throw new Error('服务返回了无效响应。');
  return result as T;
}
