import type { ReactNode } from 'react';
import type { UseInfiniteQueryResult, UseQueryResult } from '@tanstack/react-query';
import { AlertCircle, Inbox, LoaderCircle, RefreshCw } from 'lucide-react';
import { humanizeStatus, statusTone, type StatusTone } from '@/shared/lib/status';

type StateQuery = Pick<UseQueryResult, 'isPending' | 'isLoadingError' | 'isRefetchError' | 'isRefetching' | 'error' | 'refetch'>;
type CursorQuery = Pick<UseInfiniteQueryResult, 'hasNextPage' | 'isFetchingNextPage' | 'isFetchNextPageError' | 'error' | 'fetchNextPage'>;

export const QueryState = ({
  query,
  error,
  empty,
  emptyLabel = 'No records',
  refreshing = true,
  children,
}: {
  query: StateQuery;
  error?: Error | null;
  empty?: boolean;
  emptyLabel?: string;
  refreshing?: boolean;
  children: ReactNode;
}) => {
  if (query.isPending) return <div className="state"><LoaderCircle className="spin" size={20} /><span>Loading</span></div>;
  const failure = error ?? (query.isLoadingError ? query.error : null);
  const retry = <button className="secondary small" type="button" disabled={query.isRefetching} onClick={() => void query.refetch()}><RefreshCw size={14} />Retry</button>;
  if (failure) return <div className="state error" role="alert"><AlertCircle size={20} /><span>{failure.message}</span>{retry}</div>;
  return <>
    {query.isRefetchError ? <div className="query-stale" role="status"><AlertCircle size={14} /><span>Showing cached data. Refresh failed: {query.error?.message}</span>{retry}</div> : refreshing && query.isRefetching ? <div className="query-refreshing"><LoaderCircle className="spin" size={14} />Refreshing</div> : null}
    {empty ? <div className="state"><Inbox size={20} /><span>{emptyLabel}</span></div> : children}
  </>;
};

export const CursorLoadMore = ({ query, label = 'Load more' }: { query: CursorQuery; label?: string }) => {
  if (query.isFetchNextPageError) {
    return <div className="pagination-state error" role="alert"><span>{query.error?.message}</span><button className="secondary small" type="button" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}><RefreshCw size={14} />Retry</button></div>;
  }
  if (!query.hasNextPage) return null;
  return <button className="secondary load-more" type="button" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>{query.isFetchingNextPage ? <><LoaderCircle className="spin" size={15} />Loading</> : label}</button>;
};

export const JsonBlock = ({ value }: { value: unknown }) => (
  <pre className="code-block">{JSON.stringify(value, null, 2)}</pre>
);

export const PageSection = ({ title, actions, children }: { title: string; actions?: ReactNode; children: ReactNode }) => (
  <section className="page-section">
    <div className="section-title"><h2>{title}</h2>{actions ? <div className="section-actions">{actions}</div> : null}</div>
    {children}
  </section>
);

export const StatusBadge = ({ children, status, tone = statusTone(status) }: { children?: ReactNode; status?: string | null; tone?: StatusTone }) => (
  <span className={`badge ${tone}`}>{children ?? humanizeStatus(status)}</span>
);
