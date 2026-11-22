import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useCursorList } from '@/shared/lib/pagination';

interface Item { id: number; value: string }
const itemKey = (item: Item) => String(item.id);
const wrapperFor = (client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } })) =>
  ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('useCursorList', () => {
  it('preserves raw pages, deduplicates overlap and keeps flattened identity across equal refetches and renders', async () => {
    const first = { items: [{ id: 0, value: 'first' }], has_more: true, next_cursor: 0 };
    const second = { items: [{ id: 0, value: 'overlap' }, { id: 1, value: 'second' }], has_more: false, next_cursor: null };
    const fetchPage = vi.fn(async (cursor: number | null) => cursor === null ? first : second);
    const { result, rerender } = renderHook(() => useCursorList({ queryKey: ['list'], fetchPage, itemKey }), { wrapper: wrapperFor() });
    await waitFor(() => expect(result.current.items).toEqual(first.items));
    const initial = result.current.items;
    rerender();
    expect(result.current.items).toBe(initial);
    await act(async () => { await result.current.query.fetchNextPage(); });
    await waitFor(() => expect(result.current.items).toEqual([{ id: 0, value: 'first' }, { id: 1, value: 'second' }]));
    expect(result.current.query.data?.pages).toEqual([first, second]);
    expect(result.current.query.data?.pageParams).toEqual([null, 0]);
    const flattened = result.current.items;
    await act(async () => { await result.current.query.refetch(); });
    expect(result.current.items).toBe(flattened);
    expect(result.current.query.hasNextPage).toBe(false);
    expect(fetchPage.mock.calls).toEqual([[null], [0], [null], [0]]);
  });

  it('uses native append-error state and retries only the failed cursor', async () => {
    const fetchPage = vi.fn<(cursor: number | null) => Promise<{ items: Item[]; has_more: boolean; next_cursor: number | null }>>()
      .mockResolvedValueOnce({ items: [{ id: 1, value: 'first' }], has_more: true, next_cursor: 1 })
      .mockRejectedValueOnce(new Error('append offline'))
      .mockResolvedValueOnce({ items: [{ id: 2, value: 'second' }], has_more: false, next_cursor: null });
    const { result } = renderHook(() => useCursorList({ queryKey: ['append'], fetchPage, itemKey }), { wrapper: wrapperFor() });
    await waitFor(() => expect(result.current.query.isSuccess).toBe(true));
    await act(async () => { await result.current.query.fetchNextPage(); });
    await waitFor(() => expect(result.current.query.isFetchNextPageError).toBe(true));
    expect(result.current.query.isRefetchError).toBe(false);
    expect(result.current.items).toEqual([{ id: 1, value: 'first' }]);
    await act(async () => { await result.current.query.fetchNextPage(); });
    await waitFor(() => expect(result.current.items).toHaveLength(2));
    expect(fetchPage.mock.calls).toEqual([[null], [1], [1]]);
  });

  it('preserves enabled conditions without treating ID zero as absent', async () => {
    const fetchPage = vi.fn(async (_id: number, _cursor: string | null) => ({ items: [{ id: 0, value: 'zero' }], has_more: false, next_cursor: null as string | null }));
    const { result, rerender } = renderHook(({ id }: { id: number | null }) => useCursorList({
      queryKey: ['domain', id], fetchPage: (cursor: string | null) => fetchPage(id!, cursor), itemKey, enabled: id !== null,
    }), { wrapper: wrapperFor(), initialProps: { id: null as number | null } });
    expect(fetchPage).not.toHaveBeenCalled();
    rerender({ id: 0 });
    await waitFor(() => expect(result.current.items).toEqual([{ id: 0, value: 'zero' }]));
    expect(fetchPage).toHaveBeenCalledWith(0, null);
  });

  it('passes live polling and refresh metadata through without changing the query data shape', async () => {
    vi.useFakeTimers();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    const fetchPage = vi.fn(async (_cursor: number | null) => ({ items: [{ id: 1, value: 'active' }], has_more: false, next_cursor: null as number | null }))
      .mockResolvedValueOnce({ items: [{ id: 1, value: 'active' }], has_more: false, next_cursor: null })
      .mockResolvedValue({ items: [{ id: 1, value: 'done' }], has_more: false, next_cursor: null });
    const { result } = renderHook(() => useCursorList({
      queryKey: ['poll'], fetchPage, itemKey, meta: { refresh: 'manual' },
      refetchInterval: (query) => query.state.data?.pages.some((page) => page.items.some((item) => item.value === 'active')) ? 2500 : false,
    }), { wrapper: wrapperFor(client) });
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(result.current.items[0].value).toBe('active');
    await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
    expect(result.current.items[0].value).toBe('done');
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    expect(fetchPage).toHaveBeenCalledTimes(2);
    expect(client.getQueryCache().find({ queryKey: ['poll'] })?.meta).toEqual({ refresh: 'manual' });
  });
});
