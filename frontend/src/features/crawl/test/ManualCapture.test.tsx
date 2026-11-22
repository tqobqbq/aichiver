import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { crawlApi, crawlKeys } from '@/features/crawl/api';
import { ManualCapture } from '@/features/crawl/components/ManualCapture';
import type { CaptureExecuteResult } from '@/features/crawl/types';
import { ApiError } from '@/shared/api/client';
import { ToastProvider } from '@/shared/lib/toast';

const URL = 'https://example.com/item';
const COUNTED_AT = 1_700_000_000;
const receipt = (overrides: Partial<CaptureExecuteResult> = {}): CaptureExecuteResult => ({
  request_id: 42, url: URL, status: 'pending', ...overrides,
});
const renderCapture = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } } });
  return { client, ...render(<QueryClientProvider client={client}><ToastProvider><ManualCapture /></ToastProvider></QueryClientProvider>) };
};
const advance = (milliseconds: number) => act(async () => { await vi.advanceTimersByTimeAsync(milliseconds); });
const submit = () => {
  fireEvent.change(screen.getByLabelText('URL'), { target: { value: URL } });
  fireEvent.click(screen.getByRole('button', { name: 'Capture' }));
};

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('saved manual requests', () => {
  it('polls pending and running POST receipts every 2500ms without resubmission, then freezes the terminal receipt', async () => {
    vi.useFakeTimers();
    const capture = vi.spyOn(crawlApi, 'capture').mockResolvedValue(receipt());
    const status = vi.spyOn(crawlApi, 'captureRequest')
      .mockResolvedValueOnce(receipt({ error: null }))
      .mockResolvedValueOnce(receipt({ status: 'running' }))
      .mockResolvedValue(receipt({ status: 'completed' }));
    const { client } = renderCapture();
    fireEvent.click(screen.getByRole('button', { name: 'POST' }));
    fireEvent.change(screen.getByLabelText('Request body'), { target: { value: 'saved body' } });
    submit();
    await advance(1);
    expect(screen.getByText('Capture queued')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Request pending' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: /Check request/ })).not.toBeInTheDocument();
    expect(status).not.toHaveBeenCalled();

    await advance(2500);
    expect(status).toHaveBeenCalledTimes(1);
    expect(screen.getAllByText('Capture queued')).toHaveLength(1);
    await advance(2500);
    expect(status).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Capture in progress')).toBeVisible();
    await advance(2500);
    expect(status).toHaveBeenCalledTimes(3);
    expect(screen.getByText('Processing completed')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Capture' })).toBeEnabled();
    await act(async () => { await client.invalidateQueries({ queryKey: crawlKeys.all }); });
    await advance(10_000);
    expect(status).toHaveBeenCalledTimes(3);
    expect(capture).toHaveBeenCalledTimes(1);
    expect(capture).toHaveBeenCalledWith(URL, null, { method: 'post', body: 'saved body', contentType: 'application/json' });
  });

  it.each(['submit', 'status'] as const)('uses the completed %s receipt for replay without fetching capture details', async (source) => {
    vi.useFakeTimers();
    const completed = receipt({ status: 'completed', capture_kind: 'get', capture_id: '9007199254740993', finished_at: COUNTED_AT });
    const capture = vi.spyOn(crawlApi, 'capture').mockResolvedValue(source === 'submit' ? completed : receipt());
    const status = vi.spyOn(crawlApi, 'captureRequest').mockResolvedValue(completed);
    const fetch = vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('No extra HTTP requests expected'));
    renderCapture();
    submit();
    await advance(1);
    if (source === 'status') await advance(2500);
    expect(screen.getByText('Capture completed')).toBeVisible();
    expect(screen.getByRole('link', { name: 'Open archived replay' })).toHaveAttribute('href', `/render/${COUNTED_AT}/${URL}`);
    expect(fetch).not.toHaveBeenCalled();
    expect(capture).toHaveBeenCalledTimes(1);
    expect(status).toHaveBeenCalledTimes(source === 'status' ? 1 : 0);
  });

  it.each(['failed', 'indeterminate', 'settlement_failed'])('stops polling a %s receipt without retrying the request', async (statusValue) => {
    vi.useFakeTimers();
    const capture = vi.spyOn(crawlApi, 'capture').mockResolvedValue(receipt());
    const status = vi.spyOn(crawlApi, 'captureRequest').mockResolvedValue(receipt({ status: statusValue, error: 'saved failure' }));
    renderCapture();
    submit();
    await advance(1);
    await advance(2500);
    expect(screen.getByText('Processing failed')).toBeVisible();
    expect(screen.getByText('saved failure')).toBeVisible();
    await advance(10_000);
    expect(status).toHaveBeenCalledTimes(1);
    expect(capture).toHaveBeenCalledTimes(1);
  });

  it('retains the failed non-2xx receipt instead of the preceding successful result', async () => {
    const failure = receipt({ request_id: 43, status: 'failed', error: 'network_error: unreachable' });
    const capture = vi.spyOn(crawlApi, 'capture')
      .mockResolvedValueOnce(receipt({ status: 'completed', capture_kind: 'get', capture_id: '7', finished_at: COUNTED_AT }))
      .mockRejectedValueOnce(new ApiError(502, 'Bad Gateway', 'capture failed', failure));
    const status = vi.spyOn(crawlApi, 'captureRequest');
    const { client } = renderCapture();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('URL'), URL);
    await user.click(screen.getByRole('button', { name: 'Capture' }));
    expect(await screen.findByRole('link', { name: 'Open archived replay' })).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Capture' }));
    expect(await screen.findByText('Processing failed')).toBeVisible();
    expect(screen.getByText('Request #43 · https://example.com/item')).toBeVisible();
    expect(screen.getByText('network_error: unreachable')).toBeVisible();
    expect(screen.queryByRole('link', { name: 'Open archived replay' })).not.toBeInTheDocument();
    expect(client.getQueryData(crawlKeys.captureRequest(43))).toEqual(failure);
    expect(status).not.toHaveBeenCalled();
    expect(capture).toHaveBeenCalledTimes(2);
  });

  it('keeps a saved pending receipt visible when status refresh fails and retries only its GET', async () => {
    vi.useFakeTimers();
    const capture = vi.spyOn(crawlApi, 'capture').mockResolvedValue(receipt());
    const status = vi.spyOn(crawlApi, 'captureRequest').mockRejectedValueOnce(new Error('status offline')).mockResolvedValue(receipt({ status: 'completed' }));
    renderCapture();
    submit();
    await advance(1);
    await advance(2500);
    expect(screen.getByText('Showing cached data. Refresh failed: status offline')).toBeVisible();
    expect(screen.getByText('Request #42 · https://example.com/item')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await advance(1);
    expect(screen.getByText('Processing completed')).toBeVisible();
    expect(status).toHaveBeenCalledTimes(2);
    expect(capture).toHaveBeenCalledTimes(1);
  });

  it('shows errors without a saved request as submission failures', async () => {
    vi.spyOn(crawlApi, 'capture').mockRejectedValue(new ApiError(413, 'Payload Too Large', 'POST body exceeds 1 MiB'));
    const status = vi.spyOn(crawlApi, 'captureRequest');
    renderCapture();
    await userEvent.setup().type(screen.getByLabelText('URL'), URL);
    await userEvent.setup().click(screen.getByRole('button', { name: 'Capture' }));
    expect(await screen.findByText('Capture failed')).toBeVisible();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Capture' })).toBeEnabled());
    expect(status).not.toHaveBeenCalled();
  });
});
