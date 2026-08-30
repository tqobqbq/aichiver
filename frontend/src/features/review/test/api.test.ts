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
      confidence: 1,
      reason_codes: ['human_review'],
      evidence: [{ code: 'readable_text', excerpt: 'bounded evidence' }],
    };
    const termPayload: TermDecisionPayload = {
      decision: 'approve',
      confidence: 1,
      reason_codes: ['human_review'],
      evidence: [{ code: 'term_candidate_evidence', excerpt: 'bounded evidence' }],
    };

    await reviewApi.topicLabel(pagePayload);
    await reviewApi.termCandidates();
    await reviewApi.termDecision(9, termPayload);
    await reviewApi.learningStatus();

    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/topic-review/labels',
      '/api/topic-review/term-candidates',
      '/api/topic-review/term-candidates/9/decision',
      '/api/topic-review/status',
    ]);
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual(pagePayload);
    expect(JSON.parse(String(fetchMock.mock.calls[2][1]?.body))).toEqual(termPayload);
  });
});
