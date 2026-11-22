import { afterEach, describe, expect, it, vi } from 'vitest';
import { siteAiApi } from '@/features/site_ai/api';
import { domainsApi } from '@/shared/api/domains';

afterEach(() => vi.restoreAllMocks());

describe('Site-AI API', () => {
  it('removes apex blacklist membership through the shared domain endpoint', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response('{"id":7,"blacklisted":false}', { status: 200 }),
    );

    expect(await domainsApi.unblacklist(7)).toEqual({ id: 7, blacklisted: false });
    expect(fetchMock).toHaveBeenCalledWith('/api/domains/7/blacklist', expect.objectContaining({ method: 'DELETE' }));
    expect(fetchMock.mock.calls[0][1]?.body).toBeUndefined();
  });

  it('deletes an unreferenced package synchronously', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response('{"package_id":7,"deleted":true}', { status: 200 }),
    );
    expect(await siteAiApi.deletePackage(7)).toEqual({ package_id: 7, deleted: true });
    expect(fetchMock).toHaveBeenCalledWith('/api/site-ai/packages/7', expect.objectContaining({ method: 'DELETE' }));
    expect(fetchMock.mock.calls[0][1]?.body).toBeUndefined();
  });

  it('reads policy and sends only changed fields', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{}', { status: 200 }));

    await siteAiApi.authoringPolicy();
    await siteAiApi.updateAuthoringPolicy({ thresholds: [], global_notes_auto: false });

    expect(fetchMock.mock.calls[0][0]).toBe('/api/site-ai/authoring-policy');
    expect(fetchMock.mock.calls[1][1]?.method).toBe('PATCH');
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      thresholds: [], global_notes_auto: false,
    });
  });

  it('encodes candidate commits and file paths', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response(
      JSON.stringify({ type: 'text', encoding: 'utf-8', content: 'π', content_bytes: 2 }),
      { status: 200 },
    ));
    const commitOid = 'a'.repeat(40);

    await siteAiApi.jobDiff(7, commitOid, 128, 4096);
    await siteAiApi.candidateFile(7, commitOid, 'nested/a b.bin', 64, 1024);

    expect(fetchMock.mock.calls[0][0]).toBe(
      `/api/site-ai/jobs/7/candidate/diff?candidate_commit_oid=${commitOid}&offset=128&limit=4096`,
    );
    expect(fetchMock.mock.calls[1][0]).toBe(
      `/api/site-ai/jobs/7/candidate/files/nested/a%20b.bin?candidate_commit_oid=${commitOid}&offset=64&limit=1024`,
    );
  });

  it('uses the fresh select operation and opaque package cursors', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{"job_id": 9}', { status: 200 }));

    await siteAiApi.packages({ cursor: 'package/cursor' });
    await siteAiApi.startJob({ apex_domain_id: 7, operation: 'select' });

    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/site-ai/packages?cursor=package%2Fcursor',
    );
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      apex_domain_id: 7,
      operation: 'select',
    });
  });

  it('reviews notes with job, turn and the displayed revision', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(
      async () => new Response('{}', { status: 200 }),
    );
    await siteAiApi.globalNotesReviews();
    await siteAiApi.approveGlobalNotes(7, 'turn/one', 2);
    await siteAiApi.rejectGlobalNotes(7, 'turn/two', 3);

    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/site-ai/global-notes/reviews',
    );
    expect(fetchMock.mock.calls[1][0]).toBe(
      '/api/site-ai/global-notes/reviews/approve',
    );
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      job_id: 7, turn_id: 'turn/one', expected_revision: 2,
    });
    expect(fetchMock.mock.calls[2][0]).toBe('/api/site-ai/global-notes/reviews/reject');
    expect(JSON.parse(String(fetchMock.mock.calls[2][1]?.body))).toEqual({ job_id: 7, turn_id: 'turn/two', expected_revision: 3 });
  });
});
