import { getNoStoreJson, postJson, queryString } from '@/shared/api/client';
import type {
  SiteAiDiffPayload,
  SiteAiCandidateFilePayload,
  SiteAiCandidateFilesPayload,
  SiteAiJob,
  SiteAiJobReceipt,
  SiteAiJobsPayload,
  SiteAiKnowledgePromotionReceipt,
  SiteAiKnowledgePromotionRequest,
  SiteAiKnowledgeProposal,
  SiteAiPackagesPayload,
  SiteAiPackageFilePayload,
  SiteAiPackageFilesPayload,
  SiteAiPackageStatus,
  SiteAiPackageSummary,
  SiteAiReviewAction,
  SiteAiStartJobRequest,
} from './types';

export const siteAiKeys = {
  all: ['site-ai'] as const,
  packages: ['site-ai', 'packages'] as const,
  package: (id: number | null) => ['site-ai', 'packages', id] as const,
  packageFiles: (id: number | null, commitOid: string | null) =>
    ['site-ai', 'packages', id, commitOid, 'files'] as const,
  packageFile: (id: number | null, commitOid: string | null, path: string | null) =>
    ['site-ai', 'packages', id, commitOid, 'files', path] as const,
  jobs: ['site-ai', 'jobs'] as const,
  job: (id: number | null) => ['site-ai', 'jobs', id] as const,
  diff: (id: number | null, commitOid: string | null) =>
    ['site-ai', 'jobs', id, 'diff', commitOid] as const,
  candidateFiles: (id: number | null, commitOid: string | null) =>
    ['site-ai', 'jobs', id, 'candidate', commitOid, 'files'] as const,
  candidateFile: (id: number | null, commitOid: string | null, path: string | null) =>
    ['site-ai', 'jobs', id, 'candidate', commitOid, 'file', path] as const,
  knowledgeProposal: (
    jobId: number,
    apexDomainId: number,
    candidateCommitOid: string,
    reviewEpoch: number,
    manifestSha256: string | null,
  ) => [
    'site-ai',
    'jobs',
    jobId,
    'knowledge-proposal',
    apexDomainId,
    candidateCommitOid,
    reviewEpoch,
    manifestSha256,
  ] as const,
};

export const siteAiApi = {
  packages: (cursor?: string | null, status?: SiteAiPackageStatus | null, limit = 50) =>
    getNoStoreJson<SiteAiPackagesPayload>(`/api/site-ai/packages${queryString({ cursor, status, limit })}`),
  package: (packageId: number) =>
    getNoStoreJson<SiteAiPackageSummary>(`/api/site-ai/packages/${packageId}`),
  packageFiles: (packageId: number, offset = 0, limit = 100) =>
    getNoStoreJson<SiteAiPackageFilesPayload>(`/api/site-ai/packages/${packageId}/files${queryString({ offset, limit })}`),
  packageFile: (packageId: number, path: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiPackageFilePayload>(`/api/site-ai/packages/${packageId}/files/${path.split('/').map(encodeURIComponent).join('/')}${queryString({ offset, limit })}`),
  jobs: (cursor?: string | null, limit = 50) =>
    getNoStoreJson<SiteAiJobsPayload>(`/api/site-ai/jobs${queryString({ cursor, limit })}`),
  job: (jobId: number) => getNoStoreJson<SiteAiJob>(`/api/site-ai/jobs/${jobId}`),
  startJob: (payload: SiteAiStartJobRequest) =>
    postJson<SiteAiJobReceipt>('/api/site-ai/jobs', payload),
  jobDiff: (jobId: number, candidateCommitOid: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiDiffPayload>(`/api/site-ai/jobs/${jobId}/candidate/diff${queryString({ candidate_commit_oid: candidateCommitOid, offset, limit })}`),
  candidateFiles: (jobId: number, candidateCommitOid: string, offset = 0, limit = 100) =>
    getNoStoreJson<SiteAiCandidateFilesPayload>(`/api/site-ai/jobs/${jobId}/candidate/files${queryString({ candidate_commit_oid: candidateCommitOid, offset, limit })}`),
  candidateFile: (jobId: number, candidateCommitOid: string, path: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiCandidateFilePayload>(`/api/site-ai/jobs/${jobId}/candidate/files/${path.split('/').map(encodeURIComponent).join('/')}${queryString({ candidate_commit_oid: candidateCommitOid, offset, limit })}`),
  knowledgeProposal: (
    jobId: number,
    apexDomainId: number,
    candidateCommitOid: string,
    reviewEpoch: number,
    expectedManifestSha256?: string | null,
  ) => getNoStoreJson<SiteAiKnowledgeProposal>(
    `/api/site-ai/jobs/${jobId}/knowledge-proposal${queryString({
      apex_domain_id: apexDomainId,
      candidate_commit_oid: candidateCommitOid,
      review_epoch: reviewEpoch,
      expected_manifest_sha256: expectedManifestSha256,
    })}`,
  ),
  promoteKnowledge: (
    jobId: number,
    payload: SiteAiKnowledgePromotionRequest,
  ) => postJson<SiteAiKnowledgePromotionReceipt>(
    `/api/site-ai/jobs/${jobId}/knowledge-proposal/promote`,
    payload,
  ),
  reviewJob: (
    jobId: number,
    action: SiteAiReviewAction,
    expectedCommitOid: string | null,
    expectedReviewEpoch: number,
    instruction?: string,
  ) => postJson<SiteAiJobReceipt>(`/api/site-ai/jobs/${jobId}/review`, {
    action,
    expected_candidate_commit_oid: expectedCommitOid,
    expected_review_epoch: expectedReviewEpoch,
    ...(instruction ? { instruction } : {}),
  }),
  cancelJob: (jobId: number) =>
    postJson<SiteAiJobReceipt>(`/api/site-ai/jobs/${jobId}/cancel`),
  deletePackage: (packageId: number, replacements: Record<string, number> = {}) =>
    postJson<SiteAiJobReceipt>(`/api/site-ai/packages/${packageId}/delete`, { replacements }),
};
