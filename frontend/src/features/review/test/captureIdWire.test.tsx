import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { detail, mockReview, page, renderPage } from './fixtures';

afterEach(() => vi.restoreAllMocks());

describe('review subject and Capture identity', () => {
  it('rejects exponent notation in lookup while accepting a signed URL ID', async () => {
    const { details } = mockReview();
    renderPage();
    const user = userEvent.setup();
    const input = await screen.findByLabelText('Open existing subject by ID');
    await user.type(input, '1e3');
    await user.click(screen.getByRole('button', { name: 'Open label' }));
    expect(details).not.toHaveBeenCalled();
    await user.clear(input);
    await user.type(input, '-1');
    await user.click(screen.getByRole('button', { name: 'Open label' }));
    await waitFor(() => expect(details.mock.calls).toEqual([[-1]]));
  });

  it('submits the authoritative Capture decimal string without numeric coercion', async () => {
    const item = { ...page(1), observed_capture_id: '9007199254740993' };
    const { details, save } = mockReview([item]);
    details.mockResolvedValue(detail(item));
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: /^weak$/ }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      url_id: 1, observed_capture_id: '9007199254740993', label: 'weak', discovery: 'unknown',
    }));
  });
});
