export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export async function api<T>(path: string, body?: object, key?: string, signal?: AbortSignal, method?: 'DELETE' | 'PATCH', timeoutMs = 10000): Promise<T> {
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
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json', ...(key ? { 'Idempotency-Key': key } : {}) },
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
