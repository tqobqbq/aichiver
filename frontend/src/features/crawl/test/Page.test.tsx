import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { crawlApi } from '@/features/crawl/api';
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

afterEach(() => {
  vi.restoreAllMocks();
});

describe('crawl plans', () => {
  it('renders package-owned tasks and toggles them with schedule-version CAS', async () => {
    vi.spyOn(crawlApi, 'frontierPage').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(crawlApi, 'frontierSummary').mockResolvedValue({});
    vi.spyOn(crawlApi, 'domains').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(crawlApi, 'executions').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(crawlApi, 'plans').mockResolvedValue({
      items: [{
        id: 19,
        site_ai_package_id: 31,
        apex_domain_id: null,
        task_name: 'refresh-index',
        interval_seconds: 900,
        enabled: true,
        schedule_version: 7,
        last_settlement_token: null,
        next_run_at: null,
        last_run_at: null,
        consecutive_failures: 0,
        last_error: null,
        created_at: 1,
        updated_at: 1,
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
      last_settlement_token: null,
      next_run_at: null,
      last_run_at: null,
      consecutive_failures: 0,
      last_error: null,
      created_at: 1,
      updated_at: 1,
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
