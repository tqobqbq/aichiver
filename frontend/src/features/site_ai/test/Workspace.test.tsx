import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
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
  site_ai_package_waiting: false,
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
  status: 'active',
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
  resolution: null,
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
      'Only the current active package handles requests. A pending package never runs before activation.',
    );
    await user.type(screen.getByLabelText('Instruction'), 'Prefer the shared package');
    await user.click(screen.getByRole('button', { name: 'Start' }));

    await waitFor(() => expect(start).toHaveBeenCalledWith({
      apex_domain_id: 1,
      operation: 'select',
      instruction: 'Prefer the shared package',
    }));
  });

  it('explains waiting cancellation and cursor settlement', async () => {
    mockApi({
      domains: [domain({ pending_site_ai_package_id: 2, site_ai_package_waiting: true })],
    });
    renderWorkspace();

    expect(await screen.findByText(
      'Routed requests are canceled while the apex is waiting or its current package is updating. Scheduler cursors still advance without recording an attempt.',
    )).toBeVisible();
    expect(screen.getByRole('button', { name: 'Start' })).toBeDisabled();
  });

  it('reads current package state independently of the registry page', async () => {
    mockApi({
      domains: [domain({ site_ai_package_id: 41 })],
      packages: [packageSummary()],
      packageDetails: [packageSummary({ id: 41, status: 'updating' })],
    });
    renderWorkspace();

    expect(await screen.findByText(
      'Routed requests are canceled while the apex is waiting or its current package is updating. Scheduler cursors still advance without recording an attempt.',
    )).toBeVisible();
    expect(screen.getByRole('button', { name: 'Start' })).toBeDisabled();
  });

  it('shows terminal failure without offering stale review actions', async () => {
    const recovery = job();
    mockApi({
      domains: [domain({
        site_ai_package_id: 1,
        pending_site_ai_package_id: 1,
        site_ai_package_waiting: true,
      })],
      packages: [
        packageSummary({ id: 1, status: 'updating' }),
        packageSummary(),
      ],
      jobs: [recovery],
    });
    renderWorkspace();

    expect(await screen.findByText('Workflow #7')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Request changes' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument();
  });
});
