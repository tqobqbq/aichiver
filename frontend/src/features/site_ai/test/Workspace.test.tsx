import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { siteAiApi } from '@/features/site_ai/api';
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
  site_ai_package_waiting: false, route_state: 'ready',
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
  id: 0,
  status: 'ready', has_writer: false, runtime_paused: false,
  current_commit_oid: null,
  current_binding_count: 1,
  pending_binding_count: 0,
  ...overrides,
});

const job = (overrides: Partial<SiteAiJob> = {}): SiteAiJob => ({
  job_id: 7,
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
  apex_bindings: [],
  resolution: null,
  wait_for_apex_id: null,
  allowed_actions: [],
  ...overrides,
});

const mockApi = ({
  domains = [domain()],
  packages = [packageSummary()],
  packageDetails = packages,
  jobs = [],
}: {
  domains?: DomainItem[];
  packages?: SiteAiPackageSummary[];
  packageDetails?: SiteAiPackageSummary[];
  jobs?: SiteAiJob[];
} = {}) => {
  vi.spyOn(siteAiApi, 'authoringPolicy').mockResolvedValue({
    success_weight: 5, failure_weight: 1,
    thresholds: '50,200,500', global_notes_auto: true,
  });
  vi.spyOn(siteAiApi, 'globalNotesReviews').mockResolvedValue({ items: [] });
  vi.spyOn(domainsApi, 'list').mockResolvedValue({ items: domains, has_more: false, next_cursor: null });
  vi.spyOn(siteAiApi, 'packages').mockResolvedValue({ items: packages, has_more: false, next_cursor: null });
  vi.spyOn(siteAiApi, 'package').mockImplementation(async (packageId) => {
    const item = packageDetails.find((candidate) => candidate.id === packageId);
    if (!item) throw new Error(`missing package ${packageId}`);
    return item;
  });
  vi.spyOn(siteAiApi, 'jobs').mockResolvedValue({ items: jobs, has_more: false, next_cursor: null });
  vi.spyOn(siteAiApi, 'job').mockImplementation(async (jobId) => {
    const item = jobs.find((candidate) => candidate.job_id === jobId);
    if (!item) throw new Error(`missing job ${jobId}`);
    return item;
  });
  vi.spyOn(siteAiApi, 'packageFiles').mockResolvedValue({
    current_commit_oid: null,
    items: [],
    offset: 0,
    total: 0,
    has_more: false,
    next_offset: null,
  });
};

const renderWorkspace = () => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Number.POSITIVE_INFINITY },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <SiteAiWorkspace />
      </ToastProvider>
    </QueryClientProvider>,
  );
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('fresh Site-AI workspace', () => {
  it('shows apex authoring counters and automatically saves policy changes', async () => {
    mockApi();
    const update = vi.spyOn(siteAiApi, 'updateAuthoringPolicy').mockResolvedValue({
      success_weight: 5, failure_weight: 1,
      thresholds: '50,200,500', global_notes_auto: false,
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
      success_weight: 5, failure_weight: 1, thresholds: '', global_notes_auto: false,
    });
    await user.clear(screen.getByLabelText('Thresholds (comma-separated)'));
    await user.tab();
    await waitFor(() => expect(update).toHaveBeenLastCalledWith({ thresholds: '' }, expect.anything()));
  });

  it('starts the server-authoritative select workflow', async () => {
    mockApi();
    const start = vi.spyOn(siteAiApi, 'startJob').mockResolvedValue({
      job_id: 9,
      state: 'generating',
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

  it('reads current package state independently of the registry page', async () => {
    mockApi({
      domains: [domain({ site_ai_package_id: 41, route_state: 'modifying' })],
      packages: [packageSummary()],
      packageDetails: [packageSummary({ id: 41, status: 'modifying', has_writer: true })],
    });
    renderWorkspace();

    expect(await screen.findByText(
      'Collection waits. Admission defaults to allow; render returns a maintenance response until modification finishes.',
    )).toBeVisible();
    expect(screen.getByRole('button', { name: 'Start' })).toBeEnabled();
    expect(screen.getByRole('option', { name: 'Repair current package' })).toBeDisabled();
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
      Object.assign(failed, { state: 'queued', resolution: null, allowed_actions: ['cancel'] });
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
      { apex_hostname: 'pximg.net', apex_domain_id: 4, from_package_id: 9 },
      { apex_hostname: 'new-host.net', apex_domain_id: null, from_package_id: null },
    ] })] });
    renderWorkspace();

    const bindings = await screen.findByRole('region', { name: 'Additional apex bindings' });
    expect(within(bindings).getByText('pximg.net')).toBeVisible();
    expect(within(bindings).getByText(/从 package 9 迁移，需人工审核/)).toBeVisible();
    expect(within(bindings).getByText(/新主域/)).toBeVisible();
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
});
