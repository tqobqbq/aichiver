import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { captureIdFromWire } from '@/shared/api/wire';
import { reviewApi } from '@/features/review/api';
import { ToastProvider } from '@/shared/lib/toast';
import { ReviewPage } from '@/features/review/Page';

const renderReviewPage = () => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Number.POSITIVE_INFINITY },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <ReviewPage />
      </ToastProvider>
    </QueryClientProvider>,
  );
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Capture ID wire contract', () => {
  it.each(['', '00', '01', '-1', '1.0', 1, 9007199254740993])(
    'rejects non-canonical Capture ID %j without coercion',
    (value) => {
      expect(() => captureIdFromWire(value)).toThrow('canonical non-negative decimal string');
    },
  );

  it('accepts the canonical all-zero Capture bit layout', () => {
    expect(captureIdFromWire('0')).toBe('0');
  });

  it('allows signed URL IDs in page-label history', async () => {
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({
      items: [{
        url_id: -1,
        url: 'https://example.com/signed',
        observed_capture_id: null,
        review_reason: 'frontier-candidate',
        evidence_complete: false,
        page_evidence: null,
        page_direct_model: null,
        current_projection: { d: 0, e1: null, v: 0 },
      }],
      has_more: false,
      next_cursor: null,
    });
    const topicHistory = vi.spyOn(reviewApi, 'topicHistory').mockResolvedValue({
      subject: { url_id: -1, url: 'https://example.com/signed' },
      review_item: null,
      items: [],
      authoritative: null,
      latest: null,
      latest_append: null,
      has_more: false,
      next_cursor: null,
    });

    renderReviewPage();
    const user = userEvent.setup();
    const input = await screen.findByLabelText('Open existing subject by ID');
    expect(input).toHaveAttribute('pattern', '-?(0|[1-9][0-9]*)');
    await user.type(input, '-1');
    await user.click(screen.getByRole('button', { name: 'Open history' }));
    await waitFor(() => expect(topicHistory).toHaveBeenCalledWith(-1, null));

  });
});
