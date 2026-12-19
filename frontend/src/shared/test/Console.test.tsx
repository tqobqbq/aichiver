import { useState, type ReactNode } from 'react';
import { QueryClient, QueryClientProvider, useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CursorLoadMore, QueryState, StatusBadge } from '@/shared/components/Console';

const clients: QueryClient[] = [];
const mount = (children: ReactNode) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  clients.push(client);
  render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
  return client;
};

afterEach(() => {
  clients.splice(0).forEach((client) => client.clear());
  vi.restoreAllMocks();
});

const Draft = () => {
  const [value, setValue] = useState('draft');
  return <input aria-label="Unsaved draft" value={value} onChange={(event) => setValue(event.target.value)} />;
};
const List = ({ read }: { read: () => Promise<string[]> }) => {
  const query = useQuery({ queryKey: ['items'], queryFn: read });
  return <QueryState query={query} empty={query.data?.length === 0} emptyLabel="Nothing saved">
    <ul>{query.data?.map((item) => <li key={item}>{item}</li>)}</ul>
    <Draft />
  </QueryState>;
};
interface Page { items: string[]; next: number | null }
const Pages = ({ read }: { read: (page: number) => Promise<Page> }) => {
  const query = useInfiniteQuery({
    queryKey: ['pages'],
    queryFn: ({ pageParam }) => read(pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.next ?? undefined,
  });
  return <QueryState query={query}>
    <ul>{query.data?.pages.flatMap((page) => page.items).map((item) => <li key={item}>{item}</li>)}</ul>
    <CursorLoadMore query={query} />
  </QueryState>;
};

describe('query state', () => {
  it('shows initial failures with a retry instead of inventing empty data', async () => {
    const read = vi.fn<() => Promise<string[]>>().mockRejectedValueOnce(new Error('offline')).mockResolvedValue(['one']);
    mount(<List read={read} />);
    expect(screen.getByText('Loading')).toBeVisible();
    expect(await screen.findByRole('alert')).toHaveTextContent('offline');
    expect(screen.queryByText('Nothing saved')).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('one')).toBeVisible();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it('allows an explicit retry of a static query that failed its initial read', async () => {
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(new Error('commit unavailable')).mockResolvedValue('commit content');
    const Content = () => {
      const query = useQuery({ queryKey: ['static-content'], queryFn: read, staleTime: 'static' });
      return <QueryState query={query}>{query.data}</QueryState>;
    };
    mount(<Content />);
    expect(await screen.findByRole('alert')).toHaveTextContent('commit unavailable');
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('commit content')).toBeVisible();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it('keeps cached children mounted and their drafts intact during failed refetches', async () => {
    const read = vi.fn<() => Promise<string[]>>().mockResolvedValue(['one']);
    const client = mount(<List read={read} />);
    const input = await screen.findByLabelText('Unsaved draft');
    await userEvent.setup().type(input, ' edited');
    read.mockRejectedValueOnce(new Error('refresh offline'));

    await act(() => client.refetchQueries({ type: 'active' }));

    expect(await screen.findByRole('status')).toHaveTextContent('Showing cached data. Refresh failed: refresh offline');
    expect(screen.getByText('one')).toBeVisible();
    expect(screen.getByLabelText('Unsaved draft')).toBe(input);
    expect(input).toHaveValue('draft edited');
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument());
    expect(input).toHaveValue('draft edited');
  });

  it('exposes refetch failures even when the cached result is empty', async () => {
    const read = vi.fn<() => Promise<string[]>>().mockResolvedValue([]);
    const client = mount(<List read={read} />);
    expect(await screen.findByText('Nothing saved')).toBeVisible();
    read.mockRejectedValueOnce(new Error('empty refresh offline'));
    await act(() => client.refetchQueries({ type: 'active' }));
    expect(await screen.findByRole('status')).toHaveTextContent('empty refresh offline');
    expect(screen.getByText('Nothing saved')).toBeVisible();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument());
    expect(read).toHaveBeenCalledTimes(3);
  });
});

describe('cursor load more', () => {
  it('keeps loaded pages and retries only the failed append, not the list', async () => {
    const read = vi.fn(async (page: number): Promise<Page> => ({ items: [`page-${page}`], next: page === 0 ? 1 : null }));
    mount(<Pages read={read} />);
    await screen.findByText('page-0');
    read.mockRejectedValueOnce(new Error('append offline'));
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Load more' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('append offline');
    expect(screen.getByText('page-0')).toBeVisible();
    expect(screen.queryByText(/Showing cached data/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('page-1')).toBeVisible();
    expect(read.mock.calls.map(([page]) => page)).toEqual([0, 1, 1]);
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
  });

  it('shows list refetch failures above the cached pages, not as append errors', async () => {
    const read = vi.fn(async (page: number): Promise<Page> => ({ items: [`page-${page}`], next: 1 }));
    const client = mount(<Pages read={read} />);
    await screen.findByText('page-0');
    read.mockRejectedValueOnce(new Error('list offline'));
    await act(() => client.refetchQueries({ type: 'active' }));

    expect(await screen.findByRole('status')).toHaveTextContent('list offline');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Load more' })).toBeVisible();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument());
    expect(read.mock.calls.map(([page]) => page)).toEqual([0, 0, 0]);
  });
});

it('keeps state labels visible alongside the shared status colors', () => {
  render(<><StatusBadge status="waiting_dependency" /><StatusBadge status="disabled" /><StatusBadge status="unknown_state" /></>);
  expect(screen.getByText('waiting dependency')).toHaveClass('badge', 'warn');
  expect(screen.getByText('disabled')).toHaveClass('badge', 'neutral');
  expect(screen.getByText('unknown state')).toHaveClass('badge', 'neutral');
});
