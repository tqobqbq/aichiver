import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { siteAiApi, siteAiKeys } from '@/features/site_ai/api';
import { domainsApi, type DomainItem } from '@/shared/api/domains';
import type {
  SiteAiJob,
  SiteAiPackageSummary,
} from '@/features/site_ai/types';
import { ToastProvider } from '@/shared/lib/toast';
import { SiteAiWorkspace } from '@/features/site_ai/Workspace';

const domain = (overrides: Partial<DomainItem> = {}): DomainItem => ({
  id: 1,
  apex_hostname: 'example.com',
  status: 'active',
  site_ai_package_id: 0,
  pending_site_ai_package_id: null,
  site_ai_package_waiting: false, site_ai_package_has_writer: false, blacklisted: false, route_state: 'ready',
  success_count: 40,
  failure_count: 5,
  automatic_authoring_count: 1,
  score: 205,
  next_threshold: 200,
  ...overrides,
});

const packageSummary = (
  overrides: Partial<SiteAiPackageSummary> = {},
): SiteAiPackageSummary => ({
  id: 0, frontend_name: null,
  status: 'ready', has_writer: false, runtime_paused: false,
  current_commit_oid: null,
  current_binding_count: 1,
  pending_binding_count: 0,
  ...overrides,
});

const job = (overrides: Partial<SiteAiJob> = {}): SiteAiJob => ({
  llm_job_id: null,
  job_id: 7,
  conversation_id: 3,
  apex_domain_id: 1,
  target_package_id: 1,
  operation: 'repair',
  state: 'failed',
  review_instruction: null,
  candidate_commit_oid: null,
  claim_epoch: 2,
  generation_scene: 'initial_generation',
  review_rounds: 0,
  manual_review_required: false,
  review_owner: null,
  resumable: false,
  apex_bindings: [],
  resolution: null,
  wait_for_apex_id: null,
  allowed_actions: [],
  ...overrides,
});

const mockApi = ({
  domains = [domain()],
  packages = [packageSummary()],
  jobs = [],
}: {
  domains?: DomainItem[];
  packages?: SiteAiPackageSummary[];
  jobs?: SiteAiJob[];
} = {}) => {
  vi.spyOn(siteAiApi, 'authoringPolicy').mockResolvedValue({
    success_weight: 5, failure_weight: 1,
    thresholds: [50, 200, 500], global_notes_auto: true,
  });
  vi.spyOn(siteAiApi, 'globalNotesReviews').mockResolvedValue({ items: [] });
  vi.spyOn(domainsApi, 'list').mockResolvedValue({ items: domains, has_more: false, next_cursor: null });
  vi.spyOn(siteAiApi, 'packages').mockResolvedValue({ items: packages, has_more: false, next_cursor: null });
  vi.spyOn(siteAiApi, 'jobs').mockResolvedValue({ items: jobs, has_more: false, next_cursor: null });
  vi.spyOn(siteAiApi, 'preview').mockImplementation(async (_id, commit) => ({ state: 'not_started', candidate_commit_oid: commit, frontend_name: null }));
  vi.spyOn(siteAiApi, 'job').mockImplementation(async (jobId) => {
    const item = jobs.find((candidate) => candidate.job_id === jobId);
    if (!item) throw new Error(`missing job ${jobId}`);
    return { ...item, runtime_error: null };
  });
  vi.spyOn(siteAiApi, 'candidateFiles').mockImplementation(async (_id, commitOid) => ({ candidate_commit_oid: commitOid, items: [], offset: 0, total: 0 }));
  vi.spyOn(siteAiApi, 'jobDiff').mockImplementation(async (_id, commitOid) => ({ candidate_commit_oid: commitOid, base_commit_oid: null, content: '', encoding: 'utf-8', offset: 0, content_bytes: 0, total_bytes: 0 }));
  vi.spyOn(siteAiApi, 'packageFiles').mockResolvedValue({
    current_commit_oid: null,
    items: [],
    offset: 0,
    total: 0,
  });
};

const renderWorkspace = () => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Number.POSITIVE_INFINITY },
      mutations: { retry: false },
    },
  });
  return { queryClient, ...render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <SiteAiWorkspace />
      </ToastProvider>
    </QueryClientProvider>,
  ) };
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('fresh Site-AI workspace', () => {
  it('keeps the search when state or scope changes and returns to the first page', async () => {
    mockApi();
    renderWorkspace();
    const user = userEvent.setup();
    const table = within(screen.getByRole('region', { name: 'Authoring workflows' }));
    await user.type(table.getByRole('searchbox'), '7');
    await user.click(table.getByRole('button', { name: 'Search Authoring workflows' }));
    const jump = table.getByRole('spinbutton', { name: 'Authoring workflows page number' });
    await user.clear(jump);
    await user.type(jump, '3');
    await user.click(table.getByRole('button', { name: 'Go' }));
    await waitFor(() => expect(siteAiApi.jobs).toHaveBeenLastCalledWith(expect.objectContaining({ q: '7', offset: 50 }), expect.any(AbortSignal)));

    await user.selectOptions(table.getByLabelText('Job state'), 'failed');
    await waitFor(() => expect(siteAiApi.jobs).toHaveBeenLastCalledWith(expect.objectContaining({ q: '7', state: 'failed', offset: 0 }), expect.any(AbortSignal)));
    expect(table.getByRole('searchbox')).toHaveValue('7');
    expect(table.getByText('Page 1')).toBeVisible();
    await user.selectOptions(table.getByLabelText('Job search field'), 'package');
    await waitFor(() => expect(siteAiApi.jobs).toHaveBeenLastCalledWith(expect.objectContaining({ q: '7', state: 'failed', search_by: 'package', match: 'exact', offset: 0 }), expect.any(AbortSignal)));
    expect(table.getByRole('searchbox')).toHaveValue('7');
  });

  it('shows apex authoring counters and automatically saves policy changes', async () => {
    mockApi();
    const update = vi.spyOn(siteAiApi, 'updateAuthoringPolicy').mockResolvedValue({
      success_weight: 5, failure_weight: 1,
      thresholds: [50, 200, 500], global_notes_auto: false,
    });
    renderWorkspace();
    const user = userEvent.setup();

    expect(await screen.findByText('205')).toBeVisible();
    expect(screen.getByText('Authoring score')).toBeVisible();
    expect(screen.getByText('Next threshold')).toBeVisible();
    expect(screen.getByText('Automatic authoring runs')).toBeVisible();
    await user.selectOptions(screen.getByLabelText('GLOBAL_NOTES'), 'manual');
    await waitFor(() => expect(update).toHaveBeenCalledWith({ global_notes_auto: false }, expect.anything()));
    expect(screen.getByLabelText('GLOBAL_NOTES')).toHaveValue('manual');

    update.mockResolvedValue({
      success_weight: 5, failure_weight: 1, thresholds: [], global_notes_auto: false,
    });
    await user.clear(screen.getByLabelText('Thresholds (comma-separated)'));
    await user.tab();
    await waitFor(() => expect(update).toHaveBeenLastCalledWith({ thresholds: [] }, expect.anything()));
  });

  it('starts the server-authoritative select workflow', async () => {
    mockApi();
    const started = job({ job_id: 9, operation: 'select', state: 'queued', target_package_id: null, allowed_actions: ['cancel'] });
    const start = vi.spyOn(siteAiApi, 'startJob').mockImplementation(async () => {
      vi.mocked(siteAiApi.jobs).mockResolvedValue({ items: [started], has_more: false, next_cursor: null });
      vi.mocked(siteAiApi.job).mockResolvedValue({ ...started, runtime_error: null });
      return { job_id: 9, state: 'queued' };
    });
    renderWorkspace();
    const user = userEvent.setup();

    await screen.findByText(
      'The current release handles requests. A pending package runs only after activation.',
    );
    await user.type(screen.getByLabelText('Instruction'), 'Prefer the shared package');
    await user.click(screen.getByRole('button', { name: 'Start' }));

    await waitFor(() => expect(start).toHaveBeenCalledWith({
      apex_domain_id: 1,
      operation: 'select',
      instruction: 'Prefer the shared package',
    }));
    expect(await screen.findByText('Workflow #9')).toBeVisible();
    expect(screen.getByRole('button', { name: /#9 · select/ })).toHaveAttribute('aria-current', 'true');
    expect(siteAiApi.job).toHaveBeenCalledWith(9);
  });

  it('explains waiting without creating acquisition failures', async () => {
    mockApi({
      domains: [domain({ pending_site_ai_package_id: 2, site_ai_package_waiting: true, route_state: 'waiting' })],
    });
    renderWorkspace();

    expect(await screen.findByText(
      'Collection waits; already running calls can finish. Admission and render use the current release.',
    )).toBeVisible();
    expect(screen.getByRole('button', { name: 'Start' })).toBeDisabled();
  });

  it('blocks blacklisted authoring until the apex is removed from the blacklist', async () => {
    mockApi({ domains: [domain({ blacklisted: true, route_state: 'unavailable' })] });
    const start = vi.spyOn(siteAiApi, 'startJob');
    const remove = vi.spyOn(domainsApi, 'unblacklist').mockImplementation(async (id) => {
      vi.mocked(domainsApi.list).mockResolvedValue({ items: [domain()], has_more: false, next_cursor: null });
      return { id, blacklisted: false };
    });
    const { queryClient } = renderWorkspace();
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

    expect(await screen.findByText('Blacklisted: generation is blocked until removed.')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Start' })).toBeDisabled();
    expect(screen.getByRole('option', { name: 'Repair current package' })).toBeDisabled();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Remove from blacklist' }));

    await waitFor(() => expect(screen.getByRole('button', { name: 'Start' })).toBeEnabled());
    expect(remove).toHaveBeenCalledWith(1);
    expect(start).not.toHaveBeenCalled();
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['domains'] });
    expect(screen.queryByRole('button', { name: 'Remove from blacklist' })).not.toBeInTheDocument();
  });

  it('retains blacklist guards and reports an unblacklist failure', async () => {
    mockApi({ domains: [domain({ blacklisted: true, route_state: 'unavailable' })] });
    vi.spyOn(domainsApi, 'unblacklist').mockRejectedValue(new Error('removal unavailable'));
    renderWorkspace();

    await userEvent.setup().click(await screen.findByRole('button', { name: 'Remove from blacklist' }));

    expect(await screen.findByText(/removal unavailable/)).toBeVisible();
    expect(screen.getByRole('button', { name: 'Start' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Remove from blacklist' })).toBeEnabled();
  });

  it('uses domain writer facts without a separate package detail read', async () => {
    mockApi({
      domains: [domain({ site_ai_package_id: 41, site_ai_package_has_writer: true, route_state: 'modifying' })],
      packages: [packageSummary()],
    });
    const fetch = vi.spyOn(globalThis, 'fetch');
    renderWorkspace();

    expect(await screen.findByText(
      'Collection waits. Admission defaults to allow; render returns a maintenance response until modification finishes.',
    )).toBeVisible();
    expect(screen.getByRole('button', { name: 'Start' })).toBeEnabled();
    expect(screen.getByRole('option', { name: 'Repair current package' })).toBeDisabled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it('shows terminal failure without offering stale review actions', async () => {
    const reason = '模型拒绝生成：无法获取可验证的视频或字幕来源。';
    const recovery = job({ resolution: reason });
    mockApi({
      domains: [domain({
        site_ai_package_id: 1,
        pending_site_ai_package_id: 1,
        site_ai_package_waiting: true, route_state: 'ready',
      })],
      packages: [
        packageSummary({ id: 1, status: 'modifying', has_writer: true }),
        packageSummary(),
      ],
      jobs: [recovery],
    });
    renderWorkspace();

    expect(await screen.findByText('Workflow #7')).toBeVisible();
    expect(await screen.findByText(`生成 / 审核 / 处置说明：${reason}`)).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Request changes' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument();
  });

  it('shows the discovery failure reason and requeues the same job', async () => {
    const reason = 'LLMError: Selected model is at capacity.';
    const failed = job({ operation: 'select', target_package_id: null, resolution: reason, allowed_actions: ['resume'] });
    mockApi({ jobs: [failed] });
    const resume = vi.spyOn(siteAiApi, 'resumeJob').mockImplementation(async (jobId) => {
      vi.mocked(siteAiApi.jobs).mockResolvedValue({ items: [{ ...failed, state: 'queued', resolution: null, resumable: false, allowed_actions: ['cancel'] }], has_more: false, next_cursor: null });
      return { job_id: jobId, state: 'queued' };
    });
    renderWorkspace();

    expect(await screen.findByText(`生成 / 审核 / 处置说明：${reason}`)).toBeVisible();
    await userEvent.setup().click(screen.getByRole('button', { name: '重新排队' }));
    expect(resume).toHaveBeenCalledWith(7);
    await waitFor(() => expect(screen.queryByRole('button', { name: '重新排队' })).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeVisible();
  });

  it('lists each additional apex binding with its source package for review', async () => {
    mockApi({ jobs: [job({ state: 'awaiting_review', apex_bindings: [
      { apex_domain_id: 2, apex_hostname: 'pximg.net', from_package_id: 9 },
      { apex_domain_id: 3, apex_hostname: 'new-host.net', from_package_id: 0 },
    ] })] });
    renderWorkspace();

    const bindings = await screen.findByRole('region', { name: 'Additional apex bindings' });
    expect(within(bindings).getByText('pximg.net')).toBeVisible();
    expect(within(bindings).getByText(/从 package 9 迁移，需人工审核/)).toBeVisible();
    expect(within(bindings).getByText(/当前使用 package 0/)).toBeVisible();
  });

  it('shows the persisted dependency and lets the operator cancel waiting', async () => {
    const waiting = job({ operation: 'select', target_package_id: null, state: 'waiting_dependency',
      wait_for_apex_id: -17, allowed_actions: ['cancel'] });
    mockApi({ jobs: [waiting] });
    const cancel = vi.spyOn(siteAiApi, 'cancelJob').mockResolvedValue({ job_id: 7, state: 'cancelled' });
    renderWorkspace();

    expect(await screen.findByText('等待域名 #-17 的任务结束后重新选包；等待期间不占 LLM 名额。')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Accept' })).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Cancel' }));
    expect(cancel).toHaveBeenCalledWith(7);
  });

  it('offers retained recovery for failed repair jobs', async () => {
    mockApi({ jobs: [job({ resumable: true, allowed_actions: ['resume'] })] });
    const resume = vi.spyOn(siteAiApi, 'resumeJob').mockResolvedValue({ job_id: 7, state: 'queued' });
    renderWorkspace();
    await userEvent.setup().click(await screen.findByRole('button', { name: '继续恢复' }));
    expect(resume).toHaveBeenCalledWith(7);
    expect(await screen.findByText('Workflow #7 recovery resumed')).toBeVisible();
  });

  it('offers only Cancel while automatic review owns the candidate', async () => {
    mockApi({ jobs: [job({ state: 'awaiting_review', review_owner: 'automatic', candidate_commit_oid: 'a'.repeat(40), allowed_actions: ['cancel'] })] });
    renderWorkspace();
    expect(await screen.findByText('Automatic review in progress.')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeEnabled();
    for (const name of ['Accept', 'Reject', 'Request changes']) expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
  });

  it('opens human actions after automatic review reaches the revision limit', async () => {
    mockApi({ jobs: [job({ state: 'awaiting_review', review_owner: 'human', manual_review_required: true, review_rounds: 2, candidate_commit_oid: 'a'.repeat(40), allowed_actions: ['accept', 'reject', 'modify', 'cancel'] })] });
    renderWorkspace();
    expect(await screen.findByText('自动审核已达到返修上限，已转人工审核。')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Accept' })).toBeEnabled();
    expect(screen.queryByText('Automatic review in progress.')).not.toBeInTheDocument();
  });

  it('clears modification instructions when the selected job changes', async () => {
    const review = job({ state: 'awaiting_review', review_owner: 'human', candidate_commit_oid: 'a'.repeat(40), allowed_actions: ['modify'] });
    mockApi({ jobs: [review, { ...review, job_id: 8 }] });
    renderWorkspace();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText('Modification instruction'), 'Only for job 7');
    await user.click(screen.getByRole('button', { name: /#8 · repair/ }));
    expect(screen.getByLabelText('Modification instruction')).toHaveValue('');
    expect(screen.getByRole('button', { name: 'Request changes' })).toBeDisabled();
  });

  it('falls back to a live job and removes deleted job diagnostics', async () => {
    mockApi({ jobs: [job(), job({ job_id: 8 })] });
    const { queryClient } = renderWorkspace();
    await screen.findByText('Workflow #7');
    vi.mocked(siteAiApi.jobs).mockResolvedValue({ items: [job({ job_id: 8 })], has_more: false, next_cursor: null });
    await act(() => queryClient.invalidateQueries({ queryKey: siteAiKeys.jobLists }));
    expect(await screen.findByText('Workflow #8')).toBeVisible();
    expect(screen.queryByText('Workflow #7')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /#8 · repair/ })).toHaveAttribute('aria-current', 'true');
    const previousCalls = vi.mocked(siteAiApi.job).mock.calls.filter(([id]) => id === 7).length;
    await act(() => queryClient.refetchQueries({ type: 'active' }));
    expect(vi.mocked(siteAiApi.job).mock.calls.filter(([id]) => id === 7)).toHaveLength(previousCalls);
  });

  it('follows refreshed policy values only for fields without an editing draft', async () => {
    mockApi();
    const { queryClient } = renderWorkspace();
    const user = userEvent.setup();
    const success = await screen.findByLabelText('Success weight');
    await user.clear(success);
    await user.type(success, '9');
    await act(async () => queryClient.setQueryData(siteAiKeys.authoringPolicy, {
      success_weight: 7, failure_weight: 3, thresholds: [100, 200], global_notes_auto: false,
    }));
    await waitFor(() => {
      expect(screen.getByLabelText('Success weight')).toBe(success);
      expect(success).toHaveFocus();
      expect(success).toHaveValue(9);
      expect(screen.getByLabelText('Failure weight')).toHaveValue(3);
      expect(screen.getByLabelText('Thresholds (comma-separated)')).toHaveValue('100,200');
      expect(screen.getByLabelText('GLOBAL_NOTES')).toHaveValue('manual');
    });
  });

  it('retains failed policy edits and shows the error', async () => {
    mockApi();
    vi.spyOn(siteAiApi, 'updateAuthoringPolicy').mockRejectedValue(new Error('policy offline'));
    renderWorkspace();
    const user = userEvent.setup();
    const success = await screen.findByLabelText('Success weight');
    await user.clear(success);
    await user.type(success, '8');
    await user.tab();
    expect(await screen.findByText('Unable to save authoring policy')).toBeVisible();
    expect(screen.getByText('policy offline')).toBeVisible();
    expect(success).toHaveValue(8);
  });

  it('keeps focus and newer input while serial policy saves are pending', async () => {
    mockApi();
    let resolve!: (value: Awaited<ReturnType<typeof siteAiApi.updateAuthoringPolicy>>) => void;
    const update = vi.spyOn(siteAiApi, 'updateAuthoringPolicy')
      .mockReturnValueOnce(new Promise((done) => { resolve = done; }))
      .mockResolvedValue({ success_weight: 6, failure_weight: 2, thresholds: [50, 200, 500], global_notes_auto: true });
    renderWorkspace();
    const user = userEvent.setup();
    const success = await screen.findByLabelText('Success weight');
    const failure = screen.getByLabelText('Failure weight');
    await user.clear(success);
    await user.type(success, '6');
    await user.tab();
    expect(failure).toHaveFocus();
    expect(failure).toBeEnabled();
    await user.clear(failure);
    await user.type(failure, '2');
    await user.tab();
    expect(update).toHaveBeenCalledTimes(1);
    await user.clear(success);
    await user.type(success, '9');
    await act(async () => resolve({ success_weight: 6, failure_weight: 1, thresholds: [50, 200, 500], global_notes_auto: true }));
    await waitFor(() => expect(update).toHaveBeenCalledTimes(2));
    expect(success).toHaveFocus();
    expect(success).toHaveValue(9);
    expect(failure).toHaveValue(2);
  });
});


it('opens the human review inbox and disables execution while retaining revision evidence', async () => {
  const pending = job({ job_id: 2, apex_hostname: 'review.example', state: 'awaiting_review', review_owner: 'human', candidate_commit_oid: 'b'.repeat(40), allowed_actions: ['accept', 'reject', 'modify'], execution_paused: true });
  mockApi({ jobs: [job({ job_id: 99 }), pending] });
  vi.mocked(siteAiApi.jobs).mockImplementation(async ({ state } = {}) => ({ items: state ? [pending] : [job({ job_id: 99 })], has_more: false, next_cursor: null }));
  vi.mocked(siteAiApi.job).mockResolvedValue({ ...pending, runtime_error: null, review_evidence: {
    submission: { submission_reason: 'Retains archived revisions.', task_context: { apex_domain: 'review.example' } },
    validation: { status: 'ok', phase: 'complete', validation_scope: 'rollback_lifecycle', not_covered: ['committed_call_reentry'], seconds: 0.8 },
  } });
  renderWorkspace();
  await userEvent.setup().selectOptions(screen.getByRole('combobox', { name: 'Job state' }), 'awaiting_review');
  expect(await screen.findByText('Workflow #2')).toBeVisible();
  expect(await screen.findByText('Retains archived revisions.')).toBeVisible();
  expect(screen.getByText('宿主验证通过')).toBeVisible();
  expect(screen.getByText(/提交后的再次调用/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Accept' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Request changes' })).toBeDisabled();
  expect(screen.getByRole('link', { name: '查看完整对话' })).toBeEnabled();
});
