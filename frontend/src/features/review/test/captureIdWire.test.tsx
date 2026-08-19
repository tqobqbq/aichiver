import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { captureIdFromWire } from '@/shared/api/wire';
import { reviewApi } from '@/features/review/api';
import { ToastProvider } from '@/shared/lib/toast';
import { ReviewPage } from '@/features/review/Page';

const firstCaptureId = '9007199254740992';
const secondCaptureId = '9007199254740993';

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

  it('allows signed URL IDs in history while Capture history stays non-negative', async () => {
    vi.spyOn(reviewApi, 'specs').mockResolvedValue({
      items: [{
        kind: 'capture_quality',
        label: 'Capture Quality',
        subjects: ['get_capture'],
        vocabulary: ['good', 'bad'],
      }],
    });
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({
      items: [{ url_id: -1, url: 'https://example.com/signed' }],
      has_more: false,
      next_cursor: null,
    });
    vi.spyOn(reviewApi, 'queue').mockResolvedValue({
      kind: 'capture_quality',
      subject_kind: 'get_capture',
      vocabulary: ['good', 'bad'],
      items: [],
      has_more: false,
      next_cursor: null,
    });
    const topicHistory = vi.spyOn(reviewApi, 'topicHistory').mockResolvedValue({
      items: [],
      latest: null,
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

    await user.click(screen.getByRole('tab', { name: 'Capture Quality' }));
    expect(screen.getByLabelText('Open existing subject by ID')).toHaveAttribute(
      'pattern',
      '[0-9]+',
    );
  });

  it('keeps adjacent Capture IDs above 2^53 distinct through review selection and writes', async () => {
    vi.spyOn(reviewApi, 'specs').mockResolvedValue({
      items: [{
        kind: 'capture_quality',
        label: 'Capture Quality',
        subjects: ['get_capture'],
        vocabulary: ['good', 'bad'],
      }],
    });
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(reviewApi, 'queue').mockResolvedValue({
      kind: 'capture_quality',
      subject_kind: 'get_capture',
      vocabulary: ['good', 'bad'],
      items: [
        { id: firstCaptureId, url: 'https://example.com/first' },
        { id: secondCaptureId, url: 'https://example.com/second' },
      ],
      has_more: false,
      next_cursor: null,
    });
    const appendLabel = vi.spyOn(reviewApi, 'label').mockResolvedValue({});
    const labelHistory = vi.spyOn(reviewApi, 'history').mockResolvedValue({
      items: [],
      latest: null,
      has_more: false,
      next_cursor: null,
    });

    renderReviewPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('tab', { name: 'Capture Quality' }));

    const selector = await screen.findByRole('combobox', { name: 'Review item' });
    expect(screen.getByRole('option', { name: new RegExp(firstCaptureId) })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: new RegExp(secondCaptureId) })).toBeInTheDocument();
    await user.selectOptions(selector, secondCaptureId);
    await user.click(screen.getByRole('button', { name: 'good' }));

    await waitFor(() => expect(appendLabel).toHaveBeenCalledWith(expect.objectContaining({
      subject_kind: 'get_capture',
      subject_id: secondCaptureId,
    })));
    await waitFor(() => expect(labelHistory).toHaveBeenCalledWith(
      'capture_quality',
      'get_capture',
      secondCaptureId,
      null,
    ));
  });
});
