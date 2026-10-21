import { deleteJson, getNoStoreJson, patchJson, postJson, queryString } from '@/shared/api/client';
import { validateSiteAiBytePage, validateSiteAiFilePage } from './pages';
import type {
  SiteAiAuthoringPolicy,
  SiteAiDeleteReceipt,
  SiteAiDiffPayload,
  SiteAiCandidateFilePayload,
  SiteAiCandidateFilesPayload,
  SiteAiJob,
  SiteAiJobReceipt,
  SiteAiJobsPayload,
  SiteAiGlobalNotesDecision,
  SiteAiGlobalNotesReviews,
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
  authoringPolicy: ['site-ai', 'authoring-policy'] as const,
  globalNotesReviews: ['site-ai', 'global-notes-reviews'] as const,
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
};

export const siteAiApi = {
  authoringPolicy: () =>
    getNoStoreJson<SiteAiAuthoringPolicy>('/api/site-ai/authoring-policy'),
  updateAuthoringPolicy: (payload: Partial<SiteAiAuthoringPolicy>) =>
    patchJson<SiteAiAuthoringPolicy>('/api/site-ai/authoring-policy', payload),
  globalNotesReviews: () =>
    getNoStoreJson<SiteAiGlobalNotesReviews>('/api/site-ai/global-notes/reviews'),
  approveGlobalNotes: (jobId: number, turnId: string, revision: number) =>
    postJson<SiteAiGlobalNotesDecision>('/api/site-ai/global-notes/reviews/approve', { job_id: jobId, turn_id: turnId, expected_revision: revision }),
  rejectGlobalNotes: (jobId: number, turnId: string, revision: number) =>
    postJson<SiteAiGlobalNotesDecision>('/api/site-ai/global-notes/reviews/reject', { job_id: jobId, turn_id: turnId, expected_revision: revision }),
  packages: (cursor?: string | null, status?: SiteAiPackageStatus | null, limit = 50) =>
    getNoStoreJson<SiteAiPackagesPayload>(`/api/site-ai/packages${queryString({ cursor, status, limit })}`),
  package: (packageId: number) =>
    getNoStoreJson<SiteAiPackageSummary>(`/api/site-ai/packages/${packageId}`),
  packageFiles: (packageId: number, offset = 0, limit = 100) =>
    getNoStoreJson<SiteAiPackageFilesPayload>(`/api/site-ai/packages/${packageId}/files${queryString({ offset, limit })}`),
  packageFile: (packageId: number, path: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiPackageFilePayload>(`/api/site-ai/packages/${packageId}/files/${path.split('/').map(encodeURIComponent).join('/')}${queryString({ offset, limit })}`).then(validateSiteAiFilePage),
  jobs: (cursor?: string | null, limit = 50) =>
    getNoStoreJson<SiteAiJobsPayload>(`/api/site-ai/jobs${queryString({ cursor, limit })}`),
  job: (jobId: number) => getNoStoreJson<SiteAiJob>(`/api/site-ai/jobs/${jobId}`),
  startJob: (payload: SiteAiStartJobRequest) =>
    postJson<SiteAiJobReceipt>('/api/site-ai/jobs', payload),
  jobDiff: (jobId: number, candidateCommitOid: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiDiffPayload>(`/api/site-ai/jobs/${jobId}/candidate/diff${queryString({ candidate_commit_oid: candidateCommitOid, offset, limit })}`).then(validateSiteAiBytePage),
  candidateFiles: (jobId: number, candidateCommitOid: string, offset = 0, limit = 100) =>
    getNoStoreJson<SiteAiCandidateFilesPayload>(`/api/site-ai/jobs/${jobId}/candidate/files${queryString({ candidate_commit_oid: candidateCommitOid, offset, limit })}`),
  candidateFile: (jobId: number, candidateCommitOid: string, path: string, offset = 0, limit = 65_536) =>
    getNoStoreJson<SiteAiCandidateFilePayload>(`/api/site-ai/jobs/${jobId}/candidate/files/${path.split('/').map(encodeURIComponent).join('/')}${queryString({ candidate_commit_oid: candidateCommitOid, offset, limit })}`).then(validateSiteAiFilePage),
  reviewJob: (
    jobId: number,
    action: SiteAiReviewAction,
    expectedCommitOid: string,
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
  resumeJob: (jobId: number) =>
    postJson<SiteAiJobReceipt>(`/api/site-ai/jobs/${jobId}/resume`),
  deletePackage: (packageId: number) =>
    deleteJson<SiteAiDeleteReceipt>(`/api/site-ai/packages/${packageId}`),
};
