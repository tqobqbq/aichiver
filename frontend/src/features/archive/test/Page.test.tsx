import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { archiveApi, archiveKeys } from '../api';
import { ArchivePage } from '../Page';
import type { ArchiveCaptureItem, ArchiveUrlItem } from '../types';
import { ToastProvider } from '@/shared/lib/toast';

const url = 'https://example.com/form';
const second = 1790000000;
const capture = (id = '9007199254740993', overrides = {}): ArchiveCaptureItem => ({
  kind: 'get', id, url, url_id: 1, http_status: 200, error_kind: null, error_message: null,
  final_url: url, started_at: second - 2, finished_at: second, duration_seconds: 1.25,
  content_type_code: 0, artifact_id: '9007199254740995', ...overrides,
});
const post: ArchiveCaptureItem = {
  ...capture('9007199254740994'), kind: 'post', url_id: -2147483648,
  response_artifact_id: '9007199254740995', request_artifact_id: '9007199254740996',
  request_content_type: 'application/json', request_body_digest: 'abc123', request_body_size: 2,
};
const identities: ArchiveUrlItem[] = [
  { kind: 'get', id: 1, url, capture_id: '9007199254740993', finished_at: second, http_status: 200, error_kind: null },
  { kind: 'post', id: -2147483648, url, request_content_type: 'application/json', capture_id: post.id, finished_at: second, http_status: 200, error_kind: null },
];
const page = <T,>(items: T[]) => ({ items, has_more: false, next_cursor: null });
const setup = (captures = [capture()]) => {
  const urls = vi.spyOn(archiveApi, 'urls').mockResolvedValue(page(identities));
  const load = vi.spyOn(archiveApi, 'captures').mockResolvedValue(page(captures));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(<QueryClientProvider client={client}><ToastProvider><ArchivePage /></ToastProvider></QueryClientProvider>);
  return { user: userEvent.setup(), client, urls, load, ...view };
};
const detail = () => screen.getByRole('heading', { name: 'Capture Detail' }).closest('section')!;
afterEach(() => vi.restoreAllMocks());

it('loads identities and captures immediately, preserves POST identity and 64-bit capture IDs', async () => {
  const { user, load } = setup([post]);
  await user.click(await screen.findByRole('button', { name: /View POST identity #-2147483648/ }));
  await waitFor(() => expect(load).toHaveBeenLastCalledWith(expect.objectContaining({ capture_kind: 'post', url_id: -2147483648 }), expect.any(AbortSignal)));
  await user.click(await screen.findByRole('button', { name: 'Inspect POST #9007199254740994' }));
  expect(within(detail()).getByText(/"request_body_digest": "abc123"/)).toBeVisible();
  expect(within(detail()).getByText('1.25 s')).toBeVisible();
  expect(screen.getByText('POST responses replay only when an archived page issues the matching POST request.')).toBeVisible();
  expect(screen.queryByTitle('Archived page replay')).not.toBeInTheDocument();
  expect(screen.getAllByRole('link', { name: 'POST #9007199254740994' })[0]).toHaveAttribute('href', '/package-render/post/9007199254740994?url=https%3A%2F%2Fexample.com%2Fform');
});

it('sends search to the server and opens complete history independently of archive filters', async () => {
  const { user, urls, load } = setup();
  await user.type(screen.getByLabelText('URL, hostname or path'), url);
  await user.click(screen.getByRole('button', { name: 'Search URL Identities' }));
  const table = within(screen.getByRole('region', { name: 'URL Identities' }));
  const jump = table.getByRole('spinbutton', { name: 'URL Identities page number' });
  await user.clear(jump);
  await user.type(jump, '3');
  await user.click(table.getByRole('button', { name: 'Go' }));
  await waitFor(() => expect(urls).toHaveBeenLastCalledWith(expect.objectContaining({ q: url, offset: 50 }), expect.any(AbortSignal)));
  await user.type(screen.getByLabelText('HTTP status'), '201');
  await user.click(screen.getByRole('button', { name: 'Apply filters' }));
  await waitFor(() => expect(urls).toHaveBeenLastCalledWith(expect.objectContaining({ q: url, match: 'exact', http_status: 201 }), expect.any(AbortSignal)));
  expect(table.getByRole('searchbox')).toHaveValue(url);
  expect(table.getByText('Page 1')).toBeVisible();
  await user.click(await screen.findByRole('button', { name: 'View GET identity #1' }));
  await waitFor(() => expect(load).toHaveBeenLastCalledWith({ offset: 0, limit: 25, q: '', match: 'exact', capture_kind: 'get', url_id: 1 }, expect.any(AbortSignal)));
  expect(window.location.search).toBe('');
  await user.click(screen.getByRole('button', { name: 'All captures' }));
  await waitFor(() => expect(load).toHaveBeenLastCalledWith(expect.objectContaining({ http_status: 201 }), expect.any(AbortSignal)));
});

it('commits replay time on Enter or blur, keeps the last valid time, and resets for another capture', async () => {
  const { user } = setup([capture(), capture('9007199254740992', { finished_at: second - 10 })]);
  await user.click(await screen.findByRole('button', { name: 'Inspect GET #9007199254740993' }));
  const input = screen.getByLabelText('Target Unix second');
  const frame = () => screen.getByTitle('Archived page replay');
  expect(frame()).toHaveAttribute('src', `/render/${second}/${url}`);
  await user.clear(input);
  await user.type(input, String(second - 3));
  expect(frame()).toHaveAttribute('src', `/render/${second}/${url}`);
  await user.keyboard('{Enter}');
  expect(frame()).toHaveAttribute('src', `/render/${second - 3}/${url}`);
  expect(screen.getByRole('link', { name: 'Open full replay' })).toHaveAttribute('href', `/render/${second - 3}/${url}`);
  await user.clear(input);
  await user.tab();
  expect(frame()).toHaveAttribute('src', `/render/${second - 3}/${url}`);
  await user.click(screen.getByRole('button', { name: 'Inspect GET #9007199254740992' }));
  expect(frame()).toHaveAttribute('src', `/render/${second - 10}/${url}`);
});

it('shows stored GET failures and waits for an explicit replay request', async () => {
  const { user } = setup([capture(undefined, { error_kind: 'timeout', error_message: 'upstream timed out' })]);
  await user.click(await screen.findByRole('button', { name: 'Inspect GET #9007199254740993' }));
  expect(screen.getByText('Failed: timeout')).toBeVisible();
  expect(screen.queryByTitle('Archived page replay')).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Load replay' }));
  expect(screen.getByTitle('Archived page replay')).toHaveAttribute('src', `/render/${second}/${url}`);
});

it('keeps cached captures and selected evidence after refresh fails, with a working retry', async () => {
  const { user, client, load } = setup();
  await user.click(await screen.findByRole('button', { name: 'Inspect GET #9007199254740993' }));
  load.mockRejectedValueOnce(new Error('temporarily offline'));
  await act(() => client.invalidateQueries({ queryKey: archiveKeys.captures({}) }));
  expect(await screen.findByText(/Showing cached data.*temporarily offline/)).toBeVisible();
  expect(detail()).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Retry' }));
  await waitFor(() => expect(screen.queryByText(/Showing cached data/)).not.toBeInTheDocument());
});

it('never displays a late capture page from the previously selected URL', async () => {
  const { user, load } = setup([]);
  await screen.findByRole('button', { name: 'View GET identity #1' });
  let finish!: (value: ReturnType<typeof page<ArchiveCaptureItem>>) => void;
  const pending = new Promise<ReturnType<typeof page<ArchiveCaptureItem>>>((resolve) => { finish = resolve; });
  load.mockImplementation(async (options) => options.capture_kind === 'get' ? pending : page([post]));
  await user.click(screen.getByRole('button', { name: 'View GET identity #1' }));
  await user.click(screen.getByRole('button', { name: /View POST identity/ }));
  expect(await screen.findByRole('button', { name: 'Inspect POST #9007199254740994' })).toBeVisible();
  await act(async () => finish(page([capture()])));
  expect(screen.queryByRole('button', { name: 'Inspect GET #9007199254740993' })).not.toBeInTheDocument();
});
