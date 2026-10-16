import { afterEach, describe, expect, it, vi } from 'vitest';
import { reviewApi } from '@/features/review/api';
import type { PageLabelPayload, TermDecisionPayload } from '@/features/review/types';

afterEach(() => vi.restoreAllMocks());

describe('review API', () => {
  it('carries opaque topic-review cursors without coercion', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{"items": []}', { status: 200 }));

    await reviewApi.topicQueue('topic/cursor', 15);
    await reviewApi.topicHistory(7, 'history/cursor');

    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/topic-review/queue?cursor=topic%2Fcursor&limit=15',
    );
    expect(fetchMock.mock.calls[1][0]).toBe(
      '/api/topic-review/labels/7/history?cursor=history%2Fcursor',
    );
  });

  it('uses the WP-11 topic review endpoints and exact decision payloads', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{}', { status: 200 }));
    const pagePayload: PageLabelPayload = {
      url_id: 17,
      observed_capture_id: '123',
      label: 'weak',
    };
    const termPayload: TermDecisionPayload = { decision: 'approve' };

    await reviewApi.topicLabel(pagePayload);
    await reviewApi.termCandidates();
    await reviewApi.termDecision('9007199254740993', termPayload);
    await reviewApi.learningStatus();

    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/topic-review/labels',
      '/api/topic-review/term-candidates',
      '/api/topic-review/term-candidates/9007199254740993/decision',
      '/api/topic-review/status',
    ]);
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual(pagePayload);
    expect(JSON.parse(String(fetchMock.mock.calls[2][1]?.body))).toEqual(termPayload);
  });

  it('posts a manual LLM batch with its opaque continuation cursor', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}', { status: 200 }));
    await reviewApi.llmLabelsBatch('opaque/next');
    expect(fetchMock.mock.calls[0][0]).toBe('/api/topic-review/llm-labels/batch');
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ limit: 25, cursor: 'opaque/next' });
  });
});
