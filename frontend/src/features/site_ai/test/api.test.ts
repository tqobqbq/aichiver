import { afterEach, describe, expect, it, vi } from 'vitest';
import { siteAiApi } from '@/features/site_ai/api';

afterEach(() => vi.restoreAllMocks());

describe('Site-AI API', () => {
  it('encodes candidate digests, paths, and no-store reads', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{}', { status: 200 }));
    const digest = 'a'.repeat(64);

    await siteAiApi.jobDiff(7, digest, 128, 4096);
    await siteAiApi.candidateFile(7, digest, 'nested/a b.bin', 64, 1024);

    expect(fetchMock.mock.calls[0][0]).toBe(
      `/api/site-ai/jobs/7/candidate/diff?candidate_digest=${digest}&offset=128&limit=4096`,
    );
    expect(fetchMock.mock.calls[1][0]).toBe(
      `/api/site-ai/jobs/7/candidate/files/nested/a%20b.bin?candidate_digest=${digest}&offset=64&limit=1024`,
    );
    expect(fetchMock.mock.calls[0][1]?.cache).toBe('no-store');
    expect(fetchMock.mock.calls[1][1]?.cache).toBe('no-store');
  });

  it('uses the fresh select operation and opaque package cursors', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{"job_id": 9}', { status: 200 }));

    await siteAiApi.packages('package/cursor', 'active', 10);
    await siteAiApi.startJob({ apex_domain_id: 7, operation: 'select' });

    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/site-ai/packages?cursor=package%2Fcursor&status=active&limit=10',
    );
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      apex_domain_id: 7,
      operation: 'select',
    });
  });
});
