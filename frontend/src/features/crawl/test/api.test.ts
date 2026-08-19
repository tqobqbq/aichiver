import { afterEach, describe, expect, it, vi } from 'vitest';
import { crawlApi } from '@/features/crawl/api';

afterEach(() => vi.restoreAllMocks());

describe('crawl API', () => {
  it('sends manual capture and schedule-version CAS payloads', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{}', { status: 200 }));

    await crawlApi.capture('https://example.com/', null);
    await crawlApi.updatePlan(17, {
      expected_schedule_version: 4,
      enabled: false,
      interval_seconds: 900,
      run_now: true,
    });

    expect(fetchMock.mock.calls[0][0]).toBe('/api/archive/captures');
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      url: 'https://example.com/',
      method: 'get',
      proxy_url: null,
    });
    expect(fetchMock.mock.calls[1][0]).toBe('/api/crawl-plans/17');
    expect(fetchMock.mock.calls[1][1]?.method).toBe('PATCH');
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toMatchObject({
      expected_schedule_version: 4,
      run_now: true,
    });
  });

  it('encodes opaque cursors and exact capture IDs', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{"items": []}', { status: 200 }));
    const captureId = '9007199254740993';

    await crawlApi.domains('domain/cursor', 25);
    await crawlApi.executions('execution/cursor', 30);
    await crawlApi.executionTrace('post', captureId);

    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/domains?cursor=domain%2Fcursor&limit=25',
      '/api/executions/recent?cursor=execution%2Fcursor&limit=30',
      `/api/executions/trace/post/${captureId}`,
    ]);
  });
});
