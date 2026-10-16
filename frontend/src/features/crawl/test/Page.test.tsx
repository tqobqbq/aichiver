import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { crawlApi } from '@/features/crawl/api';
import { domainsApi } from '@/shared/api/domains';
import { frontierApi, type FrontierSummaryPayload } from '@/shared/api/frontier';
import { formatTimestamp } from '@/shared/lib/format';
import { ToastProvider } from '@/shared/lib/toast';
import { CrawlPage } from '@/features/crawl/Page';

const renderCrawlPage = () => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Number.POSITIVE_INFINITY },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <CrawlPage />
      </ToastProvider>
    </QueryClientProvider>,
  );
};

const COUNTED_AT = 1_700_000_000;

const frontierSummary = (): FrontierSummaryPayload => ({
  counts: {
    computed_at: COUNTED_AT,
    frontier: { total: 12, eligible: 9, suppressed: 2, failed: 1 },
    site_ai_packages: { total: 4, active: 3, updating: 1, waiting_apex: 0 },
    llm_jobs: { unfinished: 0 },
  },
  sweep: {
    persisted_cursor: 41,
    sweep_started_at: 1000,
    fixed_tail: 100,
    threshold_round: 0,
    urgency_policy_state: 'steady',
  },
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('crawl plans', () => {
  it('renders package-owned tasks and toggles them with schedule-version CAS', async () => {
      vi.spyOn(crawlApi, 'frontierPage').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
      vi.spyOn(frontierApi, 'summary').mockResolvedValue(frontierSummary());
      vi.spyOn(domainsApi, 'list').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
      vi.spyOn(crawlApi, 'plans').mockResolvedValue({
      items: [{
        id: 19,
        site_ai_package_id: 31,
        apex_domain_id: null,
        task_name: 'refresh-index',
        interval_seconds: 900,
        enabled: true,
        schedule_version: 7,
        next_run_at: null,
        consecutive_failures: 0,
        last_error: null,
      }],
      has_more: false,
      next_cursor: null,
    });
    const update = vi.spyOn(crawlApi, 'updatePlan').mockResolvedValue({
      id: 19,
      site_ai_package_id: 31,
      apex_domain_id: null,
      task_name: 'refresh-index',
      interval_seconds: 900,
      enabled: false,
      schedule_version: 8,
      next_run_at: null,
      consecutive_failures: 0,
      last_error: null,
    });

    renderCrawlPage();

    expect(await screen.findByText('refresh-index')).toBeInTheDocument();
    expect(screen.getByText(/Package #31 · all apexes/)).toBeInTheDocument();
    expect(screen.getByText('enabled')).toBeInTheDocument();

    await userEvent.setup().click(screen.getByRole('button', { name: 'Disable refresh-index' }));

    await waitFor(() => expect(update).toHaveBeenCalledWith(19, {
      expected_schedule_version: 7,
      enabled: false,
    }));
  });
});

describe('frontier display counts', () => {
  it('separates the live sweep round from counts measured by the backend', async () => {
    vi.spyOn(crawlApi, 'frontierPage').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(domainsApi, 'list').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(crawlApi, 'plans').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    const summary = vi.spyOn(frontierApi, 'summary').mockResolvedValue(frontierSummary());

    renderCrawlPage();

    expect(await screen.findByText('Cursor 41')).toBeVisible();
    expect(screen.getByText('9 eligible')).toBeVisible();
    expect(screen.getByText(`Counted ${formatTimestamp(COUNTED_AT)}`)).toBeVisible();
    expect(summary).toHaveBeenCalledTimes(1);
    expect(summary).toHaveBeenLastCalledWith();

    await userEvent.setup().click(screen.getByRole('button', { name: 'Recompute' }));

    await waitFor(() => expect(summary).toHaveBeenCalledTimes(2));
    expect(summary).toHaveBeenLastCalledWith(true);
  });

  it('shows that no sweep round has started instead of a cursor', async () => {
    vi.spyOn(crawlApi, 'frontierPage').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(domainsApi, 'list').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(crawlApi, 'plans').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(frontierApi, 'summary').mockResolvedValue({ ...frontierSummary(), sweep: null });

    renderCrawlPage();

    expect(await screen.findByText('No sweep round')).toBeVisible();
    expect(screen.queryByText(/^Cursor /)).not.toBeInTheDocument();
  });
});

describe('domain captures', () => {
  it('opens the capture panel for apex id 0', async () => {
    vi.spyOn(crawlApi, 'frontierPage').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(frontierApi, 'summary').mockResolvedValue(frontierSummary());
    vi.spyOn(crawlApi, 'plans').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(domainsApi, 'list').mockResolvedValue({
      items: [{
        id: 0,
        apex_hostname: 'zero.example',
        status: 'active',
        site_ai_package_id: 0,
        pending_site_ai_package_id: null,
        site_ai_package_waiting: false,
        success_count: 1,
        failure_count: 0,
        automatic_authoring_count: 0,
        score: 0,
        next_threshold: null,
      }],
      has_more: false,
      next_cursor: null,
    });
    const captures = vi.spyOn(crawlApi, 'domainCaptures').mockResolvedValue({
      items: [{ kind: 'get', id: '42', final_url: 'https://zero.example/', http_status: 200, captured_at: COUNTED_AT }],
      has_more: false,
      next_cursor: null,
    });

    renderCrawlPage();

    await userEvent.setup().click(await screen.findByRole('button', { name: 'View captures for zero.example' }));

    expect(await screen.findByText('https://zero.example/')).toBeVisible();
    expect(captures).toHaveBeenCalledWith(0, null);
  });
});
