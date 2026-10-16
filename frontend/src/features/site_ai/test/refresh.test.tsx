import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { siteAiApi } from '@/features/site_ai/api';
import { JobReview } from '@/features/site_ai/components/JobReview';
import { PackageRegistry } from '@/features/site_ai/components/PackageRegistry';
import type {
  SiteAiCandidateFilePayload,
  SiteAiCandidateFilesPayload,
  SiteAiJob,
} from '@/features/site_ai/types';
import { isLiveQuery } from '@/shared/api/refresh';
import { ToastProvider } from '@/shared/lib/toast';

const CANDIDATE_OID = 'a'.repeat(40);
const CURRENT_OID = 'b'.repeat(40);
const FILE_CONTENT = 'print(1)';

const reviewableJob = (): SiteAiJob => ({
  job_id: 7,
  apex_domain_id: 1,
  target_package_id: 2,
  operation: 'repair',
  state: 'awaiting_review',
  review_instruction: null,
  candidate_commit_oid: CANDIDATE_OID,
  claim_epoch: 3,
  allowed_actions: ['accept', 'reject'],
});

const fileList: Omit<SiteAiCandidateFilesPayload, 'candidate_commit_oid'> = {
  items: [{ path: 'site.py', size: FILE_CONTENT.length, executable: false }],
  offset: 0,
  total: 1,
  has_more: false,
  next_offset: null,
};

const filePage: Omit<SiteAiCandidateFilePayload, 'candidate_commit_oid'> = {
  path: 'site.py',
  size: FILE_CONTENT.length,
  executable: false,
  type: 'text',
  content: FILE_CONTENT,
  encoding: 'utf-8',
  offset: 0,
  content_bytes: FILE_CONTENT.length,
  has_more: false,
  next_offset: null,
};

const renderWith = (ui: ReactNode) => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>{ui}</ToastProvider>
    </QueryClientProvider>,
  );
  // What the shell's timed refresh does: re-read live facts, nothing else.
  return { refreshLive: () => queryClient.invalidateQueries({ predicate: isLiveQuery }) };
};

afterEach(() => vi.restoreAllMocks());

describe('review refresh policy', () => {
  it('re-reads job facts without re-reading content pinned to the candidate commit', async () => {
    const job = vi.spyOn(siteAiApi, 'job').mockResolvedValue(reviewableJob());
    const diff = vi.spyOn(siteAiApi, 'jobDiff').mockResolvedValue({
      candidate_commit_oid: CANDIDATE_OID,
      base_commit_oid: null,
      total_bytes: FILE_CONTENT.length,
      content: FILE_CONTENT,
      encoding: 'utf-8',
      offset: 0,
      content_bytes: FILE_CONTENT.length,
      has_more: false,
      next_offset: null,
    });
    const files = vi.spyOn(siteAiApi, 'candidateFiles')
      .mockResolvedValue({ candidate_commit_oid: CANDIDATE_OID, ...fileList });
    const file = vi.spyOn(siteAiApi, 'candidateFile')
      .mockResolvedValue({ candidate_commit_oid: CANDIDATE_OID, ...filePage });

    const { refreshLive } = renderWith(<JobReview jobId={7} onJobSelected={() => undefined} />);
    expect(await screen.findByText('Candidate files')).toBeVisible();
    await waitFor(() => expect(file).toHaveBeenCalledTimes(1));

    await refreshLive();

    await waitFor(() => expect(job).toHaveBeenCalledTimes(2));
    expect(diff).toHaveBeenCalledTimes(1);
    expect(files).toHaveBeenCalledTimes(1);
    expect(file).toHaveBeenCalledTimes(1);
  });

  it('keeps package content live while the package has no commit to pin it to', async () => {
    vi.spyOn(siteAiApi, 'packages').mockResolvedValue({
      items: [{
        id: 0,
        status: 'active',
        current_commit_oid: null,
        current_binding_count: 1,
        pending_binding_count: 0,
      }],
      has_more: false,
      next_cursor: null,
    });
    const files = vi.spyOn(siteAiApi, 'packageFiles')
      .mockResolvedValue({ current_commit_oid: null, ...fileList });
    const file = vi.spyOn(siteAiApi, 'packageFile')
      .mockResolvedValue({ current_commit_oid: null, ...filePage });

    const { refreshLive } = renderWith(<PackageRegistry />);
    await waitFor(() => expect(file).toHaveBeenCalledTimes(1));

    await refreshLive();

    await waitFor(() => expect(files).toHaveBeenCalledTimes(2));
    expect(file).toHaveBeenCalledTimes(2);
  });

  it('leaves package content pinned to its current commit alone', async () => {
    vi.spyOn(siteAiApi, 'packages').mockResolvedValue({
      items: [{
        id: 4,
        status: 'active',
        current_commit_oid: CURRENT_OID,
        current_binding_count: 1,
        pending_binding_count: 0,
      }],
      has_more: false,
      next_cursor: null,
    });
    const packages = vi.spyOn(siteAiApi, 'packages');
    const files = vi.spyOn(siteAiApi, 'packageFiles')
      .mockResolvedValue({ current_commit_oid: CURRENT_OID, ...fileList });
    const file = vi.spyOn(siteAiApi, 'packageFile')
      .mockResolvedValue({ current_commit_oid: CURRENT_OID, ...filePage });

    const { refreshLive } = renderWith(<PackageRegistry />);
    await waitFor(() => expect(file).toHaveBeenCalledTimes(1));

    await refreshLive();

    await waitFor(() => expect(packages).toHaveBeenCalledTimes(2));
    expect(files).toHaveBeenCalledTimes(1);
    expect(file).toHaveBeenCalledTimes(1);
  });
});
