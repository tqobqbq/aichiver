import { useState } from 'react';
import { useQuery, useQueryClient, type QueryKey, type UseQueryOptions, type UseQueryResult } from '@tanstack/react-query';

export interface RecordPage<T, C = string> {
  items: T[];
  has_more: boolean;
  next_cursor: C | null;
}

export interface ListParams<C = string> {
  offset: number;
  limit: number;
  q: string;
  match: 'exact' | 'contains';
  cursor?: C | null;
}

/** Cached adjacent pages supply keyset cursors; uncached jumps use a server offset. */
export const useRecordList = <T, C extends string | number = string>({ queryKey, fetchPage, ...options }: {
  queryKey: QueryKey;
  fetchPage: (params: ListParams<C>, signal: AbortSignal) => Promise<RecordPage<T, C>>;
} & Pick<UseQueryOptions<RecordPage<T, C>>, 'enabled' | 'refetchInterval'>): RecordList<T, C> => {
  const client = useQueryClient();
  const [page, setPage] = useState(1);
  const [limit, setLimit] = useState(25);
  const [search, setSearch] = useState<{ q: string; match: 'exact' | 'contains' }>({ q: '', match: 'exact' });
  const params = { ...search, limit, offset: (page - 1) * limit };
  const query = useQuery({
    ...options,
    queryKey: [...queryKey, 'table', params],
    queryFn: ({ signal }) => {
      const previous = page > 1 ? client.getQueryData<RecordPage<T, C>>([
        ...queryKey, 'table', { ...params, offset: params.offset - limit },
      ]) : undefined;
      return fetchPage(previous?.has_more && previous.next_cursor != null
        ? { ...params, offset: 0, cursor: previous.next_cursor } : params, signal);
    },
  });
  return {
    query, items: query.data?.items ?? [], page, limit, search,
    setPage,
    setLimit: (value: number) => { setLimit(value); setPage(1); },
    setSearch: (value: typeof search) => { setSearch(value); setPage(1); },
  };
};

export interface RecordList<T, C extends string | number = string> {
  query: UseQueryResult<RecordPage<T, C>, Error>;
  items: T[];
  page: number;
  limit: number;
  search: { q: string; match: 'exact' | 'contains' };
  setPage: (page: number) => void;
  setLimit: (limit: number) => void;
  setSearch: (search: RecordList<T, C>['search']) => void;
}
