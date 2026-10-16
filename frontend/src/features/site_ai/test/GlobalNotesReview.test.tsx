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
    const review = { job_id: 7, turn_id: 'generation-turn-2', diff: '-Old notes\n+New notes\n' };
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

    await waitFor(() => expect(mutation).toHaveBeenCalledWith(7, review.turn_id));
    expect(await screen.findByText('No notes awaiting review')).toBeVisible();
    expect(packageReview).not.toHaveBeenCalled();
  });
});
