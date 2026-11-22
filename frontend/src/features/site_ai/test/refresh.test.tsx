import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { siteAiApi } from '@/features/site_ai/api';
import { JobReview } from '@/features/site_ai/components/JobReview';
import { PackageRegistry } from '@/features/site_ai/components/PackageRegistry';
import type { SiteAiJob, SiteAiPackageSummary, SiteAiTextFilePage } from '@/features/site_ai/types';
import { ToastProvider } from '@/shared/lib/toast';

const CANDIDATE_OID = 'a'.repeat(40);
const CURRENT_OID = 'b'.repeat(40);
const FILE_CONTENT = 'print(1)';
const reviewableJob = (overrides: Partial<SiteAiJob> = {}): SiteAiJob => ({
  llm_job_id: null,
  job_id: 7, conversation_id: 3, apex_domain_id: 1, target_package_id: 2, operation: 'repair', state: 'awaiting_review',
  review_instruction: null, candidate_commit_oid: CANDIDATE_OID, claim_epoch: 3,
  generation_scene: 'initial_generation', review_rounds: 0, manual_review_required: false,
  review_owner: 'human', resumable: false, apex_bindings: [], resolution: null,
  wait_for_apex_id: null, allowed_actions: ['accept', 'reject'], ...overrides,
});
const packageSummary = (overrides: Partial<SiteAiPackageSummary> = {}): SiteAiPackageSummary => ({
  id: 4, frontend_name: null, status: 'ready', has_writer: false, runtime_paused: false, current_commit_oid: CURRENT_OID,
  current_binding_count: 0, pending_binding_count: 0, ...overrides,
});
const fileList = {
  items: [{ path: 'site.py', size: FILE_CONTENT.length, executable: false }], offset: 0, total: 1,
};
const filePage: SiteAiTextFilePage = {
  path: 'site.py', size: FILE_CONTENT.length, executable: false, type: 'text', content: FILE_CONTENT,
  encoding: 'utf-8', offset: 0, content_bytes: FILE_CONTENT.length,
};
const diffPage = {
  candidate_commit_oid: CANDIDATE_OID, base_commit_oid: CURRENT_OID,
  content: '+diff', encoding: 'utf-8' as const, offset: 0, content_bytes: 5, total_bytes: 5,
};
const mockCandidate = () => ({
  job: vi.spyOn(siteAiApi, 'job').mockResolvedValue({ ...reviewableJob(), runtime_error: null }),
  diff: vi.spyOn(siteAiApi, 'jobDiff').mockResolvedValue(diffPage),
  files: vi.spyOn(siteAiApi, 'candidateFiles').mockResolvedValue({ candidate_commit_oid: CANDIDATE_OID, ...fileList }),
  file: vi.spyOn(siteAiApi, 'candidateFile').mockResolvedValue({ candidate_commit_oid: CANDIDATE_OID, ...filePage }),
});
const mockPackages = (items = [packageSummary()]) => ({
  packages: vi.spyOn(siteAiApi, 'packages').mockResolvedValue({ items, has_more: false, next_cursor: null }),
  files: vi.spyOn(siteAiApi, 'packageFiles').mockResolvedValue({ current_commit_oid: items[0].current_commit_oid, ...fileList }),
  file: vi.spyOn(siteAiApi, 'packageFile').mockResolvedValue({ current_commit_oid: items[0].current_commit_oid, ...filePage }),
});
const renderWith = (ui: ReactNode) => {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}><ToastProvider>{children}</ToastProvider></QueryClientProvider>
  );
  return { ...render(ui, { wrapper }), queryClient, refreshLive: () => queryClient.refetchQueries({ type: 'active' }) };
};

afterEach(() => vi.restoreAllMocks());

describe('review refresh policy', () => {
  it('allows partially loaded diffs and sends the exact candidate and review epoch', async () => {
    const mock = mockCandidate();
    mock.diff.mockResolvedValue({ ...diffPage, content: 'part', content_bytes: 4, total_bytes: 20 });
    mock.files.mockResolvedValue({ candidate_commit_oid: CANDIDATE_OID, items: [], total: 0, offset: 0 });
    const accept = vi.spyOn(siteAiApi, 'reviewJob').mockResolvedValue({ job_id: 7, state: 'publishing' });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    renderWith(<JobReview job={reviewableJob()} />);
    expect(await screen.findByText(/16 B of this diff has not been loaded/)).toBeVisible();
    const button = screen.getByRole('button', { name: 'Accept' });
    expect(button).toBeEnabled();
    await userEvent.setup().click(button);
    await waitFor(() => expect(accept).toHaveBeenCalledWith(7, 'accept', CANDIDATE_OID, 3, undefined));
  });

  it('re-reads diagnostics without re-reading content pinned to the candidate commit', async () => {
    const mock = mockCandidate();
    const { refreshLive } = renderWith(<JobReview job={reviewableJob()} />);
    await screen.findByText(FILE_CONTENT);
    await act(refreshLive);
    expect(mock.job).toHaveBeenCalledTimes(2);
    expect(mock.diff).toHaveBeenCalledTimes(1);
    expect(mock.files).toHaveBeenCalledTimes(1);
    expect(mock.file).toHaveBeenCalledTimes(1);
  });

  it('shows runtime diagnostics in a collapsed block without taking job facts from detail', async () => {
    const mock = mockCandidate();
    mock.job.mockResolvedValue({ ...reviewableJob({ state: 'failed', allowed_actions: [] }), runtime_error: { error_type: 'ReadTimeout', package_id: 2 } });
    renderWith(<JobReview job={reviewableJob()} />);
    const summary = await screen.findByText('Runtime error');
    expect(summary.closest('details')).not.toHaveAttribute('open');
    expect(screen.getByRole('button', { name: 'Accept' })).toBeEnabled();
    await userEvent.setup().click(summary);
    expect(screen.getByText(/"error_type": "ReadTimeout"/)).toBeVisible();
    expect(screen.getByText('initial_generation')).toBeVisible();
  });

  it.each(['diff', 'files', 'file'] as const)('blocks Accept when the delayed first %s request fails', async (kind) => {
    const mock = mockCandidate();
    let reject!: (reason: Error) => void;
    mock[kind].mockReturnValue(new Promise<never>((_resolve, fail) => { reject = fail; }));
    renderWith(<JobReview job={reviewableJob()} />);
    await waitFor(() => expect(mock[kind]).toHaveBeenCalledTimes(1));
    expect(screen.getByRole('button', { name: 'Accept' })).toBeEnabled();
    await act(async () => reject(new Error(`${kind} unavailable`)));
    expect(await screen.findByText(`${kind} unavailable`)).toBeVisible();
    expect(screen.getByRole('button', { name: 'Accept' })).toBeDisabled();
  });

  it.each([
    ['diff', 'Load next diff range'], ['files', 'Load more files'], ['file', 'Load next file range'],
  ] as const)('blocks Accept on %s append errors and retries only the failed range', async (kind, label) => {
    const mock = mockCandidate();
    mock.diff.mockResolvedValueOnce({ ...diffPage, total_bytes: 9 });
    mock.files.mockResolvedValueOnce({ candidate_commit_oid: CANDIDATE_OID, ...fileList, total: 2 });
    mock.file.mockResolvedValueOnce({ candidate_commit_oid: CANDIDATE_OID, ...filePage, size: FILE_CONTENT.length + 4 });
    mock[kind].mockRejectedValueOnce(new Error('next range failed'));
    if (kind === 'diff') mock.diff.mockResolvedValue({ ...diffPage, offset: 5, content: 'tail', content_bytes: 4, total_bytes: 9 });
    if (kind === 'files') mock.files.mockResolvedValue({ candidate_commit_oid: CANDIDATE_OID, offset: 1, total: 2, items: [{ path: 'other.py', size: 0, executable: false }] });
    if (kind === 'file') mock.file.mockResolvedValue({ candidate_commit_oid: CANDIDATE_OID, ...filePage, offset: FILE_CONTENT.length, content: 'tail', content_bytes: 4, size: FILE_CONTENT.length + 4 });
    renderWith(<JobReview job={reviewableJob()} />);
    expect(await screen.findByText(FILE_CONTENT)).toBeVisible();
    await userEvent.setup().click(screen.getByRole('button', { name: label }));
    const error = (await screen.findByText('next range failed')).closest<HTMLElement>('[role=alert]')!;
    expect(error).toHaveTextContent('next range failed');
    expect(screen.getByText(FILE_CONTENT)).toBeVisible();
    expect(screen.getByRole('button', { name: 'Accept' })).toBeDisabled();
    await userEvent.setup().click(within(error).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Accept' })).toBeEnabled());
    expect(mock[kind]).toHaveBeenCalledTimes(3);
    expect(mock[kind].mock.calls[1]).toEqual(mock[kind].mock.calls[2]);
    expect(mock[kind].mock.calls[0]).not.toEqual(mock[kind].mock.calls[2]);
  });

  it('changes candidate source without querying the previous selected path', async () => {
    const mock = mockCandidate();
    const { rerender } = renderWith(<JobReview job={reviewableJob()} />);
    await screen.findByText(FILE_CONTENT);
    let resolve!: (value: Awaited<ReturnType<typeof siteAiApi.candidateFiles>>) => void;
    mock.files.mockReturnValue(new Promise((done) => { resolve = done; }));
    mock.file.mockResolvedValue({ candidate_commit_oid: CURRENT_OID, ...filePage, path: 'replacement.py', content: 'new text' });
    rerender(<JobReview job={reviewableJob({ job_id: 8, candidate_commit_oid: CURRENT_OID })} />);
    await waitFor(() => expect(mock.files).toHaveBeenCalledWith(8, CURRENT_OID, 0));
    expect(mock.file.mock.calls.filter(([id]) => id === 8)).toEqual([]);
    await act(async () => resolve({ candidate_commit_oid: CURRENT_OID, ...fileList, items: [{ path: 'replacement.py', size: 8, executable: false }] }));
    await waitFor(() => expect(mock.file).toHaveBeenCalledWith(8, CURRENT_OID, 'replacement.py', 0));
    expect(mock.file).not.toHaveBeenCalledWith(8, CURRENT_OID, 'site.py', expect.anything());
  });
});

describe('published source browser', () => {
  it('keeps deployment content live', async () => {
    const mock = mockPackages([packageSummary({ id: 0, current_commit_oid: null })]);
    const { refreshLive } = renderWith(<PackageRegistry />);
    await screen.findByText(FILE_CONTENT);
    await act(refreshLive);
    expect(mock.files).toHaveBeenCalledTimes(2);
    expect(mock.file).toHaveBeenCalledTimes(2);
  });

  it('keeps commit-pinned content static across live refreshes', async () => {
    const mock = mockPackages();
    const { refreshLive } = renderWith(<PackageRegistry />);
    await screen.findByText(FILE_CONTENT);
    await act(refreshLive);
    expect(mock.packages).toHaveBeenCalledTimes(2);
    expect(mock.files).toHaveBeenCalledTimes(1);
    expect(mock.file).toHaveBeenCalledTimes(1);
  });

  it('keeps deployment file text visible after a background refresh error', async () => {
    const mock = mockPackages([packageSummary({ id: 0, current_commit_oid: null })]);
    const { refreshLive } = renderWith(<PackageRegistry />);
    await screen.findByText(FILE_CONTENT);
    mock.file.mockRejectedValue(new Error('deployment unavailable'));
    await act(refreshLive);
    expect(await screen.findByText(/Showing cached data.*deployment unavailable/)).toBeVisible();
    expect(screen.getByText(FILE_CONTENT)).toBeVisible();
  });

  it('changes packages without querying the old path while the new list is pending', async () => {
    const mock = mockPackages([packageSummary(), packageSummary({ id: 5 })]);
    renderWith(<PackageRegistry />);
    await screen.findByText(FILE_CONTENT);
    let resolve!: (value: Awaited<ReturnType<typeof siteAiApi.packageFiles>>) => void;
    mock.files.mockReturnValue(new Promise((done) => { resolve = done; }));
    mock.file.mockResolvedValue({ current_commit_oid: CURRENT_OID, ...filePage, path: 'new.py' });
    await userEvent.setup().click(screen.getByRole('button', { name: /package #5/ }));
    await waitFor(() => expect(mock.files).toHaveBeenCalledWith(5, 0));
    expect(mock.file.mock.calls.filter(([id]) => id === 5)).toEqual([]);
    await act(async () => resolve({ current_commit_oid: CURRENT_OID, ...fileList, items: [{ path: 'new.py', size: FILE_CONTENT.length, executable: false }] }));
    await waitFor(() => expect(mock.file).toHaveBeenCalledWith(5, 'new.py', 0));
    expect(mock.file).not.toHaveBeenCalledWith(5, 'site.py', expect.anything());
  });

  it('reloads the package revision before retrying mismatched source', async () => {
    const mock = mockPackages();
    mock.files.mockResolvedValue({ current_commit_oid: CANDIDATE_OID, ...fileList });
    mock.file.mockResolvedValue({ current_commit_oid: CANDIDATE_OID, ...filePage });
    renderWith(<PackageRegistry />);
    expect(await screen.findByText('The package revision changed. Reload it.')).toBeVisible();
    mock.packages.mockResolvedValue({ items: [packageSummary({ current_commit_oid: CANDIDATE_OID })], has_more: false, next_cursor: null });
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText(FILE_CONTENT)).toBeVisible();
    expect(mock.packages).toHaveBeenCalledTimes(2);
    expect(mock.files).toHaveBeenCalledTimes(2);
    expect(screen.queryByText('The package revision changed. Reload it.')).not.toBeInTheDocument();
  });

  it('blocks deleting a package with current domain bindings', async () => {
    mockPackages([packageSummary({ current_binding_count: 1 })]);
    renderWith(<PackageRegistry />);
    expect(await screen.findByRole('button', { name: 'Delete package' })).toBeDisabled();
  });

  it('falls back to the current registry after deleting the selected package', async () => {
    const remaining = packageSummary({ id: 5 });
    const mock = mockPackages([packageSummary(), remaining]);
    const remove = vi.spyOn(siteAiApi, 'deletePackage').mockImplementation(async (id) => {
      mock.packages.mockResolvedValue({ items: [remaining], has_more: false, next_cursor: null });
      return { package_id: id };
    });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    renderWith(<PackageRegistry />);
    await screen.findByText(FILE_CONTENT);
    await userEvent.setup().click(screen.getByRole('button', { name: 'Delete package' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: /package #4/ })).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: /package #5/ })).toHaveAttribute('aria-current', 'true');
    expect(remove).toHaveBeenCalledWith(4);
    await waitFor(() => expect(mock.files).toHaveBeenCalledWith(5, 0));
  });

  it('shows package runtime facts and blocks deletion while a repair writer is active', async () => {
    mockPackages([packageSummary({ runtime_paused: true, has_writer: true })]);
    renderWith(<PackageRegistry />);
    expect(await screen.findByRole('button', { name: 'Delete package' })).toBeDisabled();
    expect(screen.getByText(/paused · writer active/i)).toBeVisible();
    expect(screen.getByText(CURRENT_OID.slice(0, 12))).toBeVisible();
  });
});
