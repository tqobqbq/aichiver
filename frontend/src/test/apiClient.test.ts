import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, replayRenderHref } from '../api/client';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('api client', () => {
  it('builds raw Wayback-style replay render hrefs', () => {
    expect(replayRenderHref(42, 'https://example.com/a?x=1')).toBe('/render/42/https://example.com/a?x=1');
  });

  it('sends JSON bodies with content-type on POST', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }),
    );

    await api.captureExecute('https://example.com/', null);

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/archive/captures');
    expect(init?.method).toBe('POST');
    expect(JSON.parse(String(init?.body))).toEqual({
      url: 'https://example.com/',
      method: 'get',
      proxy_url: null,
    });
    expect(new Headers(init?.headers).get('content-type')).toBe('application/json');
  });

  it('surfaces FastAPI error detail in thrown errors', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ detail: 'no eligible frontier URL' }), {
        status: 409,
        statusText: 'Conflict',
        headers: { 'content-type': 'application/json' },
      }),
    );

    const error = await api.frontierRunNext(null).catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(Error);
    expect(error).toMatchObject({ status: 409 });
    expect((error as Error).message).toContain('no eligible frontier URL');
  });

  it('renders structured failure envelopes as concise operator errors', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ detail: { status: 'error', reason: 'capture_not_found', error_kind: 'not_found', next_action: 'fix_request' } }), {
        status: 404,
        statusText: 'Not Found',
        headers: { 'content-type': 'application/json' },
      }),
    );

    const error = await api.captureDetail('get', '99').catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(Error);
    expect((error as Error).message).toContain('capture_not_found (not_found) Next: fix_request');
  });

  it('prefers displayable English messages while preserving the machine reason', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ detail: { status: 'error', message: 'Reload this list.', reason: 'invalid_cursor', error_kind: 'validation_error', next_action: 'fix_request' } }), {
        status: 400,
        statusText: 'Bad Request',
        headers: { 'content-type': 'application/json' },
      }),
    );

    const error = await api.domains('bad-cursor').catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(Error);
    expect((error as Error).message).toContain('Reload this list. [invalid_cursor]');
  });

  it('encodes query and path params', async () => {
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async () =>
        new Response('{"items": []}', { status: 200, headers: { 'content-type': 'application/json' } }),
      );

    await api.tableRows('get_captures', { limit: 50 });
    await api.siteAiJobDiff(7, 'a'.repeat(64), 128, 4096);
    await api.siteAiCandidateFile(7, 'a'.repeat(64), 'nested/a b.bin', 64, 1024);

    expect(fetchMock.mock.calls[0][0]).toBe('/api/tables/get_captures?limit=50');
    expect(fetchMock.mock.calls[1][0]).toBe(`/api/site-ai/jobs/7/candidate/diff?candidate_digest=${'a'.repeat(64)}&offset=128&limit=4096`);
    expect(fetchMock.mock.calls[2][0]).toBe(`/api/site-ai/jobs/7/candidate/files/nested/a%20b.bin?candidate_digest=${'a'.repeat(64)}&offset=64&limit=1024`);
    expect(fetchMock.mock.calls[1][1]?.cache).toBe('no-store');
    expect(fetchMock.mock.calls[2][1]?.cache).toBe('no-store');
  });

  it('preserves Capture IDs beyond the JavaScript safe-integer range', async () => {
    const captureId = '9007199254740993';
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      const payload = url === '/api/archive/captures'
        ? { capture_kind: 'get', capture_id: captureId }
        : url === `/api/captures/get/${captureId}`
          ? { kind: 'get', id: captureId }
          : {};
      return new Response(JSON.stringify(payload), { status: 200, headers: { 'content-type': 'application/json' } });
    });

    const capture = await api.captureExecute('https://example.com/', null);
    const detail = await api.captureDetail('get', capture.capture_id!);
    await api.executionTrace('post', captureId);
    await api.humanLabelHistory('capture_quality', 'get_capture', captureId);
    await api.humanLabel({
      kind: 'capture_quality',
      subject_kind: 'get_capture',
      subject_id: captureId,
      label: 'good',
    });

    expect(capture.capture_id).toBe(captureId);
    expect(detail.id).toBe(captureId);
    expect(fetchMock.mock.calls[1][0]).toBe(`/api/captures/get/${captureId}`);
    expect(fetchMock.mock.calls[2][0]).toBe(`/api/executions/trace/post/${captureId}`);
    expect(fetchMock.mock.calls[3][0]).toBe(
      `/api/human-labels/history?kind=capture_quality&subject_kind=get_capture&subject_id=${captureId}`,
    );
    expect(JSON.parse(String(fetchMock.mock.calls[4][1]?.body)).subject_id).toBe(captureId);
  });

  it('carries opaque cursors for every operator list contract', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      new Response('{"items": []}', { status: 200, headers: { 'content-type': 'application/json' } }),
    );

    await api.domains('domain/cursor', 25);
    await api.executions('execution/cursor', 30);
    await api.topicReviewQueue('topic/cursor', 15);
    await api.topicLabelHistory(7, 'history/cursor');
    await api.siteAiPackages('package/cursor', 'active', 10);

    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/domains?cursor=domain%2Fcursor&limit=25',
      '/api/executions/recent?cursor=execution%2Fcursor&limit=30',
      '/api/topic-review/queue?cursor=topic%2Fcursor&limit=15',
      '/api/topic-review/labels/7/history?cursor=history%2Fcursor',
      '/api/site-ai/packages?cursor=package%2Fcursor&status=active&limit=10',
    ]);
  });

  it('uses only the fresh Site-AI select operation on the wire', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response('{"job_id":9,"state":"generating"}', {
        status: 202,
        headers: { 'content-type': 'application/json' },
      }),
    );

    await api.siteAiStartJob({ apex_domain_id: 7, operation: 'select' });

    expect(fetchMock.mock.calls[0][0]).toBe('/api/site-ai/jobs');
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      apex_domain_id: 7,
      operation: 'select',
    });
  });
});
