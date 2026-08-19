import { render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { StatusGrid } from '@/features/overview/StatusGrid';

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    {children}
  </QueryClientProvider>
);

const jsonResponse = (payload: unknown): Response =>
  new Response(JSON.stringify(payload), { status: 200, headers: { 'content-type': 'application/json' } });

afterEach(() => {
  vi.restoreAllMocks();
});

describe('StatusGrid', () => {
  it('renders each runtime plane independently from platform readiness', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/api/readiness') {
        return jsonResponse({
          execution_readiness: { profile: 'aichiver-execution-readiness-v1', plane: 'execution', status: 'not_ready', reasons: ['platform storage is unavailable'] },
          runtime_slots: {
            profile: 'aichiver-runtime-slots-v1',
            execution: { plane: 'execution', state: 'ready', available: true, ready: true },
            learning: { plane: 'learning', state: 'ready', available: true, ready: false, disabled: true },
            governance: { plane: 'governance', state: 'ready', available: true, ready: false, degraded: true },
            authoring: { plane: 'authoring', state: 'unavailable', available: false, ready: false },
          },
          authoring_preflight: {
            status: 'not_ready',
            reasons: ['CLI agent provider is unavailable'],
            provider: { status: 'not_ready', provider_name: 'codex', transport: 'cli' },
          },
          search: { capture_count: 12, metadata_search_visible: true, content_search_enabled: false, ranking_visible: true },
          governance: {
            active_package_count: 3,
            updating_package_count: 2,
            waiting_apex_count: 1,
            unfinished_job_count: 4,
          },
        });
      }
      if (url === '/api/frontier/summary') {
        return jsonResponse({
          eligible_count: 4,
          failed_count: 1,
          suppressed_count: 2,
          total_count: 7,
          sweep: { persisted_cursor: 5 },
        });
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    render(<StatusGrid />, { wrapper });

    await waitFor(() => {
      expect(screen.getByText('platform storage is unavailable')).toBeInTheDocument();
    });

    const execution = within(screen.getByLabelText('Execution status'));
    expect(execution.getByText('Execution runtime')).toBeInTheDocument();
    expect(execution.getByText('ready')).toBeInTheDocument();
    expect(execution.getByText('Execution readiness')).toBeInTheDocument();
    expect(execution.getByText('not ready')).toBeInTheDocument();
    expect(execution.getByText('12 captures')).toBeInTheDocument();
    expect(execution.getByText('metadata only / ranked search visible')).toBeInTheDocument();
    expect(execution.getByText('4 ready')).toBeInTheDocument();
    expect(execution.getByText('7 total / 1 failed / 2 suppressed / sweep cursor 5')).toBeInTheDocument();

    const learning = within(screen.getByLabelText('Learning status'));
    expect(learning.getByText('Learning runtime')).toBeInTheDocument();
    expect(learning.getByText('disabled')).toBeInTheDocument();

    const governance = within(screen.getByLabelText('Governance status'));
    expect(governance.getByText('Governance runtime')).toBeInTheDocument();
    expect(governance.getByText('degraded')).toBeInTheDocument();
    expect(governance.getByText('3 active')).toBeInTheDocument();
    expect(governance.getByText('2 updating / 1 waiting apex / 4 unfinished jobs')).toBeInTheDocument();

    const authoring = within(screen.getByLabelText('Authoring status'));
    expect(authoring.getByText('Authoring runtime')).toBeInTheDocument();
    expect(authoring.getByText('unavailable')).toBeInTheDocument();
    expect(authoring.getByText('Authoring preflight')).toBeInTheDocument();
    expect(authoring.getAllByText('not ready')).toHaveLength(2);
    expect(authoring.getByText('CLI agent provider is unavailable')).toBeInTheDocument();
    expect(authoring.getByText('codex / cli')).toBeInTheDocument();
  });

  it('shows unavailable cards when the readiness endpoint fails', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url === '/api/readiness') {
        return new Response('boom', { status: 500, statusText: 'Internal Server Error' });
      }
      return jsonResponse({ eligible_count: 0, failed_count: 0, suppressed_count: 0, total_count: 0, sweep: {} });
    });

    render(<StatusGrid />, { wrapper });

    await waitFor(() => {
      expect(screen.getAllByText('unavailable').length).toBeGreaterThanOrEqual(4);
    });
  });
});
