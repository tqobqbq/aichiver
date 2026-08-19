import { afterEach, describe, expect, it, vi } from 'vitest';
import { getJson, postJson } from '@/shared/api/client';

afterEach(() => vi.restoreAllMocks());

describe('API transport', () => {
  it('sends JSON request bodies with the content type', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response('{}', { status: 200 }),
    );

    await postJson('/api/example', { value: 7 });

    const [, init] = fetchMock.mock.calls[0];
    expect(init?.method).toBe('POST');
    expect(JSON.parse(String(init?.body))).toEqual({ value: 7 });
    expect(new Headers(init?.headers).get('content-type')).toBe('application/json');
  });

  it('surfaces string and structured FastAPI details', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch');
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'unavailable' }), {
      status: 409,
      statusText: 'Conflict',
    }));
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({
      detail: {
        message: 'Reload this list.',
        reason: 'invalid_cursor',
        error_kind: 'validation_error',
        next_action: 'fix_request',
      },
    }), { status: 400, statusText: 'Bad Request' }));

    await expect(getJson('/api/one')).rejects.toMatchObject({ status: 409 });
    await expect(getJson('/api/two')).rejects.toThrow(
      'Reload this list. [invalid_cursor] (validation_error) Next: fix_request',
    );
  });
});
