import { afterEach, describe, expect, it, vi } from 'vitest';
import { dataApi } from '@/features/data/api';

afterEach(() => vi.restoreAllMocks());

describe('data API', () => {
  it('encodes table paths and query options', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response('{"items": []}', { status: 200 }),
    );

    await dataApi.rows('get captures', { limit: 50 });

    expect(fetchMock.mock.calls[0][0]).toBe('/api/tables/get%20captures?limit=50');
  });
});
