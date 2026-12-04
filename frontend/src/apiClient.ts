export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string) { super(message); }
}

export async function api<T>(path: string, body?: object, key?: string, signal?: AbortSignal, method?: 'DELETE' | 'PATCH', timeoutMs = 10000): Promise<T> {
  const timeout = AbortSignal.timeout(timeoutMs);
  const response = await fetch(`/api/v1${path}`, {
    method: method ?? (body === undefined ? 'GET' : 'POST'),
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json', ...(key ? { 'Idempotency-Key': key } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  });
  const result = response.headers.get('content-type')?.includes('application/json') ? await response.json() : null;
  if (!response.ok) {
    const details = result?.error?.issues ?? result?.detail;
    const issues = Array.isArray(details)
      ? details.map((issue) => `${issue.path ?? issue.loc?.join('.') ?? ''} ${issue.message ?? issue.msg ?? ''}`.trim()).filter(Boolean)
      : [];
    const message = result?.error?.message ?? (typeof result?.detail === 'string' ? result.detail : `请求失败（HTTP ${response.status}）`);
    throw new ApiError([message, ...issues].join('。'), response.status, result?.error?.code);
  }
  if (result === null) throw new Error('服务返回了无效响应。');
  return result as T;
}
