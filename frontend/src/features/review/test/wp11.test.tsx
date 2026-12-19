import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { reviewApi, reviewKeys } from '../api';
import { PageLabelActions } from '../components/PageLabelActions';
import type { LearningStatusPayload, TermCandidatesPayload, TopicCurrentLabelPayload, TopicLabelRecord, TopicReviewQueuePayload } from '../types';
import { ApiError } from '@/shared/api/client';
import { batchResult, deferred, detail, mockReview, page, record, renderPage, termCandidate, termCandidates } from './fixtures';

const currentSection = () => screen.getByRole('heading', { name: 'Current Label' }).closest('section') as HTMLElement;
const lookup = async (user: ReturnType<typeof userEvent.setup>, urlId: number) => {
  const input = screen.getByLabelText('Open existing subject by ID');
  await user.clear(input);
  await user.type(input, String(urlId));
  await user.click(screen.getByRole('button', { name: 'Open label' }));
};

afterEach(() => vi.restoreAllMocks());

describe('page review evidence and shared detail', () => {
  it('orders loaded pages by strong relevance or useful links only outside blind mode', async () => {
    const { queue } = mockReview([page(1), page(2), page(3)]);
    queue.mockImplementation(async (_cursor, _limit, predictions) => ({
      items: [
        { url_id: 1, url: page(1).url, ...(predictions ? { strong: null, discovery: null } : {}) },
        { url_id: 2, url: page(2).url, ...(predictions ? { strong: 0.8, discovery: 0.1 } : {}) },
        { url_id: 3, url: page(3).url, ...(predictions ? { strong: 0.2, discovery: 0.9 } : {}) },
      ], has_more: false, next_cursor: null,
    }));
    renderPage();
    const user = userEvent.setup();
    await screen.findByText('page-1 readable archive content');
    expect(screen.getByText('Any relevance')).toBeVisible();
    expect(screen.getByText('Expected score')).toBeVisible();
    expect(screen.getByText('Keyword score')).toBeVisible();
    await user.selectOptions(screen.getByLabelText('Order loaded pages'), 'strong');
    await screen.findByText('page-2 readable archive content');
    expect(queue).toHaveBeenLastCalledWith(null, 25, true);
    await user.selectOptions(screen.getByLabelText('Order loaded pages'), 'discovery');
    await screen.findByText('page-3 readable archive content');
    expect(queue).toHaveBeenCalledTimes(2);
    await user.click(screen.getByLabelText('Blind mode'));
    expect(screen.queryByLabelText('Order loaded pages')).not.toBeInTheDocument();
    expect(screen.queryByText('Useful links')).not.toBeInTheDocument();
    expect(screen.queryByText('Keyword score')).not.toBeInTheDocument();
    expect(screen.getByText(/\[NAV\] flags possible navigation/)).toBeVisible();
  });

  it('keeps every loaded cursor page when switching from queue order to ranking and back', async () => {
    const { queue } = mockReview();
    queue.mockImplementation(async (cursor, _limit, predictions) => ({
      items: (cursor ? [3, 4] : [1, 2]).map((id) => ({
        url_id: id, url: page(id).url, ...(predictions ? { strong: id / 5, discovery: 1 - id / 5 } : {}),
      })),
      has_more: !cursor, next_cursor: cursor ? null : 'second',
    }));
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Load more pages' }));
    await screen.findByText('4 loaded');
    const order = screen.getByLabelText('Order loaded pages');
    await user.selectOptions(order, 'strong');
    await screen.findByText('page-4 readable archive content');
    expect(queue).toHaveBeenLastCalledWith('second', 25, true);
    expect(within(screen.getByLabelText('Review item')).getAllByRole('option')).toHaveLength(4);
    await user.selectOptions(order, 'score');
    await screen.findByText('page-1 readable archive content');
    expect(screen.getByText('4 loaded')).toBeVisible();
    expect(queue).toHaveBeenCalledTimes(4);
  });

  it('shares current-label evidence with the card and prefetches only the next item', async () => {
    const { details, queue, save } = mockReview([page(1), page(2), page(3)]);
    renderPage();
    const user = userEvent.setup();
    await screen.findByText('page-1 readable archive content');
    await waitFor(() => expect(details.mock.calls.map(([id]) => id)).toEqual([1, 2]));
    await user.click(screen.getByRole('button', { name: 'Current label' }));
    await screen.findByRole('button', { name: 'Correct to strong' });
    expect(details.mock.calls.filter(([id]) => id === 1)).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: /^abstain$/ }));
    await screen.findByText('page-2 readable archive content');
    await waitFor(() => expect(details.mock.calls.map(([id]) => id)).toEqual([1, 2, 3]));
    expect(save).not.toHaveBeenCalled();
    expect(queue).toHaveBeenCalledTimes(1);
    expect(within(currentSection()).getByRole('link')).toHaveTextContent('URL #1');
  });

  it('blocks every decision while detail is pending or failed, then allows only local abstain for incomplete evidence', async () => {
    const { details, queue, save } = mockReview([page(1)]);
    const pending = deferred<TopicCurrentLabelPayload>();
    details.mockReturnValueOnce(pending.promise);
    renderPage();
    const user = userEvent.setup();
    await waitFor(() => expect(details).toHaveBeenCalledWith(1));
    expect(screen.queryByRole('button', { name: /^abstain$/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Correct to strong' })).not.toBeInTheDocument();
    await user.keyboard('1234swia');
    expect(save).not.toHaveBeenCalled();
    await act(async () => pending.reject(new Error('Evidence read failed')));
    expect(await screen.findByText('Evidence read failed')).toBeVisible();
    await user.keyboard('4a');
    expect(screen.queryByText('Abstained; moved to next page')).not.toBeInTheDocument();
    details.mockResolvedValue(detail({ ...page(1), observed_capture_id: null, evidence_complete: false, page_evidence: null }));
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('button', { name: /^strong$/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: /^weak$/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: /^irrelevant$/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: /^abstain$/ })).toBeEnabled();
    await user.click(screen.getByRole('button', { name: /^abstain$/ }));
    expect(await screen.findByText('Abstained; moved to next page')).toBeVisible();
    expect(within(currentSection()).getByRole('link')).toHaveTextContent('URL #1');
    expect(screen.getByRole('button', { name: 'Correct to abstain' })).toBeDisabled();
    expect(save).not.toHaveBeenCalled();
    expect(queue).toHaveBeenCalledTimes(1);
  });

  it('keeps cached evidence visible but disables clicks and hotkeys after a failed refresh', async () => {
    const { details, save } = mockReview([page(1)]);
    const { queryClient } = renderPage();
    const user = userEvent.setup();
    await screen.findByText('page-1 readable archive content');
    details.mockRejectedValue(new Error('Artifact unavailable'));
    await act(async () => { await queryClient.invalidateQueries({ queryKey: reviewKeys.currentLabel(1) }); });
    expect(screen.getByText('page-1 readable archive content')).toBeVisible();
    expect(await screen.findByText(/Showing cached data.*Artifact unavailable/)).toBeVisible();
    for (const name of ['strong', 'weak', 'irrelevant', 'abstain']) {
      expect(screen.getByRole('button', { name })).toBeDisabled();
    }
    await user.keyboard('1234swia');
    expect(save).not.toHaveBeenCalled();
    expect(screen.queryByText('Abstained; moved to next page')).not.toBeInTheDocument();
  });

  it('prefills nonblind discovery, hides stored labels in blind mode, and shows DOM evidence in both modes', async () => {
    const { details, save } = mockReview([page(1), page(2)]);
    details.mockImplementation(async (id) => detail(page(id), record({ label: 'irrelevant', discovery: 'useful', source: 'llm', provider: 'prior-provider' })));
    renderPage();
    const user = userEvent.setup();
    expect(await screen.findByLabelText('Discovery value')).toHaveValue('useful');
    await user.click(screen.getByRole('button', { name: 'Current label' }));
    expect(await screen.findByText('irrelevant · useful')).toBeVisible();
    expect(screen.getByLabelText('Correct discovery value')).toHaveValue('useful');
    await user.click(screen.getByLabelText('Blind mode'));
    expect(screen.getByLabelText('Discovery value')).toHaveValue('unknown');
    expect(screen.getByLabelText('Correct discovery value')).toHaveValue('unknown');
    expect(screen.queryByText('irrelevant · useful')).not.toBeInTheDocument();
    expect(screen.queryByText(/prior-provider/)).not.toBeInTheDocument();
    expect(screen.queryByText('62%')).not.toBeInTheDocument();
    expect(screen.queryByText('high-topic')).not.toBeInTheDocument();
    expect(screen.queryByText('archive')).not.toBeInTheDocument();
    const dom = screen.getByRole('region', { name: 'DOM evidence' });
    for (const text of ['Probably readable', 'Paragraphs', 'Content blocks', 'Template noise', 'Language', 'main regions', 'navigation regions']) {
      expect(within(dom).getByText(text)).toBeVisible();
    }
    expect(within(dom).getByText('10%')).toBeVisible();
    await user.keyboard('s');
    await waitFor(() => expect(save).toHaveBeenCalledWith({ url_id: 1, observed_capture_id: '101', label: 'strong', discovery: 'unknown' }));
    await screen.findByText('page-2 readable archive content');
  });

  it('follows a refreshed current record in both nonblind forms and preserves discovery on submit', async () => {
    const { details, save } = mockReview([page(1)]);
    details.mockResolvedValueOnce(detail(page(1), record({ discovery: 'useful' })))
      .mockResolvedValue(detail(page(1), record({ discovery: 'not_useful' })));
    const { queryClient } = renderPage();
    const user = userEvent.setup();
    expect(await screen.findByLabelText('Discovery value')).toHaveValue('useful');
    await user.click(screen.getByRole('button', { name: 'Current label' }));
    expect(await screen.findByLabelText('Correct discovery value')).toHaveValue('useful');
    await act(async () => { await queryClient.invalidateQueries({ queryKey: reviewKeys.currentLabel(1) }); });
    await waitFor(() => {
      expect(screen.getByLabelText('Discovery value')).toHaveValue('not_useful');
      expect(screen.getByLabelText('Correct discovery value')).toHaveValue('not_useful');
    });
    await user.keyboard('w');
    await waitFor(() => expect(save).toHaveBeenCalledWith({ url_id: 1, observed_capture_id: '101', label: 'weak', discovery: 'not_useful' }));
  });

  it('drops a stale discovery choice when the same URL loses evidence', async () => {
    const { details, save, queue } = mockReview([page(1)]);
    const { queryClient } = renderPage();
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText('Discovery value'), 'useful');
    details.mockResolvedValue(detail({ ...page(1), observed_capture_id: null, evidence_complete: false, page_evidence: null }, record({ discovery: 'useful' })));
    await act(async () => { await queryClient.invalidateQueries({ queryKey: reviewKeys.currentLabel(1) }); });
    await waitFor(() => {
      expect(screen.getByLabelText('Discovery value')).toHaveValue('unknown');
      expect(screen.getByLabelText('Discovery value')).toBeDisabled();
    });
    await user.click(screen.getByRole('button', { name: /^abstain$/ }));
    expect(await screen.findByText('Abstained; moved to next page')).toBeVisible();
    expect(save).not.toHaveBeenCalled();
    expect(queue).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Correct to abstain' })).toBeDisabled();
  });

  it('pins the selected URL when a queue refresh changes rank', async () => {
    const { queue, save } = mockReview([page(1), page(2)]);
    const { queryClient } = renderPage();
    const user = userEvent.setup();
    await screen.findByText('page-1 readable archive content');
    queue.mockResolvedValue({ items: [page(2), page(1)].map(({ url_id, url }) => ({ url_id, url })), has_more: false, next_cursor: null });
    await act(async () => { await queryClient.invalidateQueries({ queryKey: reviewKeys.topicQueue }); });
    expect(screen.getByLabelText('Review item')).toHaveValue('1');
    await user.click(screen.getByRole('button', { name: /^weak$/ }));
    await waitFor(() => expect(save).toHaveBeenCalledWith(expect.objectContaining({ url_id: 1, observed_capture_id: '101' })));
  });
});

describe('human label mutations', () => {
  it('saves a discovery-only decision and updates the shared receipt without another detail GET', async () => {
    const { details, save } = mockReview([page(1)]);
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Current label' }));
    expect(await screen.findByLabelText('Correct discovery value')).toHaveValue('unknown');
    await user.selectOptions(screen.getByLabelText('Discovery value'), 'useful');
    await user.click(screen.getByRole('button', { name: /^abstain$/ }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({ url_id: 1, observed_capture_id: '101', label: 'abstain', discovery: 'useful' }));
    expect(await screen.findByText('Page label updated')).toBeVisible();
    expect(screen.getByLabelText('Correct discovery value')).toHaveValue('useful');
    expect(details).toHaveBeenCalledTimes(1);
  });

  it.each(['queue', 'correction'] as const)('keeps the %s receipt when a pre-write detail GET resolves after success', async (source) => {
    const { details, save, queue } = mockReview([page(1), page(2)]);
    const previous = record({ label: 'irrelevant', discovery: 'not_useful' });
    const receipt = record({ label: 'strong', discovery: 'useful' });
    const oldRead = deferred<TopicCurrentLabelPayload>();
    const laterRead = deferred<TopicCurrentLabelPayload>();
    const write = deferred<TopicLabelRecord | null>();
    const queueRefresh = deferred<TopicReviewQueuePayload>();
    const submittedKey = reviewKeys.currentLabel(1);
    const laterKey = reviewKeys.currentLabel(2);
    details.mockImplementation(async (id) => detail(page(id), id === 1 ? previous : null));
    save.mockReturnValueOnce(write.promise);
    const { queryClient } = renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Current label' }));
    expect(await screen.findByLabelText('Correct discovery value')).toHaveValue('not_useful');
    await waitFor(() => expect(queryClient.getQueryData<TopicCurrentLabelPayload>(laterKey)?.subject.url_id).toBe(2));
    details.mockImplementation((id) => id === 1 ? oldRead.promise : laterRead.promise);
    queue.mockReturnValue(queueRefresh.promise);

    await act(async () => { void queryClient.invalidateQueries({ queryKey: submittedKey, exact: true }); });
    await waitFor(() => expect(details.mock.calls.filter(([id]) => id === 1)).toHaveLength(2));
    await user.selectOptions(screen.getByLabelText(source === 'queue' ? 'Discovery value' : 'Correct discovery value'), 'useful');
    await user.click(screen.getByRole('button', { name: source === 'queue' ? /^strong$/ : 'Correct to strong' }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({ url_id: 1, observed_capture_id: '101', label: 'strong', discovery: 'useful' }));
    await user.selectOptions(screen.getByLabelText('Review item'), '2');
    await screen.findByText('page-2 readable archive content');
    await user.click(screen.getByRole('button', { name: 'Current label' }));
    await act(async () => { void queryClient.invalidateQueries({ queryKey: laterKey, exact: true }); });
    await waitFor(() => expect(details.mock.calls.filter(([id]) => id === 2)).toHaveLength(2));

    await act(async () => write.resolve(receipt));
    expect(await screen.findByText('Page label updated')).toBeVisible();
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^weak$/ })).toBeEnabled();
      expect(screen.getByRole('button', { name: 'Correct to strong' })).toBeEnabled();
    });
    expect(queryClient.getQueryData<TopicCurrentLabelPayload>(submittedKey)?.label).toEqual(receipt);
    expect(queryClient.getQueryState(submittedKey)?.fetchStatus).toBe('idle');
    expect(queryClient.getQueryState(laterKey)?.fetchStatus).toBe('fetching');
    expect(within(currentSection()).getByRole('link')).toHaveTextContent('URL #2');
    expect(queue).toHaveBeenCalledTimes(2);

    await act(async () => {
      oldRead.resolve(detail(page(1), previous));
      laterRead.resolve(detail(page(2), record({ label: 'weak', discovery: 'not_useful' })));
    });
    expect(await within(currentSection()).findByText('weak · not_useful')).toBeVisible();
    expect(queryClient.getQueryData<TopicCurrentLabelPayload>(submittedKey)?.label).toEqual(receipt);
    await lookup(user, 1);
    expect(await within(currentSection()).findByText('strong · useful')).toBeVisible();
    expect(screen.getByLabelText('Correct discovery value')).toHaveValue('useful');
    expect(details.mock.calls.filter(([id]) => id === 1)).toHaveLength(2);
    expect(details.mock.calls.filter(([id]) => id === 2)).toHaveLength(2);
    await act(async () => queueRefresh.resolve({ items: [{ url_id: 2, url: page(2).url }], has_more: false, next_cursor: null }));
  });

  it('disables correction abstain+unknown and never shows a correction form before a successful lookup', async () => {
    const { details, save } = mockReview();
    const pending = deferred<TopicCurrentLabelPayload>();
    details.mockReturnValueOnce(pending.promise);
    renderPage();
    const user = userEvent.setup();
    expect(screen.queryByText('Update the label')).not.toBeInTheDocument();
    await lookup(user, 7);
    expect(screen.queryByText('Update the label')).not.toBeInTheDocument();
    await act(async () => pending.reject(new ApiError(404, 'Not found', 'Topic review URL not found.')));
    expect(await screen.findByText(/404 Not found/)).toBeVisible();
    expect(screen.queryByText('Update the label')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    const abstain = await screen.findByRole('button', { name: 'Correct to abstain' });
    expect(abstain).toBeDisabled();
    await user.click(abstain);
    expect(save).not.toHaveBeenCalled();
    await user.selectOptions(screen.getByLabelText('Correct discovery value'), 'useful');
    expect(abstain).toBeEnabled();
    await user.click(abstain);
    await waitFor(() => expect(save).toHaveBeenCalledWith({ url_id: 7, observed_capture_id: '107', label: 'abstain', discovery: 'useful' }));
  });

  it('unlocks the next card as soon as the label commits, even while queue refresh is pending', async () => {
    const { queue, save, details } = mockReview([page(1), page(2)]);
    const refresh = deferred<TopicReviewQueuePayload>();
    queue.mockResolvedValueOnce({ items: [page(1), page(2)].map(({ url_id, url }) => ({ url_id, url })), has_more: false, next_cursor: null }).mockReturnValue(refresh.promise);
    renderPage();
    const user = userEvent.setup();
    await screen.findByText('page-1 readable archive content');
    await waitFor(() => expect(details).toHaveBeenCalledWith(2));
    await user.click(screen.getByRole('button', { name: /^strong$/ }));
    await screen.findByText('page-2 readable archive content');
    await waitFor(() => expect(screen.getByRole('button', { name: /^weak$/ })).toBeEnabled());
    expect(queue).toHaveBeenCalledTimes(2);
    await user.click(screen.getByRole('button', { name: /^weak$/ }));
    await waitFor(() => expect(save).toHaveBeenNthCalledWith(2, { url_id: 2, observed_capture_id: '102', label: 'weak', discovery: 'unknown' }));
    await act(async () => refresh.resolve({ items: [], has_more: false, next_cursor: null }));
  });

  it('does not move a later-selected subject when an earlier queue mutation resolves', async () => {
    const { save } = mockReview([page(1), page(2)]);
    const pending = deferred<TopicLabelRecord | null>();
    save.mockReturnValueOnce(pending.promise);
    const { queryClient } = renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: /^strong$/ }));
    await user.selectOptions(screen.getByLabelText('Review item'), '2');
    await screen.findByText('page-2 readable archive content');
    await user.click(screen.getByRole('button', { name: 'Current label' }));
    await act(async () => pending.resolve(record()));
    expect(await screen.findByText('Page label updated')).toBeVisible();
    expect(within(currentSection()).getByRole('link')).toHaveTextContent('URL #2');
    expect(screen.getByText('page-2 readable archive content')).toBeVisible();
    expect(queryClient.getQueryData<TopicCurrentLabelPayload>(reviewKeys.currentLabel(1))?.label?.label).toBe('strong');
    expect(queryClient.getQueryData<TopicCurrentLabelPayload>(reviewKeys.currentLabel(2))?.label).toBeNull();
  });

  it.each(['success', 'conflict'] as const)('keeps captured correction variables through rapid lookup on %s', async (outcome) => {
    const { save, details, queue } = mockReview([page(1)]);
    const pending = deferred<TopicLabelRecord | null>();
    save.mockReturnValueOnce(pending.promise);
    const { queryClient } = renderPage();
    const invalidation = vi.spyOn(queryClient, 'invalidateQueries');
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Current label' }));
    await user.selectOptions(await screen.findByLabelText('Correct discovery value'), 'not_useful');
    await user.click(screen.getByRole('button', { name: 'Correct to weak' }));
    await lookup(user, 7);
    await waitFor(() => expect(within(currentSection()).getByRole('link')).toHaveTextContent('URL #7'));
    await act(async () => {
      if (outcome === 'success') pending.resolve(record({ label: 'weak', discovery: 'not_useful' }));
      else pending.reject(new ApiError(409, 'Conflict', 'page evidence changed'));
    });
    await waitFor(() => expect(queue).toHaveBeenCalledTimes(2));
    expect(save).toHaveBeenCalledWith({ url_id: 1, observed_capture_id: '101', label: 'weak', discovery: 'not_useful' });
    expect(within(currentSection()).getByRole('link')).toHaveTextContent('URL #7');
    expect(details.mock.calls.filter(([id]) => id === 7)).toHaveLength(1);
    expect(invalidation.mock.calls.some(([filters]) => filters?.queryKey?.at(-1) === 7)).toBe(false);
    if (outcome === 'conflict') {
      expect(invalidation).toHaveBeenCalledWith({ queryKey: reviewKeys.currentLabel(1) });
      await waitFor(() => expect(details.mock.calls.filter(([id]) => id === 1)).toHaveLength(2));
    } else {
      expect(queryClient.getQueryData<TopicCurrentLabelPayload>(reviewKeys.currentLabel(1))?.label?.discovery).toBe('not_useful');
      expect(queryClient.getQueryData<TopicCurrentLabelPayload>(reviewKeys.currentLabel(7))?.label).toBeNull();
    }
  });

  it('reloads the shared Capture after 409 before allowing a second correction', async () => {
    const { details, save, queue } = mockReview([page(1)]);
    details.mockResolvedValueOnce(detail({ ...page(1), observed_capture_id: '208' }))
      .mockResolvedValue(detail({ ...page(1), observed_capture_id: '309' }));
    save.mockRejectedValueOnce(new ApiError(409, 'Conflict', 'page evidence changed'));
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Current label' }));
    await user.click(await screen.findByRole('button', { name: 'Correct to strong' }));
    await waitFor(() => expect(details).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Correct to strong' })).toBeEnabled());
    expect(screen.getByRole('link', { name: 'GET #309' })).toBeVisible();
    expect(screen.getByRole('link', { name: 'GET #309' })).toHaveAttribute('href', '/package-render/get/309?url=https%3A%2F%2Fexample.com%2Fpage-1');
    expect(queue).toHaveBeenCalledTimes(2);
    await user.click(screen.getByRole('button', { name: 'Correct to strong' }));
    await waitFor(() => expect(save).toHaveBeenLastCalledWith(expect.objectContaining({ observed_capture_id: '309' })));
  });
});

describe('page-label shortcuts', () => {
  it('uses the latest callback and evidence gates after rerender', () => {
    const first = vi.fn();
    const next = vi.fn();
    const { rerender } = render(<PageLabelActions keyboard onLabel={first} />);
    fireEvent.keyDown(window, { key: 's' });
    expect(first).toHaveBeenCalledWith('strong');
    rerender(<PageLabelActions keyboard onLabel={next} canPersist={false} />);
    fireEvent.keyDown(window, { key: 's' });
    fireEvent.keyDown(window, { key: 'A' });
    expect(first).toHaveBeenCalledTimes(1);
    expect(next.mock.calls).toEqual([['abstain']]);
    rerender(<PageLabelActions keyboard onLabel={next} canAbstain={false} />);
    fireEvent.keyDown(window, { key: 'a' });
    fireEvent.keyDown(window, { key: 'W' });
    expect(next.mock.calls).toEqual([['abstain'], ['weak']]);
    rerender(<PageLabelActions keyboard disabled onLabel={next} />);
    fireEvent.keyDown(window, { key: '1' });
    expect(next).toHaveBeenCalledTimes(2);
  });

  it('maps numbers and case-insensitive letters while preserving typing, SELECT, modifier and repeat exclusions', async () => {
    const onLabel = vi.fn();
    render(<><PageLabelActions keyboard onLabel={onLabel} /><select aria-label="Choice"><option>One</option></select><input aria-label="Text" /><textarea aria-label="Notes" /><div contentEditable aria-label="Editor" /></>);
    const user = userEvent.setup();
    await user.keyboard('1234swiaSWIA');
    expect(onLabel.mock.calls.map(([label]) => label)).toEqual(Array.from({ length: 3 }, () => ['strong', 'weak', 'irrelevant', 'abstain']).flat());
    onLabel.mockClear();
    Object.defineProperty(screen.getByLabelText('Editor'), 'isContentEditable', { value: true });
    for (const name of ['Choice', 'Text', 'Notes', 'Editor']) {
      for (const key of ['1', '2', '3', '4', 's', 'w', 'i', 'a']) fireEvent.keyDown(screen.getByLabelText(name), { key });
    }
    for (const flag of ['ctrlKey', 'metaKey', 'altKey', 'repeat']) fireEvent.keyDown(window, { key: 's', [flag]: true });
    expect(onLabel).not.toHaveBeenCalled();
  });
});

describe('term candidate review', () => {
  it('shows later evidence as original counts and rates, separately from discovery', async () => {
    mockReview();
    const candidate = termCandidate();
    vi.spyOn(reviewApi, 'termCandidates').mockResolvedValue(termCandidates([candidate]));
    const decision = vi.spyOn(reviewApi, 'termDecision').mockResolvedValue({});
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Term Candidates' }));
    const card = (await screen.findByRole('heading', { name: candidate.term })).closest('article')!;
    expect(within(card).getByRole('heading', { name: 'Evidence after discovery' })).toBeVisible();
    for (const [name, value] of [
      ['Proposal source', 'quoted phrase'], ['Discovery hits', '1 (excluded from later counts)'],
      ['Evidence', 'Far more frequent in later positives than in reference pages'], ['Positive hits / observations', '2 / 3'],
      ['Positive rate', '66.7%'], ['Negative rate', '5%'], ['Negative hits / observations', '1 / 20'],
      ['Reference hits / hosts', '1 / 2000'], ['Lift', '123.5×'],
    ]) {
      expect(within(card).getByText(name).nextElementSibling).toHaveTextContent(value);
    }
    expect(screen.getByText('Received 4 positive labeled observations; terms are compared with 2000 reference pages.')).toBeVisible();
    expect(screen.getByText(/not unique pages across the crawl.*Model predictions do not validate terms/)).toBeVisible();
    expect(screen.getByText('Re-labeling the same capture does not add observations or rewrite past totals.')).toBeVisible();
    expect(screen.getByText(/at least 2 positive hosts.*ratio of at least 100/)).toBeVisible();
    expect(screen.getByText(/common words show a capped count/)).toBeVisible();
    for (const name of ['Support', 'Occurrences', 'Independent support', 'Soft support', 'Cohesion', 'Boundary entropy', 'Direct score', 'Score']) {
      expect(within(card).queryByText(name)).not.toBeInTheDocument();
    }
    expect(card.querySelector('pre, details')).toBeNull();
    expect(within(card).getByRole('button', { name: 'Use automatic decision' })).toBeDisabled();
    expect(within(card).getByRole('button', { name: 'Pin' })).not.toHaveAttribute('aria-pressed');
    await user.click(within(card).getByRole('button', { name: 'Pin' }));
    await waitFor(() => expect(decision).toHaveBeenCalledWith(candidate.term, { decision: 'pin' }));
  });

  it('keeps pending proposals collapsed and outside the main list, while allowing manual decisions', async () => {
    mockReview();
    const pending = termCandidate({
      term: 'new proposal', status: 'pending', evidence_status: 'pending',
      positive_hits: 0, positive_exposure: 0, positive_rate: null,
      reference_hits: null, lift: null,
    });
    vi.spyOn(reviewApi, 'termCandidates').mockResolvedValue(termCandidates([], {
      pending_items: [pending], pending_total: 27,
    }));
    const decision = vi.spyOn(reviewApi, 'termDecision').mockResolvedValue({});
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Term Candidates' }));
    const summary = await screen.findByText('Pending proposals (27)');
    const details = summary.closest('details')!;
    expect(details).not.toHaveAttribute('open');
    expect(screen.getByText('0 of 0 candidates')).toBeVisible();
    expect(screen.getByText('No candidates meet the later-evidence requirements yet.')).toBeVisible();
    expect(within(screen.getByRole('region', { name: 'Candidates and manual decisions' })).queryByText(pending.term)).not.toBeInTheDocument();
    await user.click(summary);
    expect(details).toHaveAttribute('open');
    expect(within(details).getByText(/have not met the later-evidence requirements/)).toBeVisible();
    expect(within(details).getByText('Showing 1 of 27 pending proposals.')).toBeVisible();
    const card = within(details).getByRole('heading', { name: pending.term }).closest('article')!;
    expect(within(card).getByText('Positive hits / observations').nextElementSibling).toHaveTextContent('0 / 0');
    expect(within(card).getByText('Positive rate').nextElementSibling).toHaveTextContent('No data');
    expect(within(card).getByText('Reference hits / hosts').nextElementSibling).toHaveTextContent('Not counted yet');
    expect(within(card).getByText('Lift').nextElementSibling).toHaveTextContent('No data');
    expect(within(card).getByText('Awaiting later evidence')).toBeVisible();
    await user.click(within(card).getByRole('button', { name: 'Pin' }));
    await waitFor(() => expect(decision).toHaveBeenCalledWith(pending.term, { decision: 'pin' }));
  });

  it('explains an empty evidence state without inventing support from an older checkpoint', async () => {
    mockReview();
    vi.spyOn(reviewApi, 'termCandidates').mockResolvedValue(termCandidates([], {
      evidence: {
        kind: 'later_positive_observations_against_reference_pages', positive_observations: 0, reference_pages: 2000,
        min_positive_hits: 2, min_lift: 100,
      },
    }));
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Term Candidates' }));
    expect(await screen.findByText('No new labeled evidence yet. Existing manual decisions remain available.')).toBeVisible();
    expect(screen.getByText('Received 0 positive labeled observations; terms are compared with 2000 reference pages.')).toBeVisible();
    expect(screen.getByText('0 of 0 candidates')).toBeVisible();
    expect(screen.getByText('Pending proposals (0)')).toBeVisible();
    expect(screen.queryByRole('article')).not.toBeInTheDocument();
  });

  it('keeps every manual decision visible beyond the candidate window and allows expired decisions to be changed or cleared', async () => {
    mockReview();
    const manual = Array.from({ length: 50 }, (_, index) => termCandidate({ term: `manual-${index}`, status: index ? 'pin' : 'veto' }));
    const expired = termCandidate({
      term: 'expired manual', status: 'pin', evidence_status: 'unobserved', proposal_source: null,
      discovery_positive_hits: 0, positive_hits: 0, positive_exposure: 0, positive_rate: null,
      reference_hits: null, lift: null,
    });
    const undecided = [termCandidate({ term: 'active candidate' }), termCandidate()];
    const candidates = vi.spyOn(reviewApi, 'termCandidates')
      .mockResolvedValueOnce(termCandidates([...manual, expired, ...undecided], { candidate_total: 83 }))
      .mockResolvedValueOnce(termCandidates([...manual, { ...expired, status: 'veto' }, ...undecided], { candidate_total: 83 }))
      .mockResolvedValue(termCandidates([...manual, ...undecided], { candidate_total: 83 }));
    const decision = vi.spyOn(reviewApi, 'termDecision').mockResolvedValue({});
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Term Candidates' }));
    expect(await screen.findByText('51 manual decisions')).toBeVisible();
    expect(screen.getByText('2 of 83 candidates')).toBeVisible();
    expect(screen.getAllByRole('article')).toHaveLength(53);
    expect(screen.queryByRole('searchbox')).not.toBeInTheDocument();
    const vetoed = screen.getByRole('heading', { name: 'manual-0' }).closest('article')!;
    expect(within(vetoed).getByRole('button', { name: 'Exclude' })).toBeDisabled();
    expect(within(vetoed).getByRole('button', { name: 'Pin' })).toBeEnabled();
    const card = screen.getByRole('heading', { name: expired.term }).closest('article')!;
    expect(within(card).getAllByText('No data')).toHaveLength(2);
    expect(within(card).getByText('0 / 0')).toBeVisible();
    expect(within(card).getByText('Not counted yet')).toBeVisible();
    expect(within(card).getByText('Not recorded')).toBeVisible();
    expect(within(card).getByText('No observations recorded')).toBeVisible();
    expect(within(card).getByText('0 (excluded from later counts)')).toBeVisible();
    expect(within(card).getByRole('button', { name: 'Pin' })).toBeDisabled();
    await user.click(within(card).getByRole('button', { name: 'Exclude' }));
    await waitFor(() => expect(decision).toHaveBeenCalledWith(expired.term, { decision: 'veto' }));
    await waitFor(() => expect(within(card).getByRole('button', { name: 'Use automatic decision' })).toBeEnabled());
    expect(within(card).getByText('Excluded')).toBeVisible();
    await user.click(within(card).getByRole('button', { name: 'Use automatic decision' }));
    await waitFor(() => expect(decision).toHaveBeenLastCalledWith(expired.term, { decision: 'clear' }));
    expect(await screen.findByText('50 manual decisions')).toBeVisible();
    expect(screen.queryByRole('heading', { name: expired.term })).not.toBeInTheDocument();
    expect(candidates).toHaveBeenCalledTimes(3);
  });

  it('serializes all term decisions until both the write and its refresh finish', async () => {
    mockReview();
    const first = termCandidate({ term: 'first term' });
    const second = termCandidate({ term: 'second term' });
    const pending = termCandidate({ term: 'pending term', status: 'pending', evidence_status: 'pending' });
    const write = deferred<unknown>();
    const refresh = deferred<TermCandidatesPayload>();
    const candidates = vi.spyOn(reviewApi, 'termCandidates')
      .mockResolvedValueOnce(termCandidates([first, second], { pending_items: [pending], pending_total: 1 }))
      .mockReturnValue(refresh.promise);
    const decision = vi.spyOn(reviewApi, 'termDecision').mockReturnValue(write.promise);
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Term Candidates' }));
    const firstCard = (await screen.findByRole('heading', { name: first.term })).closest('article')!;
    const secondCard = screen.getByRole('heading', { name: second.term }).closest('article')!;
    await user.click(screen.getByText('Pending proposals (1)'));
    const pendingCard = screen.getByRole('heading', { name: pending.term }).closest('article')!;
    await user.click(within(firstCard).getByRole('button', { name: 'Pin' }));
    for (const card of [firstCard, secondCard, pendingCard]) {
      for (const button of within(card).getAllByRole('button')) expect(button).toBeDisabled();
    }
    await user.click(within(secondCard).getByRole('button', { name: 'Pin' }));
    await user.click(within(pendingCard).getByRole('button', { name: 'Exclude' }));
    expect(decision).toHaveBeenCalledTimes(1);
    await act(async () => write.resolve({}));
    await waitFor(() => expect(candidates).toHaveBeenCalledTimes(2));
    expect(within(secondCard).getByRole('button', { name: 'Pin' })).toBeDisabled();
    await act(async () => refresh.resolve(termCandidates([{ ...first, status: 'pin' }, second], { pending_items: [pending], pending_total: 1 })));
    await waitFor(() => expect(within(secondCard).getByRole('button', { name: 'Pin' })).toBeEnabled());
    expect(within(firstCard).getByRole('button', { name: 'Pin' })).toBeDisabled();
    expect(within(pendingCard).getByRole('button', { name: 'Pin' })).toBeEnabled();
    expect(screen.getByText('1 manual decisions')).toBeVisible();
    expect(screen.getByText('1 of 1 candidates')).toBeVisible();
  });

  it('surfaces a capacity failure and unlocks unchanged decisions', async () => {
    mockReview();
    const candidate = termCandidate();
    const candidates = vi.spyOn(reviewApi, 'termCandidates').mockResolvedValue(termCandidates([candidate]));
    vi.spyOn(reviewApi, 'termDecision').mockRejectedValue(new ApiError(400, 'Bad request', 'Pin capacity exceeded'));
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Term Candidates' }));
    const pin = await screen.findByRole('button', { name: 'Pin' });
    await user.click(pin);
    expect(await screen.findByText('Term decision failed')).toBeVisible();
    expect(screen.getByText(/Pin capacity exceeded/)).toBeVisible();
    await waitFor(() => expect(pin).toBeEnabled());
    expect(candidates).toHaveBeenCalledTimes(1);
  });
});

const durableStatus: LearningStatusPayload = {
  policy: { available: true, version: 'policy-v6', learning_enabled: true, error: null },
  checkpoint: { state: 'committed', bytes: 1234 },
  sweep: { persisted_cursor: 40, fixed_tail: 100, threshold_round: 7, urgency_policy_state: '{"mode":"recrawl-all-v1"}', sweep_started_at: 1000, completion: 0.4 },
};

describe('review session and durable learning status', () => {
  it('blocks a second batch after the entire review page remounts', async () => {
    mockReview([page(1)]);
    const pending = deferred<ReturnType<typeof batchResult>>();
    const batch = vi.spyOn(reviewApi, 'llmLabelsBatch').mockReturnValue(pending.promise);
    const { queryClient, unmount } = renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Run LLM batch (25 pages)' }));
    unmount();
    renderPage(queryClient);
    const running = await screen.findByRole('button', { name: 'Labeling pages…' });
    expect(running).toBeDisabled();
    await user.click(running);
    expect(batch).toHaveBeenCalledTimes(1);
    await act(async () => pending.resolve(batchResult()));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Run LLM batch (25 pages)' })).toBeEnabled());
  });

  it('retains blind mode, skipped IDs, cursor and pending batch across tabs without querying inactive views', async () => {
    mockReview([page(1), page(2)]);
    const pending = deferred<ReturnType<typeof batchResult>>();
    const batch = vi.spyOn(reviewApi, 'llmLabelsBatch').mockReturnValueOnce(pending.promise).mockResolvedValue(batchResult());
    const status = vi.spyOn(reviewApi, 'learningStatus').mockResolvedValue(durableStatus);
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByLabelText('Blind mode'));
    await user.click(await screen.findByRole('button', { name: /^abstain$/ }));
    await screen.findByText('page-2 readable archive content');
    expect(status).not.toHaveBeenCalled();
    expect(batch).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Run LLM batch (25 pages)' }));
    await user.click(screen.getByRole('tab', { name: 'Learning Status' }));
    await screen.findByText('policy-v6');
    await user.click(screen.getByRole('tab', { name: 'Page Topic Review' }));
    expect(screen.getByLabelText('Blind mode')).toBeChecked();
    expect(screen.getByText('page-2 readable archive content')).toBeVisible();
    expect(screen.queryByText('page-1 readable archive content')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Labeling pages…' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Labeling pages…' }));
    expect(batch).toHaveBeenCalledTimes(1);
    await act(async () => pending.resolve(batchResult({ persisted_count: 9, abstained_count: 5, failed_count: 2, cancelled_count: 1, human_label_kept_count: 1, skipped_no_evidence_count: 4, skipped_input_limit_count: 3, skipped_evidence_changed_count: 2, next_cursor: 'opaque/next' })));
    expect(await screen.findByText('Last LLM batch: 9 saved, 5 abstained, 2 failed, 1 cancelled, 1 human labels kept, 4 without evidence, 3 over the input limit, 2 with changed evidence.')).toBeVisible();
    const next = await screen.findByRole('button', { name: 'Continue LLM batch (25 pages)' });
    await waitFor(() => expect(next).toBeEnabled());
    await user.click(next);
    expect(batch).toHaveBeenNthCalledWith(2, 'opaque/next');
  });

  it('refreshes queue and shared evidence after a provider failure with earlier committed labels', async () => {
    const { queue, details } = mockReview([page(1)]);
    vi.spyOn(reviewApi, 'llmLabelsBatch').mockRejectedValue(new ApiError(502, 'Bad gateway', 'provider failed after partial writes'));
    renderPage();
    const user = userEvent.setup();
    await screen.findByText('page-1 readable archive content');
    await user.click(screen.getByRole('button', { name: 'Run LLM batch (25 pages)' }));
    expect(await screen.findByText('LLM batch failed')).toBeVisible();
    await waitFor(() => expect(queue).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(details).toHaveBeenCalledTimes(2));
  });

  it('renders the committed page-model checkpoint and the sweep snapshot', async () => {
    mockReview();
    vi.spyOn(reviewApi, 'learningStatus').mockResolvedValue(durableStatus);
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Learning Status' }));
    expect(await screen.findByText('policy-v6')).toBeVisible();
    expect(screen.getByText('committed · 1234 bytes')).toBeVisible();
    expect(screen.getByText('Persisted cursor').nextElementSibling).toHaveTextContent('40');
    expect(screen.getByText('40%')).toBeVisible();
    expect(screen.getByText('{"mode":"recrawl-all-v1"}')).toBeVisible();
    expect(screen.queryByText('Not recorded')).not.toBeInTheDocument();
  });

  it('shows why learning is disabled', async () => {
    mockReview();
    vi.spyOn(reviewApi, 'learningStatus').mockResolvedValue({
      ...durableStatus, policy: { available: false, version: null, learning_enabled: false, error: 'page encoder files are missing' },
      checkpoint: { state: 'missing', bytes: null }, sweep: null,
    });
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Learning Status' }));
    expect(await screen.findByText('Learning disabled: page encoder files are missing')).toBeVisible();
    expect(screen.getByText('No durable sweep snapshot')).toBeVisible();
  });
});
