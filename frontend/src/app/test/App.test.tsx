import type { ReactNode } from 'react';
import { defaultScheduler, notifyManager, QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '@/app/App';
import { CountsStamp, useDisplayCountsQuery } from '@/shared/components/DisplayCounts';
import { formatTimestamp } from '@/shared/lib/format';
import { navigate } from '@/shared/lib/navigation';
import { ToastProvider } from '@/shared/lib/toast';

vi.mock('@/features/overview/OperatorDashboard', () => ({ OperatorDashboard: () => <p>Overview content</p> }));
vi.mock('@/features/archive/Page', () => ({ ArchivePage: () => <p>Archive content</p> }));
vi.mock('@/features/crawl/Page', () => ({ CrawlPage: () => <p>Crawl content</p> }));
vi.mock('@/features/site_ai/Workspace', () => ({ SiteAiWorkspace: () => <p>Site AI content</p> }));
vi.mock('@/features/review/Page', () => ({ ReviewPage: () => <p>Review content</p> }));
vi.mock('@/features/llm_config/Page', () => ({ LLMConfigurationPage: () => <p>Configuration content</p> }));
vi.mock('@/features/conversations/Page', () => ({ ConversationsPage: () => <p>Conversation content</p> }));

const clients: QueryClient[] = [];
const setup = (children?: ReactNode) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  clients.push(client);
  render(<QueryClientProvider client={client}><ToastProvider><App />{children}</ToastProvider></QueryClientProvider>);
  return client;
};
const Probe = ({ name, read, pinned = false, automatic = true }: {
  name: string;
  read: () => Promise<string>;
  pinned?: boolean;
  automatic?: boolean;
}) => {
  useQuery({ queryKey: [name], queryFn: () => read(), staleTime: pinned ? 'static' : Infinity, meta: { autoRefresh: automatic } });
  return null;
};
const Counts = ({ read }: { read: (recompute?: boolean) => Promise<{ computed_at: number }> }) => {
  const { query, recompute } = useDisplayCountsQuery(['counts'], read);
  return query.data ? <CountsStamp computedAt={query.data.computed_at} busy={query.isFetching || recompute.isPending} onRecompute={() => recompute.mutate()} /> : null;
};
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const refresh = () => screen.getByRole('button', { name: 'Refresh live facts' });
const recompute = () => screen.getByRole('button', { name: 'Refresh counts' });
const counted = (at: number) => screen.getByText(`Updated ${formatTimestamp(at)}`);

beforeEach(() => {
  window.history.replaceState(null, '', '/overview');
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
});
afterEach(() => {
  cleanup();
  clients.splice(0).forEach((client) => client.clear());
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('shell refresh', () => {
  it('excludes timer opt-outs only from automatic refresh and never touches static or inactive queries', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    const live = vi.fn(async () => 'live');
    const queue = vi.fn(async () => 'queue');
    const currentLabel = vi.fn(async () => 'label');
    const terms = vi.fn(async () => 'terms');
    const pinned = vi.fn(async () => 'commit');
    const client = setup(<>
      <Probe name="live" read={live} />
      <Probe name="queue" read={queue} automatic={false} />
      <Probe name="currentLabel" read={currentLabel} automatic={false} />
      <Probe name="terms" read={terms} />
      <Probe name="commit" read={pinned} pinned />
    </>);
    client.setQueryData(['inactive'], 'cached');
    await waitFor(() => expect(pinned).toHaveBeenCalledTimes(1));

    await act(() => vi.advanceTimersByTimeAsync(30_000));
    await waitFor(() => expect(live).toHaveBeenCalledTimes(2));
    expect(terms).toHaveBeenCalledTimes(2);
    expect(queue).toHaveBeenCalledTimes(1);
    expect(currentLabel).toHaveBeenCalledTimes(1);
    expect(pinned).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(refresh()).toBeEnabled());

    fireEvent.click(refresh());
    await waitFor(() => expect(queue).toHaveBeenCalledTimes(2));
    expect(currentLabel).toHaveBeenCalledTimes(2);
    expect(live).toHaveBeenCalledTimes(3);
    expect(terms).toHaveBeenCalledTimes(3);
    expect(pinned).toHaveBeenCalledTimes(1);
    expect(client.getQueryState(['inactive'])?.isInvalidated).toBe(false);
    expect(client.getQueryData(['inactive'])).toBe('cached');
  });

  it('leaves count recomputation to the explicit block action, including after a recompute', async () => {
    const read = vi.fn(async (_recompute?: boolean) => ({ computed_at: 123 }));
    setup(<Counts read={read} />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh counts' })).toBeEnabled());
    const user = userEvent.setup();
    await user.click(refresh());
    await waitFor(() => expect(refresh()).toBeEnabled());
    await waitFor(() => expect(recompute()).toBeEnabled());
    expect(read.mock.calls).toEqual([[], []]);

    await user.click(screen.getByRole('button', { name: 'Refresh counts' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh counts' })).toBeEnabled());
    expect(read.mock.calls).toEqual([[], [], [true]]);
    await user.click(refresh());
    await waitFor(() => expect(read).toHaveBeenCalledTimes(4));
    expect(read).toHaveBeenLastCalledWith();
  });

  it.each(['manual', 'timer'])('keeps %s refresh ordinary while explicit-count observer notifications are held', async (source) => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const read = vi.fn(async (_recompute?: boolean) => ({ computed_at: 123 }));
    const client = setup(<Counts read={read} />);
    await waitFor(() => expect(recompute()).toBeEnabled());
    const pending = deferred<{ computed_at: number }>();
    read.mockImplementationOnce(() => pending.promise);
    const held: Array<() => void> = [];
    notifyManager.setScheduler((callback) => held.push(callback));
    try {
      await act(async () => { fireEvent.click(recompute()); });
      expect(read.mock.calls).toEqual([[], [true]]);
      await act(async () => { pending.resolve({ computed_at: 456 }); });
      expect(client.getQueryData(['counts'])).toEqual({ computed_at: 456 });
      expect(counted(123)).toBeVisible();
      expect(held.length).toBeGreaterThan(0);

      read.mockResolvedValue({ computed_at: 456 });
      if (source === 'timer') await act(() => vi.advanceTimersByTimeAsync(30_000));
      else await act(async () => { fireEvent.click(refresh()); });
      expect(read.mock.calls).toEqual([[], [true], []]);
      expect(counted(123)).toBeVisible();
    } finally {
      notifyManager.setScheduler(defaultScheduler);
      await act(async () => { held.splice(0).forEach((callback) => callback()); });
    }
    expect(counted(456)).toBeVisible();
  });

  it('shows explicit-count refresh state while retaining the previous timestamp, then publishes an explicit retry', async () => {
    const read = vi.fn(async (_recompute?: boolean) => ({ computed_at: 123 }));
    const client = setup(<Counts read={read} />);
    await waitFor(() => expect(recompute()).toBeEnabled());
    const pending = deferred<{ computed_at: number }>();
    read.mockImplementationOnce(() => pending.promise);
    fireEvent.click(recompute());
    await waitFor(() => expect(recompute()).toBeDisabled());
    expect(recompute()).toHaveAttribute('aria-busy', 'true');
    expect(counted(123)).toBeVisible();

    await act(async () => { pending.reject(new Error('measurement failed')); });
    const error = await screen.findByRole('alert');
    expect(error).toHaveTextContent('Could not refresh counts');
    expect(error).toHaveTextContent('measurement failed');
    await waitFor(() => expect(recompute()).toBeEnabled());
    expect(counted(123)).toBeVisible();
    expect(client.getQueryState(['counts'])?.status).toBe('success');

    fireEvent.click(refresh());
    await waitFor(() => expect(read).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(refresh()).toBeEnabled());
    await waitFor(() => expect(recompute()).toBeEnabled());
    expect(read.mock.calls).toEqual([[], [true], []]);
    read.mockResolvedValueOnce({ computed_at: 456 });
    fireEvent.click(recompute());
    expect(await screen.findByText(`Updated ${formatTimestamp(456)}`)).toBeVisible();
    await waitFor(() => expect(recompute()).toBeEnabled());
    expect(recompute()).toHaveAttribute('aria-busy', 'false');
    expect(read.mock.calls).toEqual([[], [true], [], [true]]);
  });

  it('prevents an older ordinary response from overwriting recomputed counts without cancelling other reads', async () => {
    const read = vi.fn(async (_recompute?: boolean) => ({ computed_at: 123 }));
    const other = vi.fn(async () => 'initial');
    const client = setup(<><Counts read={read} /><Probe name="other" read={other} /></>);
    await waitFor(() => expect(recompute()).toBeEnabled());
    const forced = deferred<{ computed_at: number }>();
    read.mockImplementationOnce(() => forced.promise);
    fireEvent.click(recompute());
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));

    const older = deferred<{ computed_at: number }>();
    const otherRead = deferred<string>();
    read.mockImplementationOnce(() => older.promise);
    other.mockImplementationOnce(() => otherRead.promise);
    fireEvent.click(refresh());
    await waitFor(() => expect(read).toHaveBeenCalledTimes(3));
    expect(other).toHaveBeenCalledTimes(2);

    await act(async () => { forced.resolve({ computed_at: 456 }); });
    expect(await screen.findByText(`Updated ${formatTimestamp(456)}`)).toBeVisible();
    await waitFor(() => expect(recompute()).toBeEnabled());
    expect(client.isFetching({ queryKey: ['other'], exact: true })).toBe(1);
    expect(refresh()).toBeDisabled();
    await act(async () => { older.resolve({ computed_at: 123 }); });
    expect(client.getQueryData(['counts'])).toEqual({ computed_at: 456 });
    expect(counted(456)).toBeVisible();
    await act(async () => { otherRead.resolve('updated'); });
    await waitFor(() => expect(refresh()).toBeEnabled());
    expect(read.mock.calls).toEqual([[], [true], []]);
  });

  it('advances Live only after the entire refresh succeeds and keeps Refresh busy until all reads finish', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const firstTime = new Date('2026-11-03T09:11:00Z');
    vi.setSystemTime(firstTime);
    const fast = vi.fn(async () => 'fast');
    const slow = vi.fn(async () => 'slow');
    const client = setup(<><Probe name="fast" read={fast} /><Probe name="slow" read={slow} /></>);
    await waitFor(() => expect(client.isFetching()).toBe(0));
    fireEvent.click(refresh());
    const stamp = await screen.findByText(`Live ${firstTime.toLocaleTimeString()}`);
    expect(stamp).not.toHaveAttribute('aria-live');

    const pending = deferred<string>();
    slow.mockImplementationOnce(() => pending.promise);
    vi.setSystemTime(new Date('2026-11-03T09:12:00Z'));
    fireEvent.click(refresh());
    expect(refresh()).toBeDisabled();
    expect(refresh()).toHaveAttribute('aria-busy', 'true');
    await waitFor(() => expect(fast).toHaveBeenCalledTimes(3));
    expect(refresh()).toBeDisabled();
    await act(async () => { pending.reject(new Error('slow read failed')); });
    await waitFor(() => expect(refresh()).toBeEnabled());
    expect(refresh()).toHaveAttribute('aria-busy', 'false');
    expect(screen.getByText(`Live ${firstTime.toLocaleTimeString()}`)).toBeVisible();

    fireEvent.click(refresh());
    expect(await screen.findByText(`Live ${new Date().toLocaleTimeString()}`)).toBeVisible();
  });

  it('does not count a cancelled read as a successful refresh', async () => {
    const read = vi.fn(async () => 'initial');
    const client = setup(<Probe name="live" read={read} />);
    await waitFor(() => expect(client.isFetching()).toBe(0));
    const pending = deferred<string>();
    read.mockImplementationOnce(() => pending.promise);
    fireEvent.click(refresh());
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    await act(() => client.cancelQueries({ queryKey: ['live'] }));
    await waitFor(() => expect(refresh()).toBeEnabled());
    expect(screen.getByText('Live not refreshed')).toBeVisible();
    await act(async () => { pending.resolve('late'); });
  });
});

describe('shell navigation', () => {
  it('preserves conversation detail routes and their package context', async () => {
    window.history.replaceState(null, '', '/conversations/42?package_id=7');
    setup();
    expect(await screen.findByText('Conversation content')).toBeVisible();
    expect(window.location.pathname).toBe('/conversations/42');
    expect(window.location.search).toBe('?package_id=7');
    expect(screen.getByRole('link', { name: 'LLM 对话' })).toHaveAttribute('aria-current', 'page');
    act(() => navigate('/conversations/new?package_id=7'));
    expect(window.location.pathname).toBe('/conversations/new');
    expect(window.location.search).toBe('?package_id=7');
    expect(document.title).toBe('LLM 对话 · Aichiver');
  });

  it('names the current route and focuses its heading only after push navigation', async () => {
    setup();
    const initial = screen.getByRole('heading', { level: 1, name: 'Overview' });
    expect(initial).not.toHaveFocus();
    expect(document.title).toBe('Overview · Aichiver');
    expect(screen.getByRole('link', { name: 'Overview' })).toHaveAttribute('aria-current', 'page');
    expect(window.scrollTo).not.toHaveBeenCalled();

    await userEvent.setup().click(screen.getByRole('link', { name: 'Archive' }));
    const archive = screen.getByRole('heading', { level: 1, name: 'Archive' });
    await waitFor(() => expect(archive).toHaveFocus());
    expect(window.scrollTo).toHaveBeenCalledWith(0, 0);
    expect(document.title).toBe('Archive · Aichiver');
    expect(screen.getByRole('link', { name: 'Archive' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Overview' })).not.toHaveAttribute('aria-current');

    refresh().focus();
    vi.mocked(window.scrollTo).mockClear();
    act(() => navigate('/crawl', { replace: true }));
    expect(refresh()).toHaveFocus();
    expect(document.title).toBe('Crawl · Aichiver');
    expect(window.scrollTo).not.toHaveBeenCalled();
    act(() => {
      window.history.replaceState(null, '', '/review');
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    expect(refresh()).toHaveFocus();
    expect(document.title).toBe('Review · Aichiver');
    expect(window.scrollTo).not.toHaveBeenCalled();
  });
});
