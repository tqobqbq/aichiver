import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { siteAiApi, siteAiKeys } from '../api';
import { SiteAiWorkspace } from '../Workspace';
import type { SiteAiJob } from '../types';
import { domainKeys, domainsApi } from '@/shared/api/domains';
import { ToastProvider } from '@/shared/lib/toast';

const job: SiteAiJob = {
  llm_job_id: 11,
  job_id: 7, conversation_id: 3, apex_domain_id: 1, target_package_id: 2, operation: 'repair', state: 'generating',
  review_instruction: null, candidate_commit_oid: null, claim_epoch: 3, generation_scene: 'initial_generation',
  review_rounds: 0, manual_review_required: false, review_owner: null, resumable: false,
  apex_bindings: [], resolution: null, wait_for_apex_id: null, allowed_actions: ['cancel'],
};
const setup = (item = job) => {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const response = { items: [item], has_more: false, next_cursor: null };
  const load = vi.spyOn(siteAiApi, 'jobs').mockResolvedValue(response);
  const detail = vi.spyOn(siteAiApi, 'job').mockResolvedValue({ ...item, runtime_error: null });
  const notes = vi.spyOn(siteAiApi, 'globalNotesReviews').mockResolvedValue({ items: [] });
  const policy = vi.spyOn(siteAiApi, 'authoringPolicy').mockResolvedValue({ success_weight: 5, failure_weight: 1, thresholds: [], global_notes_auto: true });
  const domains = vi.spyOn(domainsApi, 'list').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
  const packages = vi.spyOn(siteAiApi, 'packages').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
  const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
  const view = render(<QueryClientProvider client={queryClient}><ToastProvider><SiteAiWorkspace /></ToastProvider></QueryClientProvider>);
  return { ...view, queryClient, response, load, detail, invalidate, notes, policy, domains, packages };
};

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

it('refreshes related facts only after changed jobs, without cascading identical results', async () => {
  const mock = setup();
  await screen.findByText('#7 · repair');
  await waitFor(() => expect(mock.detail).toHaveBeenCalledTimes(1));
  expect(mock.invalidate).not.toHaveBeenCalled();
  expect(mock.domains).toHaveBeenCalledTimes(1);
  expect(mock.packages).toHaveBeenCalledTimes(1);

  mock.load.mockResolvedValue(structuredClone(mock.response));
  await act(() => mock.queryClient.refetchQueries({ queryKey: siteAiKeys.jobLists }));
  expect(mock.load).toHaveBeenCalledTimes(2);
  expect(mock.invalidate).not.toHaveBeenCalled();
  expect(mock.detail).toHaveBeenCalledTimes(1);

  mock.load.mockResolvedValue({ ...mock.response, items: [{ ...job, state: 'succeeded', allowed_actions: [] }] });
  await act(() => mock.queryClient.refetchQueries({ queryKey: siteAiKeys.jobLists }));
  await waitFor(() => expect(mock.invalidate).toHaveBeenCalledTimes(3));
  expect(mock.invalidate).toHaveBeenCalledWith({ queryKey: domainKeys.all });
  expect(mock.invalidate).toHaveBeenCalledWith({ queryKey: siteAiKeys.packages });
  expect(mock.invalidate).toHaveBeenCalledWith({ queryKey: siteAiKeys.globalNotesReviews });
  await waitFor(() => expect(mock.detail).toHaveBeenCalledTimes(2));
  expect(mock.policy).toHaveBeenCalledTimes(1);
  expect(mock.notes).toHaveBeenCalledTimes(2);
});

it('polls automatic review facts but not diagnostics or notes, then stops at terminal state', async () => {
  vi.useFakeTimers();
  const mock = setup({ ...job, state: 'awaiting_review', review_owner: 'automatic' });
  await act(async () => { await vi.advanceTimersByTimeAsync(20); });
  expect(mock.load).toHaveBeenCalledTimes(1);
  expect(mock.detail).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
  expect(mock.load).toHaveBeenCalledTimes(2);
  expect(mock.detail).toHaveBeenCalledTimes(1);
  expect(mock.notes).toHaveBeenCalledTimes(1);
  mock.load.mockResolvedValue({ ...mock.response, items: [{ ...job, state: 'succeeded', review_owner: null, allowed_actions: [] }] });
  await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
  expect(mock.load).toHaveBeenCalledTimes(3);
  expect(mock.detail).toHaveBeenCalledTimes(2);
  expect(mock.notes).toHaveBeenCalledTimes(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
  expect(mock.load).toHaveBeenCalledTimes(3);
  expect(mock.notes).toHaveBeenCalledTimes(2);
  mock.unmount();
  mock.queryClient.clear();
});

it('keeps cached jobs and selection visible after a list refresh failure', async () => {
  const mock = setup({ ...job, state: 'failed', allowed_actions: [] });
  await screen.findByText('Workflow #7');
  mock.load.mockRejectedValue(new Error('jobs temporarily unavailable'));
  await act(() => mock.queryClient.refetchQueries({ queryKey: siteAiKeys.jobLists }));
  expect(await screen.findByText(/Showing cached data.*jobs temporarily unavailable/)).toBeVisible();
  expect(screen.getByText('Workflow #7')).toBeVisible();
  expect(screen.getByRole('button', { name: /#7 · repair/ })).toHaveAttribute('aria-current', 'true');
});
