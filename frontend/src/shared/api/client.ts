export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, statusText: string, detail: string) {
    super(detail ? `${status} ${statusText}: ${detail}` : `${status} ${statusText}`);
    this.name = 'ApiError';
    this.status = status;
  }
}

const parseErrorDetail = (raw: string): string => {
  if (!raw) return '';
  try {
    const parsed: unknown = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && 'detail' in parsed) {
      const detail = (parsed as { detail: unknown }).detail;
      if (typeof detail === 'string') return detail;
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
  } catch {
    // Non-JSON errors are already suitable for display.
  }
  return raw;
};

export const request = async <T>(url: string, init?: RequestInit): Promise<T> => {
  const response = await fetch(url, {
    ...init,
    headers: {
      accept: 'application/json',
      ...(init?.body ? { 'content-type': 'application/json' } : {}),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    throw new ApiError(
      response.status,
      response.statusText,
      parseErrorDetail(await response.text().catch(() => '')),
    );
  }
  return (await response.json()) as T;
};

export const getJson = <T>(url: string): Promise<T> => request<T>(url);
export const getNoStoreJson = <T>(url: string): Promise<T> => request<T>(url, { cache: 'no-store' });
export const postJson = <T>(url: string, payload: unknown = {}): Promise<T> =>
  request<T>(url, { method: 'POST', body: JSON.stringify(payload) });
export const putJson = <T>(url: string, payload: unknown): Promise<T> =>
  request<T>(url, { method: 'PUT', body: JSON.stringify(payload) });
export const patchJson = <T>(url: string, payload: unknown): Promise<T> =>
  request<T>(url, { method: 'PATCH', body: JSON.stringify(payload) });
export const deleteJson = <T>(url: string): Promise<T> => request<T>(url, { method: 'DELETE' });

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
