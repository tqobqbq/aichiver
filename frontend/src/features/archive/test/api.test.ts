import { afterEach, describe, expect, it, vi } from 'vitest';
import { captureApi } from '@/shared/api/capture';
import { replayRenderHref } from '@/shared/api/wire';

afterEach(() => vi.restoreAllMocks());

describe('archive API', () => {
  it('preserves the raw URL in replay links', () => {
    expect(replayRenderHref(42, 'https://example.com/a?x=1')).toBe(
      '/render/42/https://example.com/a?x=1',
    );
  });

  it('keeps capture IDs as strings', async () => {
    const captureId = '9007199254740993';
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ id: captureId }), { status: 200 }),
    );

    const detail = await captureApi.detail('get', captureId);

    expect(detail.id).toBe(captureId);
    expect(fetchMock.mock.calls[0][0]).toBe(`/api/captures/get/${captureId}`);
  });
});
