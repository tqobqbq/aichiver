export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, statusText: string, detail: string, readonly body?: unknown) {
    super(detail ? `${status} ${statusText}: ${detail}` : `${status} ${statusText}`);
    this.name = 'ApiError';
    this.status = status;
  }
}

const parseErrorDetail = (parsed: unknown, raw: string): string => {
  if (parsed && typeof parsed === 'object' && 'detail' in parsed) {
    const detail = (parsed as { detail: unknown }).detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) {
      return detail.flatMap((issue: { loc?: unknown; msg?: unknown } | null) => {
        if (!issue || typeof issue.msg !== 'string') return [];
        const parts = Array.isArray(issue.loc)
          ? issue.loc.filter((part) => typeof part === 'string' || typeof part === 'number') : [];
        const path = (['body', 'query', 'path'].includes(String(parts[0])) ? parts.slice(1) : parts).join('.');
        const message = issue.msg.replace(/^Value error, /, '');
        return [path ? `${path}: ${message}` : message];
      }).join('; ') || 'Request validation failed.';
    }
    if (detail && typeof detail === 'object') {
      const payload = detail as {
        message?: unknown;
        reason?: unknown;
        error_kind?: unknown;
        next_action?: unknown;
      };
      const message = typeof payload.message === 'string' ? payload.message : '';
      const reason = typeof payload.reason === 'string' ? payload.reason : '';
      const kind = typeof payload.error_kind === 'string' ? payload.error_kind : '';
      const action = typeof payload.next_action === 'string' ? payload.next_action : '';
      if (message || reason || kind) {
        return [
          message || reason || 'Request failed.',
          message && reason && `[${reason}]`,
          kind && `(${kind})`,
          action && `Next: ${action}`,
        ].filter(Boolean).join(' ');
      }
    }
    return JSON.stringify(detail);
  }
  return raw;
};

const request = async <T>(url: string, init?: RequestInit): Promise<T> => {
  const response = await fetch(url, {
    ...init,
    headers: {
      accept: 'application/json',
      ...(init?.body ? { 'content-type': 'application/json' } : {}),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    const raw = await response.text().catch(() => '');
    let body: unknown;
    try {
      body = JSON.parse(raw);
    } catch {
      // Non-JSON errors are already suitable for display.
    }
    throw new ApiError(response.status, response.statusText, parseErrorDetail(body, raw), body);
  }
  return (await response.json()) as T;
};

export const getJson = <T>(url: string, signal?: AbortSignal): Promise<T> => request<T>(url, { signal });
export const postJson = <T>(url: string, payload: unknown = {}): Promise<T> =>
  request<T>(url, { method: 'POST', body: JSON.stringify(payload) });
export const deleteJson = <T>(url: string): Promise<T> => request<T>(url, { method: 'DELETE' });
export const patchJson = <T>(url: string, payload: unknown): Promise<T> =>
  request<T>(url, { method: 'PATCH', body: JSON.stringify(payload) });
export const putJson = <T>(url: string, payload: unknown): Promise<T> =>
  request<T>(url, { method: 'PUT', body: JSON.stringify(payload) });

export const queryString = (
  values: Record<string, string | number | null | undefined>,
): string => {
  const query = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => {
    if (value !== null && value !== undefined && value !== '') query.set(key, String(value));
  });
  const encoded = query.toString();
  return encoded ? `?${encoded}` : '';
};
