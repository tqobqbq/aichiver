import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { overviewApi } from '@/features/overview/api';
import { OverviewPage } from '@/features/overview/Page';
import type { OperatorPayload } from '@/features/overview/types';
import { formatTimestamp } from '@/shared/lib/format';

const COUNTED_AT = 1_700_000_000;

const operatorPayload = (): OperatorPayload => ({
  schema: { status: 'ready', revision: 'abc123', expected_revision: 'abc123' },
  execution_readiness: { status: 'ready', reasons: [] },
  counts: {
    computed_at: COUNTED_AT,
    frontier: { total: 12, eligible: 9, suppressed: 2, failed: 1 },
    site_ai_packages: { total: 4, active: 3, updating: 1, waiting_apex: 2 },
    llm_jobs: { unfinished: 5 },
  },
  site_ai: {
    packages: [
      { id: 3, status: 'active', current_binding_count: 1, pending_binding_count: 0 },
    ],
  },
});

const renderOverview = () => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <OverviewPage />
  </QueryClientProvider>,
);

const rowValue = (label: string): string | null | undefined =>
  screen.getByText(label).nextElementSibling?.textContent;

afterEach(() => vi.restoreAllMocks());

describe('operator overview counts', () => {
  it('shows request state without inventing zero counts', async () => {
    vi.spyOn(overviewApi, 'operator').mockRejectedValue(new Error('offline'));

    renderOverview();

    expect(screen.getByText('Loading operator overview…')).toBeVisible();
    expect(screen.queryByText('0 ready')).not.toBeInTheDocument();
    expect(await screen.findByText('Operator overview failed to load: offline')).toBeVisible();
    expect(screen.queryByText('Eligible')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Recompute' })).not.toBeInTheDocument();
  });

  it('renders the shared counts envelope beside the instant the backend measured it', async () => {
    const operator = vi.spyOn(overviewApi, 'operator').mockResolvedValue(operatorPayload());

    renderOverview();

    expect(await screen.findByText('Eligible')).toBeVisible();
    expect(rowValue('Total')).toBe('12');
    expect(rowValue('Eligible')).toBe('9');
    expect(rowValue('Suppressed')).toBe('2');
    expect(rowValue('Failed')).toBe('1');
    expect(rowValue('Packages')).toBe('4 total / 3 active / 1 updating');
    expect(rowValue('Waiting apexes')).toBe('2');
    expect(rowValue('Unfinished jobs')).toBe('5');
    expect(rowValue('package #3')).toBe('active / 1 current / 0 pending');
    expect(screen.getByText('9 ready')).toBeVisible();
    expect(screen.getByText('4 packages')).toBeVisible();

    // The counts carry the backend's measurement time, not the fetch time.
    expect(screen.getAllByText(`Counted ${formatTimestamp(COUNTED_AT)}`)).toHaveLength(2);
    expect(operator).toHaveBeenCalledTimes(1);
    expect(operator).toHaveBeenLastCalledWith();
  });

  it('asks the backend to measure again only on an explicit recompute', async () => {
    const operator = vi.spyOn(overviewApi, 'operator').mockResolvedValue(operatorPayload());
    renderOverview();
    await screen.findByText('Eligible');

    await userEvent.setup().click(screen.getAllByRole('button', { name: 'Recompute' })[0]);

    await waitFor(() => expect(operator).toHaveBeenCalledTimes(2));
    expect(operator).toHaveBeenLastCalledWith(true);
  });
});
