import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { overviewApi, overviewKeys } from '@/features/overview/api';
import { OperatorDashboard } from '@/features/overview/OperatorDashboard';
import type { OperatorPayload } from '@/features/overview/types';
import { formatTimestamp } from '@/shared/lib/format';
import { ToastProvider } from '@/shared/lib/toast';

const COUNTED_AT = 1_700_000_000;

const operatorPayload = (): OperatorPayload => ({
  db_schema: { status: 'ready', current_revision: 'abc123', expected_revision: 'abc123', reasons: [] },
  execution_readiness: { reasons: ['execution is ready'] },
  authoring_preflight: { status: 'ready', reasons: [] },
  runtime: { package_runtime: {
    closed: false, cell_target: 4, active_count: 1, blocked_package_ids: [9],
    runs: [{ run_id: 'run-7', package_id: 3, entry: 'router', function_name: 'process_url',
      url: 'https://example.com/', state: 'running', pid: 42 }],
  } },
  counts: {
    computed_at: COUNTED_AT,
    frontier: { estimated_total: 12 },
    site_ai_packages: { total: 4, ready: 1, waiting: 1, modifying: 1, unavailable: 1, waiting_apex: 2 },
    authoring_workflows: { unfinished: 5 },
  },
});

const renderOverview = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return { client, ...render(<QueryClientProvider client={client}><ToastProvider><OperatorDashboard /></ToastProvider></QueryClientProvider>) };
};

const rowValue = (label: string): string | null | undefined =>
  screen.getByText(label).nextElementSibling?.textContent;

const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
};

afterEach(() => vi.restoreAllMocks());

describe('operator overview counts', () => {
  it('shows request state without inventing zero counts', async () => {
    vi.spyOn(overviewApi, 'operator').mockRejectedValue(new Error('offline'));
    renderOverview();
    expect(screen.getByText('Loading')).toBeVisible();
    expect(await screen.findByText('offline')).toBeVisible();
    expect(screen.queryByText('0 URLs')).not.toBeInTheDocument();
    expect(screen.queryByText('Eligible')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Refresh counts' })).not.toBeInTheDocument();
  });

  it('renders exact package states alongside an explicitly estimated URL count', async () => {
    const operator = vi.spyOn(overviewApi, 'operator').mockResolvedValue(operatorPayload());
    renderOverview();
    expect(await screen.findByText('Estimated total')).toBeVisible();
    expect(rowValue('Estimated total')).toBe('12');
    expect(screen.queryByText('Suppressed')).not.toBeInTheDocument();
    expect(screen.queryByText('Failed')).not.toBeInTheDocument();
    expect(rowValue('Packages')).toBe('4 total / 1 ready / 1 waiting / 1 modifying / 1 unavailable');
    expect(rowValue('Waiting apexes')).toBe('2');
    expect(rowValue('Unfinished jobs')).toBe('5');
    expect(screen.getByText('About 12 URLs')).toBeVisible();
    expect(screen.getByText('4 packages')).toBeVisible();
    expect(screen.queryByText('Eligible')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Site AI Packages' })).not.toBeInTheDocument();
    expect(screen.getAllByText(`Updated ${formatTimestamp(COUNTED_AT)}`)).toHaveLength(2);
    expect(operator).toHaveBeenCalledTimes(1);
    expect(operator).toHaveBeenLastCalledWith();
  });

  it('keeps an unavailable estimate distinct from an empty frontier', async () => {
    const payload = operatorPayload();
    payload.counts.frontier.estimated_total = null;
    vi.spyOn(overviewApi, 'operator').mockResolvedValue(payload);
    renderOverview();
    expect(await screen.findByText('URL estimate unavailable')).toBeVisible();
    expect(rowValue('Estimated total')).toBe('Unavailable');
    expect(screen.queryByText('About 0 URLs')).not.toBeInTheDocument();
  });

  it('asks the backend to measure again only on an explicit recompute', async () => {
    const operator = vi.spyOn(overviewApi, 'operator').mockResolvedValue(operatorPayload());
    const { client } = renderOverview();
    await screen.findByText('Estimated total');
    await act(async () => { await client.invalidateQueries({ queryKey: overviewKeys.operator }); });
    expect(operator).toHaveBeenLastCalledWith();
    await userEvent.setup().click(screen.getAllByRole('button', { name: 'Refresh counts' })[0]);
    await waitFor(() => expect(operator).toHaveBeenCalledTimes(3));
    expect(operator).toHaveBeenLastCalledWith(true);
  });

  it('keeps cached facts and exposes a native refetch retry', async () => {
    const operator = vi.spyOn(overviewApi, 'operator').mockResolvedValue(operatorPayload());
    const { client } = renderOverview();
    await screen.findByText('About 12 URLs');
    operator.mockRejectedValueOnce(new Error('refresh offline'));
    await act(async () => { await client.invalidateQueries({ queryKey: overviewKeys.operator }); });
    expect(await screen.findByText('Showing cached data. Refresh failed: refresh offline')).toBeVisible();
    expect(screen.getByText('About 12 URLs')).toBeVisible();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.queryByText(/Refresh failed/)).not.toBeInTheDocument());
    expect(operator).toHaveBeenLastCalledWith();
  });
});

describe('shared Runtime', () => {
  it('shows schema diagnostics and existing runtime facts', async () => {
    const payload = operatorPayload();
    payload.db_schema = { ...payload.db_schema, status: 'not_ready', current_revision: null, reasons: ['Alembic revision is missing'] };
    payload.authoring_preflight = { status: 'not_ready', reasons: ['CLI provider unavailable'] };
    vi.spyOn(overviewApi, 'operator').mockResolvedValue(payload);
    renderOverview();
    expect(await screen.findByText('Alembic revision is missing')).toBeVisible();
    expect(screen.getByText('CLI provider unavailable')).toBeVisible();
    expect(rowValue('Cell target')).toBe('4');
    expect(rowValue('Active runs')).toBe('1');
    expect(rowValue('Blocked packages')).toBe('#9');
    expect(screen.getByText(/run-7 · running · PID 42/)).toBeVisible();
  });

  it.each([true, false])('stops an existing run and waits for fresh live facts (stopped=%s)', async (stopped) => {
    const refreshed = deferred<OperatorPayload>();
    const operator = vi.spyOn(overviewApi, 'operator').mockResolvedValueOnce(operatorPayload()).mockReturnValueOnce(refreshed.promise);
    const stop = vi.spyOn(overviewApi, 'stopRun').mockResolvedValue({ run_id: 'run-7', stopped });
    renderOverview();
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Stop run run-7' }));
    expect(stop).toHaveBeenCalledTimes(1);
    expect(stop.mock.calls[0][0]).toBe('run-7');
    expect(screen.getByRole('button', { name: 'Stop run run-7' })).toBeDisabled();
    const payload = operatorPayload();
    payload.runtime.package_runtime.runs = [];
    payload.runtime.package_runtime.active_count = 0;
    await act(async () => { refreshed.resolve(payload); });
    expect(await screen.findByText('No active script runs')).toBeVisible();
    expect(screen.getByText(stopped ? 'Script run stopped' : 'Script run is no longer active')).toBeVisible();
    expect(screen.getByText('Stopping does not undo effects that already occurred.')).toBeVisible();
    expect(operator).toHaveBeenLastCalledWith();
  });

  it('reports a stop failure without discarding the run', async () => {
    vi.spyOn(overviewApi, 'operator').mockResolvedValue(operatorPayload());
    vi.spyOn(overviewApi, 'stopRun').mockRejectedValue(new Error('cancel unavailable'));
    renderOverview();
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Stop run run-7' }));
    expect(await screen.findByText('Could not stop script run')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Stop run run-7' })).toBeEnabled();
  });
});
