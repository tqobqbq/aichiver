import { deleteJson, getJson, patchJson, postJson, queryString } from '@/shared/api/client';
import { validateSiteAiBytePage, validateSiteAiFilePage } from './pages';
import type { ListParams } from '@/shared/lib/recordList';
import type {
  SiteAiAuthoringPolicy,
  SiteAiCandidatePreview,
  SiteAiDeleteReceipt,
  SiteAiDiffPayload,
  SiteAiCandidateFilePayload,
  SiteAiCandidateFilesPayload,
  SiteAiJobDetail,
  SiteAiJobReceipt,
  SiteAiJobsPayload,
  SiteAiGlobalNotesDecision,
  SiteAiGlobalNotesReviews,
  SiteAiPackagesPayload,
  SiteAiPackageFilePayload,
  SiteAiPackageFilesPayload,
  SiteAiReviewAction,
  SiteAiStartJobRequest,
} from './types';

export const siteAiKeys = {
  all: ['site-ai'] as const,
  authoringPolicy: ['site-ai', 'authoring-policy'] as const,
  globalNotesReviews: ['site-ai', 'global-notes-reviews'] as const,
  packages: ['site-ai', 'packages'] as const,
  packageFiles: (id: number | null, commitOid: string | null) =>
    ['site-ai', 'packages', id, commitOid, 'files'] as const,
  packageFile: (id: number | null, commitOid: string | null, path: string | null) =>
    ['site-ai', 'packages', id, commitOid, 'files', path] as const,
  jobs: ['site-ai', 'jobs'] as const,
  jobLists: ['site-ai', 'jobs', 'list'] as const,
  reviewJobs: ['site-ai', 'jobs', 'awaiting-review'] as const,
  job: (id: number | null) => ['site-ai', 'jobs', id] as const,
  preview: (id: number, commit: string, epoch: number) => ['site-ai', 'jobs', id, 'preview', commit, epoch] as const,
  diff: (id: number | null, commitOid: string | null) =>
    ['site-ai', 'jobs', id, 'diff', commitOid] as const,
  candidateFiles: (id: number | null, commitOid: string | null) =>
    ['site-ai', 'jobs', id, 'candidate', commitOid, 'files'] as const,
  candidateFile: (id: number | null, commitOid: string | null, path: string | null) =>
    ['site-ai', 'jobs', id, 'candidate', commitOid, 'file', path] as const,
};

export const siteAiApi = {
  authoringPolicy: () =>
    getJson<SiteAiAuthoringPolicy>('/api/site-ai/authoring-policy'),
  updateAuthoringPolicy: (payload: Partial<SiteAiAuthoringPolicy>) =>
    patchJson<SiteAiAuthoringPolicy>('/api/site-ai/authoring-policy', payload),
  globalNotesReviews: () =>
    getJson<SiteAiGlobalNotesReviews>('/api/site-ai/global-notes/reviews'),
  approveGlobalNotes: (jobId: number, turnId: string, revision: number) =>
    postJson<SiteAiGlobalNotesDecision>('/api/site-ai/global-notes/reviews/approve', { job_id: jobId, turn_id: turnId, expected_revision: revision }),
  rejectGlobalNotes: (jobId: number, turnId: string, revision: number) =>
    postJson<SiteAiGlobalNotesDecision>('/api/site-ai/global-notes/reviews/reject', { job_id: jobId, turn_id: turnId, expected_revision: revision }),
  packages: (params: Partial<ListParams> = {}, signal?: AbortSignal) =>
    getJson<SiteAiPackagesPayload>(`/api/site-ai/packages${queryString({ ...params })}`, signal),
  packageFiles: (packageId: number, offset = 0, limit = 100) =>
    getJson<SiteAiPackageFilesPayload>(`/api/site-ai/packages/${packageId}/files${queryString({ offset, limit })}`),
  packageFile: (packageId: number, path: string, offset = 0, limit = 65_536) =>
    getJson<SiteAiPackageFilePayload>(`/api/site-ai/packages/${packageId}/files/${path.split('/').map(encodeURIComponent).join('/')}${queryString({ offset, limit })}`).then(validateSiteAiFilePage),
  jobs: (params: Partial<ListParams> & { state?: string; search_by?: string } = {}, signal?: AbortSignal) =>
    getJson<SiteAiJobsPayload>(`/api/site-ai/jobs${queryString({ ...params })}`, signal),
  job: (jobId: number) => getJson<SiteAiJobDetail>(`/api/site-ai/jobs/${jobId}`),
  preview: (jobId: number, commit: string) =>
    getJson<SiteAiCandidatePreview>(`/api/site-ai/jobs/${jobId}/candidate/preview${queryString({ candidate_commit_oid: commit })}`),
  startPreview: (jobId: number, commit: string, epoch: number, revalidate = false) =>
    postJson<SiteAiCandidatePreview>(`/api/site-ai/jobs/${jobId}/candidate/preview`, { candidate_commit_oid: commit, expected_review_epoch: epoch, revalidate }),
  stopPreview: (jobId: number, commit: string) =>
    deleteJson<SiteAiCandidatePreview>(`/api/site-ai/jobs/${jobId}/candidate/preview${queryString({ candidate_commit_oid: commit })}`),
  startJob: (payload: SiteAiStartJobRequest) =>
    postJson<SiteAiJobReceipt>('/api/site-ai/jobs', payload),
  jobDiff: (jobId: number, candidateCommitOid: string, offset = 0, limit = 65_536) =>
    getJson<SiteAiDiffPayload>(`/api/site-ai/jobs/${jobId}/candidate/diff${queryString({ candidate_commit_oid: candidateCommitOid, offset, limit })}`).then(validateSiteAiBytePage),
  candidateFiles: (jobId: number, candidateCommitOid: string, offset = 0, limit = 100) =>
    getJson<SiteAiCandidateFilesPayload>(`/api/site-ai/jobs/${jobId}/candidate/files${queryString({ candidate_commit_oid: candidateCommitOid, offset, limit })}`),
  candidateFile: (jobId: number, candidateCommitOid: string, path: string, offset = 0, limit = 65_536) =>
    getJson<SiteAiCandidateFilePayload>(`/api/site-ai/jobs/${jobId}/candidate/files/${path.split('/').map(encodeURIComponent).join('/')}${queryString({ candidate_commit_oid: candidateCommitOid, offset, limit })}`).then(validateSiteAiFilePage),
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
