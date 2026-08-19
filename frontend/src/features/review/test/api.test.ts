import { afterEach, describe, expect, it, vi } from 'vitest';
import { reviewApi } from '@/features/review/api';

afterEach(() => vi.restoreAllMocks());

describe('review API', () => {
  it('carries opaque cursors and capture IDs without numeric coercion', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{"items": []}', { status: 200 }));
    const captureId = '9007199254740993';

    await reviewApi.topicQueue('topic/cursor', 15);
    await reviewApi.topicHistory(7, 'history/cursor');
    await reviewApi.history('capture_quality', 'get_capture', captureId);
    await reviewApi.label({ subject_kind: 'get_capture', subject_id: captureId, label: 'good' });

    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/topic-review/queue?cursor=topic%2Fcursor&limit=15',
    );
    expect(fetchMock.mock.calls[1][0]).toBe(
      '/api/topic-review/labels/7/history?cursor=history%2Fcursor',
    );
    expect(fetchMock.mock.calls[2][0]).toContain(`subject_id=${captureId}`);
    expect(JSON.parse(String(fetchMock.mock.calls[3][1]?.body)).subject_id).toBe(captureId);
  });
});
