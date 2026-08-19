import { getJson, getNoStoreJson, postJson, queryString } from '@/shared/api/client';
import type {
  DomainsPayload,
  SiteAiDiffPayload,
  SiteAiFilePayload,
  SiteAiFilesPayload,
  SiteAiJob,
  SiteAiJobReceipt,
  SiteAiJobsPayload,
  SiteAiPackagesPayload,
  SiteAiPackageStatus,
  SiteAiPackageSummary,
  SiteAiReviewAction,
  SiteAiStartJobRequest,
} from './types';

export const siteAiKeys = {
  all: ['site-ai'] as const,
  domains: ['site-ai', 'domains'] as const,
  packages: ['site-ai', 'packages'] as const,
  package: (id: number | null) => ['site-ai', 'packages', id] as const,
  packageFiles: (id: number | null) => ['site-ai', 'packages', id, 'files'] as const,
  packageFile: (id: number | null, path: string | null) =>
    ['site-ai', 'packages', id, 'files', path] as const,
  jobs: ['site-ai', 'jobs'] as const,
  job: (id: number | null) => ['site-ai', 'jobs', id] as const,
  diff: (id: number | null, digest: string | null) =>
    ['site-ai', 'jobs', id, 'diff', digest] as const,
  candidateFiles: (id: number | null, digest: string | null) =>
    ['site-ai', 'jobs', id, 'candidate', digest, 'files'] as const,
  candidateFile: (id: number | null, digest: string | null, path: string | null) =>
    ['site-ai', 'jobs', id, 'candidate', digest, 'file', path] as const,
};

export const siteAiApi = {
  domains: (cursor?: string | null, limit = 50) =>
    getJson<DomainsPayload>(`/api/domains${queryString({ cursor, limit })}`),
  packages: (cursor?: string | null, status?: SiteAiPackageStatus | null, limit = 50) =>
    getNoStoreJson<SiteAiPackagesPayload>(`/api/site-ai/packages${queryString({ cursor, status, limit })}`),
  package: (packageId: number) =>
    getNoStoreJson<SiteAiPackageSummary>(`/api/site-ai/packages/${packageId}`),
  packageFiles: (packageId: number, offset = 0, limit = 100) =>
    getNoStoreJson<SiteAiFilesPayload>(`/api/site-ai/packages/${packageId}/files${queryString({ offset, limit })}`),
  packageFile: (packageId: number, path: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiFilePayload>(`/api/site-ai/packages/${packageId}/files/${path.split('/').map(encodeURIComponent).join('/')}${queryString({ offset, limit })}`),
  jobs: (cursor?: string | null, limit = 50) =>
    getNoStoreJson<SiteAiJobsPayload>(`/api/site-ai/jobs${queryString({ cursor, limit })}`),
  job: (jobId: number) => getNoStoreJson<SiteAiJob>(`/api/site-ai/jobs/${jobId}`),
  startJob: (payload: SiteAiStartJobRequest) =>
    postJson<SiteAiJobReceipt>('/api/site-ai/jobs', payload),
  jobDiff: (jobId: number, candidateDigest: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiDiffPayload>(`/api/site-ai/jobs/${jobId}/candidate/diff${queryString({ candidate_digest: candidateDigest, offset, limit })}`),
  candidateFiles: (jobId: number, candidateDigest: string, offset = 0, limit = 100) =>
    getNoStoreJson<SiteAiFilesPayload>(`/api/site-ai/jobs/${jobId}/candidate/files${queryString({ candidate_digest: candidateDigest, offset, limit })}`),
  candidateFile: (jobId: number, candidateDigest: string, path: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiFilePayload>(`/api/site-ai/jobs/${jobId}/candidate/files/${path.split('/').map(encodeURIComponent).join('/')}${queryString({ candidate_digest: candidateDigest, offset, limit })}`),
  reviewJob: (
    jobId: number,
    action: SiteAiReviewAction,
    expectedDigest: string | null,
    expectedReviewEpoch: number,
    instruction?: string,
  ) => postJson<SiteAiJobReceipt>(`/api/site-ai/jobs/${jobId}/review`, {
    action,
    expected_candidate_digest: expectedDigest,
    expected_review_epoch: expectedReviewEpoch,
    ...(instruction ? { instruction } : {}),
  }),
  cancelJob: (jobId: number) =>
    postJson<SiteAiJobReceipt>(`/api/site-ai/jobs/${jobId}/cancel`),
  deletePackage: (packageId: number, replacements: Record<string, number> = {}) =>
    postJson<SiteAiJobReceipt>(`/api/site-ai/packages/${packageId}/delete`, { replacements }),
};
