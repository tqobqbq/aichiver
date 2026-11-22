import { useMemo } from 'react';
import { useInfiniteQuery, type InfiniteData, type QueryKey, type UseInfiniteQueryOptions } from '@tanstack/react-query';

interface CursorPage<T, C = string | number | null> {
  items: T[];
  has_more: boolean;
  next_cursor: C | null;
}

/** Flatten keyset pages while protecting the UI from an overlapping page. */
export const flattenCursorPages = <T, C>(
  data: InfiniteData<CursorPage<T, C>> | undefined,
  key: (item: T) => string,
): T[] => {
  const result: T[] = [];
  const seen = new Set<string>();
  for (const page of data?.pages ?? []) {
    for (const item of page.items) {
      const identity = key(item);
      if (seen.has(identity)) continue;
      seen.add(identity);
      result.push(item);
    }
  }
  return result;
};

export const cursorFromPage = <T, C>(page: CursorPage<T, C>): C | undefined =>
  page.has_more ? page.next_cursor ?? undefined : undefined;

type CursorListOptions<T, C extends string | number> = {
  queryKey: QueryKey;
  fetchPage: (cursor: C | null) => Promise<CursorPage<T, C>>;
  itemKey: (item: T) => string;
} & Pick<UseInfiniteQueryOptions<CursorPage<T, C>, Error, InfiniteData<CursorPage<T, C>, C | null>, QueryKey, C | null>,
  'enabled' | 'refetchInterval' | 'meta'>;

/** Keep itemKey stable so unchanged query data also keeps its flattened identity. */
export const useCursorList = <T, C extends string | number>({
  fetchPage, itemKey, ...options
}: CursorListOptions<T, C>) => {
  const query = useInfiniteQuery<
    CursorPage<T, C>, Error, InfiniteData<CursorPage<T, C>, C | null>, QueryKey, C | null
  >({
    ...options,
    // TanStack's conditional context leaves generic cursors unknown; both sources below are typed.
    queryFn: ({ pageParam }) => fetchPage(pageParam as C | null),
    initialPageParam: null,
    getNextPageParam: cursorFromPage<T, C>,
  });
  const items = useMemo(() => flattenCursorPages(query.data, itemKey), [query.data, itemKey]);
  return { query, items };
};
