import { useMemo } from 'react';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { crawlApi, crawlKeys } from '../api';
import type { ExecutionItem } from '../types';
import type { TraceTarget } from './ManualCapture';
import { CursorLoadMore, PageSection, QueryState, JsonBlock, formatUnix } from '@/shared/components/Console';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';

export const ExecutionState = ({
  traceTarget,
  onInspect,
}: {
  traceTarget: TraceTarget | null;
  onInspect: (target: TraceTarget) => void;
}) => {
  const executions = useInfiniteQuery({
    queryKey: crawlKeys.executions,
    queryFn: ({ pageParam }) => crawlApi.executions(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
  });
  const trace = useQuery({
    queryKey: crawlKeys.trace(traceTarget),
    queryFn: () => crawlApi.executionTrace(traceTarget!.kind, traceTarget!.id),
    enabled: traceTarget !== null,
  });
  const items = useMemo(
    () => flattenCursorPages(executions.data, (item: ExecutionItem) => `${item.kind}:${item.id}`),
    [executions.data],
  );

  return (
    <PageSection title="Executions">
      <QueryState loading={executions.isPending} error={!items.length ? executions.error : null} staleError={items.length && !executions.isFetchNextPageError ? executions.error : null} empty={!items.length} emptyLabel="No recent executions" refreshing={executions.isFetching && !executions.isPending && !executions.isFetchingNextPage} onRetry={() => void executions.refetch()}>
        <div className="data-list dense">{items.map((row) => <button className="data-row button-row-item" type="button" key={`${row.kind}-${row.id}`} onClick={() => onInspect({ kind: row.kind, id: row.id })}><div><strong>{row.final_url ?? 'Unknown URL'}</strong><small>{formatUnix(row.occurred_at)} · {row.kind.toUpperCase()} #{row.id} · package {row.package_id ?? 'n/a'}</small></div></button>)}</div>
        <CursorLoadMore hasMore={executions.hasNextPage} loading={executions.isFetchingNextPage} error={cursorLoadError(executions)} onLoad={() => void executions.fetchNextPage()} onRetry={() => void executions.fetchNextPage()} label="Older executions" />
      </QueryState>
      {traceTarget ? <QueryState loading={trace.isPending} error={!trace.data ? trace.error : null} staleError={trace.data ? trace.error : null} refreshing={trace.isFetching && !trace.isPending} onRetry={() => void trace.refetch()}><JsonBlock value={trace.data ?? {}} /></QueryState> : <div className="state compact-state">Select an execution to inspect its trace</div>}
    </PageSection>
  );
};
