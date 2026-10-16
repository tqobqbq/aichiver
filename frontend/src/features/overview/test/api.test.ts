import { afterEach, describe, expect, it, vi } from 'vitest';
import { overviewApi } from '@/features/overview/api';

afterEach(() => vi.restoreAllMocks());

describe('operator overview API', () => {
  it('requests a counts recompute only when asked', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{}', { status: 200 }));

    await overviewApi.operator();
    await overviewApi.operator(true);

    expect(fetchMock.mock.calls[0][0]).toBe('/api/overview/operator');
    expect(fetchMock.mock.calls[1][0]).toBe('/api/overview/operator?refresh=true');
  });
});
