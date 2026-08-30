import { afterEach, describe, expect, it, vi } from 'vitest';
import { siteAiApi } from '@/features/site_ai/api';

afterEach(() => vi.restoreAllMocks());

describe('Site-AI API', () => {
  it('encodes candidate commits, paths, and no-store reads', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{}', { status: 200 }));
    const commitOid = 'a'.repeat(40);

    await siteAiApi.jobDiff(7, commitOid, 128, 4096);
    await siteAiApi.candidateFile(7, commitOid, 'nested/a b.bin', 64, 1024);

    expect(fetchMock.mock.calls[0][0]).toBe(
      `/api/site-ai/jobs/7/candidate/diff?candidate_commit_oid=${commitOid}&offset=128&limit=4096`,
    );
    expect(fetchMock.mock.calls[1][0]).toBe(
      `/api/site-ai/jobs/7/candidate/files/nested/a%20b.bin?candidate_commit_oid=${commitOid}&offset=64&limit=1024`,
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

  it('keeps knowledge inspection and explicit promotion on separate wires', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(
      async () => new Response('{}', { status: 200 }),
    );
    const commitOid = 'opaque-commit-oid';
    const manifestSha256 = 'a'.repeat(64);
    const candidateSha256 = 'b'.repeat(64);

    await siteAiApi.knowledgeProposal(7, 11, commitOid, 3, manifestSha256);
    await siteAiApi.promoteKnowledge(7, {
      apex_domain_id: 11,
      candidate_commit_oid: commitOid,
      review_epoch: 3,
      manifest_sha256: manifestSha256,
      candidate_path: 'topics/example.md',
      candidate_sha256: candidateSha256,
      approved_path: 'shared/example.md',
      reviewed_content: 'Reviewed generic knowledge.',
      expected_approved_sha256: null,
      reviewed_generic_attestation: true,
    });

    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/site-ai/jobs/7/knowledge-proposal'
      + `?apex_domain_id=11&candidate_commit_oid=${commitOid}`
      + `&review_epoch=3&expected_manifest_sha256=${manifestSha256}`,
    );
    expect(fetchMock.mock.calls[0][1]?.cache).toBe('no-store');
    expect(fetchMock.mock.calls[1][0]).toBe(
      '/api/site-ai/jobs/7/knowledge-proposal/promote',
    );
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      apex_domain_id: 11,
      candidate_commit_oid: commitOid,
      review_epoch: 3,
      manifest_sha256: manifestSha256,
      candidate_path: 'topics/example.md',
      candidate_sha256: candidateSha256,
      approved_path: 'shared/example.md',
      reviewed_content: 'Reviewed generic knowledge.',
      expected_approved_sha256: null,
      reviewed_generic_attestation: true,
    });
  });
});
