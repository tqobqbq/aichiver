import { afterEach, describe, expect, it, vi } from 'vitest';
import { archiveApi, archiveKeys } from '@/features/archive/api';
import { replayRenderHref } from '@/shared/api/wire';

afterEach(() => vi.restoreAllMocks());

describe('archive API', () => {
  it('preserves the raw URL in replay links', () => {
    expect(replayRenderHref(42, 'https://example.com/a?x=1')).toBe('/render/42/https://example.com/a?x=1');
  });

  it('keeps Capture and Artifact IDs as strings in identity history', async () => {
    const captureId = '9007199254740993';
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
      items: [{ kind: 'get', id: captureId, artifact_id: captureId }],
      has_more: false,
      next_cursor: null,
    }), { status: 200 }));

    const history = await archiveApi.captures({ capture_kind: 'get', url_id: -2147483648 });

    expect(history.items[0].id).toBe(captureId);
    expect(history.items[0]).toHaveProperty('artifact_id', captureId);
    expect(fetchMock.mock.calls[0][0]).toBe('/api/archive/captures?capture_kind=get&url_id=-2147483648');
  });

  it('keys timelines by both capture kind and URL identity, not URL text', () => {
    expect(archiveKeys.captures({ capture_kind: 'get', url_id: 1 })).not.toEqual(archiveKeys.captures({ capture_kind: 'post', url_id: 1 }));
    expect(archiveKeys.captures({ capture_kind: 'post', url_id: 1 })).not.toEqual(archiveKeys.captures({ capture_kind: 'post', url_id: 2 }));
  });
});
