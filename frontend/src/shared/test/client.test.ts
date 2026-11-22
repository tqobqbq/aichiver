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

  it('formats 422 locations and messages without echoing sensitive input or context', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ detail: [
      { loc: ['body', 'policy', 'profiles', 0, 'timeout'], msg: 'Value error, Must be positive', input: 'secret-token', ctx: { error: 'private-context' } },
      { loc: ['query', 'limit'], msg: 'Must be an integer', input: 'private-query' },
      { loc: ['path', 'package_id'], msg: 'Must be non-negative' },
      { loc: ['body'], msg: 'Value error, Invalid configuration' },
      { loc: ['body', { toString: null }, 'name'], msg: 'Must be text', input: 'never echo this' },
    ] }), { status: 422, statusText: 'Unprocessable Entity' }));

    await expect(getJson('/api/example')).rejects.toMatchObject({
      status: 422,
      message: '422 Unprocessable Entity: policy.profiles.0.timeout: Must be positive; limit: Must be an integer; package_id: Must be non-negative; Invalid configuration; name: Must be text',
    });
  });

  it('does not expose invalid validation issue payloads as a fallback', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ detail: [
      null, { input: 'secret-token', ctx: { error: 'private-context' } },
    ] }), { status: 422, statusText: 'Unprocessable Entity' }));

    await expect(getJson('/api/example')).rejects.toThrow('Request validation failed.');
  });

  it('preserves a non-2xx saved capture receipt without treating it as HTTP success', async () => {
    const receipt = { request_id: 42, url: 'https://example.com/', status: 'failed', error: 'network_error' };
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(receipt), { status: 502, statusText: 'Bad Gateway' }));
    await expect(postJson('/api/archive/captures', { url: receipt.url })).rejects.toMatchObject({
      name: 'ApiError', status: 502, body: receipt,
    });
  });

  it('keeps non-JSON failures readable without manufacturing a response body', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('upstream offline', { status: 503, statusText: 'Unavailable' }));
    await expect(getJson('/api/example')).rejects.toMatchObject({ status: 503, message: '503 Unavailable: upstream offline', body: undefined });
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
