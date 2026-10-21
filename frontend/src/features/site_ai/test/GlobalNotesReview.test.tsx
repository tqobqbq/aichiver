import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { siteAiApi } from '@/features/site_ai/api';
import { GlobalNotesReview } from '@/features/site_ai/components/GlobalNotesReview';
import { ToastProvider } from '@/shared/lib/toast';

afterEach(() => vi.restoreAllMocks());

const renderReviews = () => render(
  <QueryClientProvider client={new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })}>
    <ToastProvider><GlobalNotesReview /></ToastProvider>
  </QueryClientProvider>,
);

describe('independent global notes review', () => {
  it.each([true, false])('reviews complete notes without selecting a package (approve=%s)', async (approve) => {
    const review = { job_id: 7, turn_id: 'generation-turn-2', diff: '-Old notes\n+New notes\n', conflicted: false, revision: 0 };
    let pending = true;
    vi.spyOn(siteAiApi, 'globalNotesReviews').mockImplementation(async () => ({ items: pending ? [review] : [] }));
    const mutation = vi.spyOn(siteAiApi, approve ? 'approveGlobalNotes' : 'rejectGlobalNotes')
      .mockImplementation(async () => {
        pending = false;
        return {
          job_id: 7, turn_id: review.turn_id,
          decision: approve ? 'approved' : 'rejected', changed: approve,
        };
      });
    const packageReview = vi.spyOn(siteAiApi, 'reviewJob');
    renderReviews();
    const user = userEvent.setup();

    const diff = await screen.findByLabelText('GLOBAL_NOTES diff for workflow #7');
    expect(diff.textContent).toBe(review.diff);
    await user.click(screen.getByRole('button', { name: approve ? 'Approve notes' : 'Reject notes' }));

    await waitFor(() => expect(mutation).toHaveBeenCalledWith(7, review.turn_id, review.revision));
    expect(await screen.findByText('No notes awaiting review')).toBeVisible();
    expect(packageReview).not.toHaveBeenCalled();
  });

  it('refreshes a conflicting diff and sends the revision the user reviewed', async () => {
    const original = { job_id: 7, turn_id: 'turn', diff: '-Old\n+Candidate\n', conflicted: false, revision: 0 };
    const refreshed = { ...original, diff: '-Concurrent\n+Candidate\n', conflicted: true, revision: 1 };
    let current = original;
    vi.spyOn(siteAiApi, 'globalNotesReviews').mockImplementation(async () => ({ items: [current] }));
    const approve = vi.spyOn(siteAiApi, 'approveGlobalNotes')
      .mockImplementationOnce(async () => {
        current = refreshed;
        throw new Error('Global notes changed');
      })
      .mockResolvedValue({ job_id: 7, turn_id: 'turn', decision: 'approved', changed: true });
    renderReviews();
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: 'Approve notes' }));
    await waitFor(() => expect(screen.getByLabelText('GLOBAL_NOTES diff for workflow #7').textContent).toBe(refreshed.diff));
    expect(screen.getByText(/检测到并发修改/)).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Approve notes' }));
    expect(approve).toHaveBeenNthCalledWith(1, 7, 'turn', 0);
    expect(approve).toHaveBeenNthCalledWith(2, 7, 'turn', 1);
  });
});
