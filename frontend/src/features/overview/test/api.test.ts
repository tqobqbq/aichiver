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

  it('cancels the selected run through the existing operator route', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{"run_id":"run-7","stopped":true}', { status: 200 }));
    expect(await overviewApi.stopRun('run-7')).toEqual({ run_id: 'run-7', stopped: true });
    expect(fetchMock.mock.calls[0][0]).toBe('/api/operator/scripts/run-7/cancel');
    expect(fetchMock.mock.calls[0][1]?.method).toBe('POST');
  });
});
