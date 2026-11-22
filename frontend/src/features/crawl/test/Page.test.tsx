import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { crawlApi, crawlKeys, type FrontierSummaryPayload } from '@/features/crawl/api';
import { CrawlPage } from '@/features/crawl/Page';
import type { CrawlPlanItem, CrawlPlansPayload, FrontierItem, FrontierPagePayload } from '@/features/crawl/types';
import { domainsApi, type DomainItem } from '@/shared/api/domains';
import { archiveApi } from '@/features/archive/api';
import { ApiError } from '@/shared/api/client';
import { formatTimestamp } from '@/shared/lib/format';
import { ToastProvider } from '@/shared/lib/toast';

const COUNTED_AT = 1_700_000_000;
const frontierSummary = (): FrontierSummaryPayload => ({
  counts: {
    computed_at: COUNTED_AT,
    frontier: { estimated_total: 12 },
    site_ai_packages: { total: 4, ready: 1, waiting: 1, modifying: 1, unavailable: 1, waiting_apex: 0 },
    authoring_workflows: { unfinished: 0 },
  },
  sweep: { persisted_cursor: 41, sweep_started_at: 1000, fixed_tail: 100, threshold_round: 0, urgency_policy_state: 'steady' },
  runner: { new_lane: { queue_size: 5, in_flight_count: 1, exhausted: false }, recrawl_lane: { queue_size: 2, in_flight_count: 0 } },
  decisions: { percentile: 4, keyword: 2, random: 1, pruned: 9, tier_t1: 3, tier_t2: 2, tier_t3: 2 },
});
const frontierItem = (overrides: Partial<FrontierItem> = {}): FrontierItem => ({
  full_domain_id: 1, apex_domain_id: 1, apex_hostname: 'example.com', site_ai_package_id: 0, discovered_kind: 'page', response_kind: null, processing_completed_count: 0, last_fetch_success_at: null,
  id: 7, url: 'https://example.com/item', score: 3, epistemic: 120, page_percentile: null, best_parent_percentile: 996, frontier_rank: 4, admission_propensity: 1000,
  admitted: false, suppression_reason: null, last_processing_error_kind: null,
  processing_consecutive_failures: 0, last_fetch_error_kind: null, last_http_status: null, ...overrides,
});
const domainItem = (overrides: Partial<DomainItem> = {}): DomainItem => ({
  id: 0, apex_hostname: 'zero.example', status: 'active', site_ai_package_id: 0,
  pending_site_ai_package_id: null, site_ai_package_waiting: false,
  site_ai_package_has_writer: false, blacklisted: false, route_state: 'ready',
  success_count: 1, failure_count: 0, automatic_authoring_count: 0, score: 0, next_threshold: null, ...overrides,
});
const planItem = (overrides: Partial<CrawlPlanItem> = {}): CrawlPlanItem => ({
  id: 19, site_ai_package_id: 31, apex_domain_id: null, task_name: 'refresh-index',
  interval_seconds: 900, enabled: true, schedule_version: 7, next_run_at: null,
  consecutive_failures: 0, last_error: null, ...overrides,
});
const page = <T,>(items: T[]) => ({ items, has_more: false, next_cursor: null });
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
};
const setup = () => {
  const frontier = vi.spyOn(crawlApi, 'frontierPage').mockResolvedValue(page<FrontierItem>([]));
  const summary = vi.spyOn(crawlApi, 'frontierSummary').mockResolvedValue(frontierSummary());
  const domains = vi.spyOn(domainsApi, 'list').mockResolvedValue(page<DomainItem>([]));
  const plans = vi.spyOn(crawlApi, 'plans').mockResolvedValue(page<CrawlPlanItem>([]));
  return { frontier, summary, domains, plans };
};
const renderCrawlPage = () => {
  const queryClient = new QueryClient({ defaultOptions: {
    queries: { retry: false, staleTime: Infinity }, mutations: { retry: false },
  } });
  return { queryClient, ...render(<QueryClientProvider client={queryClient}><ToastProvider><CrawlPage /></ToastProvider></QueryClientProvider>) };
};

afterEach(() => vi.restoreAllMocks());

describe('frontier display counts', () => {
  it('separates the live sweep round from total counts and recomputes only explicitly', async () => {
    const { summary } = setup();
    const { queryClient } = renderCrawlPage();
    expect(await screen.findByText('Cursor 41')).toBeVisible();
    expect(screen.getByText('About 12 URLs')).toBeVisible();
    expect(screen.queryByText(/eligible/)).not.toBeInTheDocument();
    expect(screen.getByText(`Updated ${formatTimestamp(COUNTED_AT)}`)).toBeVisible();
    expect(summary).toHaveBeenCalledTimes(1);
    expect(summary).toHaveBeenLastCalledWith();
    await act(async () => { await queryClient.invalidateQueries({ queryKey: crawlKeys.frontier }); });
    expect(summary).toHaveBeenLastCalledWith();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Refresh counts' }));
    await waitFor(() => expect(summary).toHaveBeenCalledTimes(3));
    expect(summary).toHaveBeenLastCalledWith(true);
  });

  it('shows discovery decisions by tier and reason with the live lanes', async () => {
    setup();
    renderCrawlPage();
    const decisions = await screen.findByLabelText('Frontier decisions');
    expect(within(decisions).getByText('Pruned').nextElementSibling).toHaveTextContent('9');
    expect(within(decisions).getByText('T1').nextElementSibling).toHaveTextContent('3');
    expect(within(decisions).getByText('Cold start').nextElementSibling).toHaveTextContent('0');
    expect(within(decisions).getByText('New lane queued').nextElementSibling).toHaveTextContent('5');
    expect(within(decisions).getByText('Recrawl queued').nextElementSibling).toHaveTextContent('2');
  });

  it('shows that no sweep round has started instead of a cursor', async () => {
    setup().summary.mockResolvedValue({ ...frontierSummary(), sweep: null });
    renderCrawlPage();
    expect(await screen.findByText('No sweep round')).toBeVisible();
    expect(screen.queryByText(/^Cursor /)).not.toBeInTheDocument();
  });

  it.each([true, false])('reports whether Retry actually queued the URL (%s), remaining locked through refresh', async (queued) => {
    const { frontier } = setup();
    const refreshed = deferred<FrontierPagePayload>();
    frontier.mockResolvedValueOnce(page([frontierItem()])).mockReturnValueOnce(refreshed.promise);
    const retry = vi.spyOn(crawlApi, 'retryFrontier').mockResolvedValue({ url_id: 7, queued });
    renderCrawlPage();
    expect(await screen.findByText(/not admitted/i)).toBeVisible();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry https://example.com/item' }));
    expect(await screen.findByText(queued ? 'Queued for processing' : 'Retry state cleared; not queued now')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Retry https://example.com/item' })).toBeDisabled();
    expect(retry).toHaveBeenCalledWith(7);
    await act(async () => { refreshed.resolve(page([frontierItem()])); });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry https://example.com/item' })).toBeEnabled());
  });

  it('rejects an overlong suppression reason before sending it', async () => {
    setup().frontier.mockResolvedValue(page([frontierItem()]));
    vi.spyOn(window, 'prompt').mockReturnValue('x'.repeat(121));
    const suppress = vi.spyOn(crawlApi, 'suppressFrontier');
    renderCrawlPage();
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Suppress https://example.com/item' }));
    expect(await screen.findByText('Suppression reason must be at most 120 characters')).toBeVisible();
    expect(suppress).not.toHaveBeenCalled();
  });

  it('retries a failed append without restarting page one or showing a cached-refetch warning', async () => {
    const { frontier } = setup();
    frontier.mockResolvedValueOnce({ items: [frontierItem()], has_more: true, next_cursor: 7 })
      .mockRejectedValueOnce(new Error('page offline'))
      .mockResolvedValueOnce(page([frontierItem(), frontierItem({ id: 8, url: 'https://example.com/next' })]));
    renderCrawlPage();
    await screen.findByText('https://example.com/item');
    await userEvent.setup().click(screen.getByRole('button', { name: 'URLs · Frontier next page' }));
    expect(await screen.findByText('page offline')).toBeVisible();
    expect(screen.queryByText(/Showing cached data/)).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('https://example.com/next')).toBeVisible();
    expect(screen.getAllByText('https://example.com/item')).toHaveLength(1);
    expect(frontier.mock.calls.map(([params]) => params)).toEqual([{ offset: 0, limit: 25, q: '', match: 'exact' }, { offset: 0, limit: 25, q: '', match: 'exact', cursor: 7 }, { offset: 0, limit: 25, q: '', match: 'exact', cursor: 7 }]);
  });
});

describe('domains', () => {
  it('opens, closes and toggles the named capture panel for apex id 0', async () => {
    setup().domains.mockResolvedValue(page([domainItem()]));
    const captures = vi.spyOn(archiveApi, 'captures').mockResolvedValue(page([
      { kind: 'get' as const, id: '42', url: 'https://zero.example/', final_url: 'https://zero.example/', http_status: null, started_at: COUNTED_AT, finished_at: COUNTED_AT, duration_seconds: 0, url_id: 1, content_type_code: 0, error_kind: null, error_message: null, artifact_id: null },
    ]));
    renderCrawlPage();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Apex domains' }));
    const user = userEvent.setup();
    const view = await screen.findByRole('button', { name: 'View captures for zero.example' });
    await user.click(view);
    expect(await screen.findByText('https://zero.example/')).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Captures' })).toBeVisible();
    expect(screen.getByText(/HTTP n\/a/)).toBeVisible();
    expect(captures).toHaveBeenCalledWith(expect.objectContaining({ apex_domain_id: 0 }), expect.any(AbortSignal));
    expect(view).toHaveAttribute('aria-expanded', 'true');
    await user.click(screen.getByRole('button', { name: 'Close domain captures' }));
    expect(screen.queryByRole('region', { name: 'Captures' })).not.toBeInTheDocument();
    await user.click(view);
    expect(view).toHaveAttribute('aria-expanded', 'true');
    await user.click(view);
    expect(view).toHaveAttribute('aria-expanded', 'false');
  });

  it('shows actual package route state and retains pending package context', async () => {
    setup().domains.mockResolvedValue(page([domainItem({ route_state: 'modifying', site_ai_package_waiting: true, pending_site_ai_package_id: 4 })]));
    renderCrawlPage();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Apex domains' }));
    expect(await screen.findByText('modifying')).toBeVisible();
    expect(screen.getByText('Pending #4')).toBeVisible();
    expect(screen.getByLabelText('Status for zero.example')).toHaveValue('active');
  });

  it('lists blacklisted domains and supports removal but offers no block control', async () => {
    const { domains } = setup();
    domains.mockResolvedValueOnce(page([domainItem({ blacklisted: true, route_state: 'unavailable' })]))
      .mockResolvedValue(page([domainItem()]));
    const unblock = vi.spyOn(domainsApi, 'unblacklist').mockResolvedValue({ id: 0, blacklisted: false });
    renderCrawlPage();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Apex domains' }));
    expect(await screen.findByText('Blacklisted')).toBeVisible();
    expect(screen.queryByRole('button', { name: /^(Block|Add to blacklist)$/ })).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Remove from blacklist' }));
    expect(unblock).toHaveBeenCalledWith(0);
    expect(await screen.findByText('Domain removed from blacklist')).toBeVisible();
    await waitFor(() => expect(screen.queryByText('Blacklisted')).not.toBeInTheDocument());
    expect(screen.getByText('ready')).toBeVisible();
  });

  it('keeps the selected status visible and all domain controls locked until refetch finishes', async () => {
    const { domains } = setup();
    const refreshed = deferred<Awaited<ReturnType<typeof domainsApi.list>>>();
    domains.mockResolvedValueOnce(page([domainItem()])).mockReturnValueOnce(refreshed.promise);
    const saved = deferred<unknown>();
    vi.spyOn(crawlApi, 'updateDomainStatus').mockReturnValue(saved.promise);
    renderCrawlPage();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Apex domains' }));
    const select = await screen.findByLabelText('Status for zero.example');
    await userEvent.setup().selectOptions(select, 'paused');
    expect(select).toHaveValue('paused');
    expect(select).toBeDisabled();
    await act(async () => { saved.resolve({ id: 0, status: 'paused' }); });
    expect(select).toBeDisabled();
    await act(async () => { refreshed.resolve(page([domainItem({ status: 'paused', route_state: 'unavailable' })])); });
    await waitFor(() => expect(select).toBeEnabled());
    expect(select).toHaveValue('paused');
    expect(screen.getByText('unavailable')).toBeVisible();
  });
});

describe('crawl plans', () => {
  it('writes the committed receipt and cancels an older read before exposing the next CAS version', async () => {
    const { plans } = setup();
    const stale = deferred<CrawlPlansPayload>();
    plans.mockResolvedValueOnce(page([planItem()])).mockReturnValueOnce(stale.promise);
    const update = vi.spyOn(crawlApi, 'updatePlan').mockResolvedValueOnce(planItem({ enabled: false, schedule_version: 8 }))
      .mockResolvedValueOnce(planItem({ enabled: true, schedule_version: 9 }));
    const { queryClient } = renderCrawlPage();
    await screen.findByText('refresh-index');
    act(() => { void queryClient.invalidateQueries({ queryKey: crawlKeys.plans }); });
    await userEvent.setup().click(screen.getByRole('button', { name: 'Disable refresh-index' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Enable refresh-index' })).toBeEnabled());
    await act(async () => { stale.resolve(page([planItem()])); });
    expect(screen.getByRole('button', { name: 'Enable refresh-index' })).toBeEnabled();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Enable refresh-index' }));
    await waitFor(() => expect(update).toHaveBeenLastCalledWith(19, { expected_schedule_version: 8, enabled: true }));
    expect(update.mock.calls[0]).toEqual([19, { expected_schedule_version: 7, enabled: false }]);
    expect(plans).toHaveBeenCalledTimes(2);
  });

  it('keeps the table locked after a 409 until the current schedule version arrives', async () => {
    const { plans } = setup();
    const refreshed = deferred<CrawlPlansPayload>();
    plans.mockResolvedValueOnce(page([planItem()])).mockReturnValueOnce(refreshed.promise);
    vi.spyOn(crawlApi, 'updatePlan').mockRejectedValue(new ApiError(409, 'Conflict', 'schedule changed'));
    renderCrawlPage();
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Disable refresh-index' }));
    expect(await screen.findByText('Plan update failed')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Disable refresh-index' })).toBeDisabled();
    await act(async () => { refreshed.resolve(page([planItem({ enabled: false, schedule_version: 9 })])); });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Enable refresh-index' })).toBeEnabled());
    const row = screen.getByText('refresh-index').closest<HTMLElement>('tr')!;
    expect(within(row).getByText('disabled')).toBeVisible();
  });
});
