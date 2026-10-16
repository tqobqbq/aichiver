import { useMemo, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Eye, RefreshCcw, ShieldOff } from 'lucide-react';
import { crawlApi, crawlKeys } from '../api';
import type { DomainCaptureItem, FrontierItem } from '../types';
import { domainKeys, domainsApi, type DomainItem } from '@/shared/api/domains';
import { frontierApi, frontierKeys } from '@/shared/api/frontier';
import { recomputeMeta } from '@/shared/api/refresh';
import { CursorLoadMore, PageSection, QueryState, StatusBadge, toneFor } from '@/shared/components/Console';
import { formatTimestamp } from '@/shared/lib/format';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';
import { useToast } from '@/shared/lib/toast';

export const FrontierState = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [domainId, setDomainId] = useState<number | null>(null);
  const frontier = useInfiniteQuery({
    queryKey: crawlKeys.frontierPage,
    queryFn: ({ pageParam }) => crawlApi.frontierPage(pageParam),
    initialPageParam: null as number | null,
    getNextPageParam: cursorFromPage,
  });
  // An explicit recompute makes the backend measure the display counts again;
  // the sweep round beside them is read live on every request.
  const recomputeCounts = () => queryClient.fetchQuery({
    queryKey: frontierKeys.summary,
    queryFn: () => frontierApi.summary(true),
    staleTime: 0,
  }).catch(() => undefined);
  const frontierSummary = useQuery({
    queryKey: frontierKeys.summary,
    queryFn: () => frontierApi.summary(),
    meta: recomputeMeta(recomputeCounts),
  });
  const domains = useInfiniteQuery({
    queryKey: domainKeys.all,
    queryFn: ({ pageParam }) => domainsApi.list(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
  });
  const domainCaptures = useInfiniteQuery({
    queryKey: crawlKeys.domainCaptures(domainId),
    queryFn: ({ pageParam }) => crawlApi.domainCaptures(domainId as number, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
    enabled: domainId !== null,
  });
  const frontierItems = useMemo(
    () => flattenCursorPages(frontier.data, (item: FrontierItem) => String(item.id)),
    [frontier.data],
  );
  const domainItems = useMemo(
    () => flattenCursorPages(domains.data, (item: DomainItem) => String(item.id)),
    [domains.data],
  );
  const captureItems = useMemo(
    () => flattenCursorPages(
      domainCaptures.data,
      (item: DomainCaptureItem) => `${item.kind}:${item.id}`,
    ),
    [domainCaptures.data],
  );
  const frontierAction = useMutation({
    mutationFn: ({ id, action, reason }: {
      id: number;
      action: 'retry' | 'suppress';
      reason?: string;
    }) => action === 'retry'
      ? crawlApi.retryFrontier(id)
      : crawlApi.suppressFrontier(id, reason ?? 'operator-suppressed'),
    onSuccess: (_result, variables) => {
      pushToast({
        kind: 'success',
        title: variables.action === 'retry'
          ? 'Frontier item queued again'
          : 'Frontier item suppressed',
      });
      void queryClient.invalidateQueries({ queryKey: frontierKeys.all });
    },
    onError: (error) => pushError('Frontier update failed', error),
  });
  const domainStatus = useMutation({
    mutationFn: ({ id, status }: { id: number; status: string }) =>
      crawlApi.updateDomainStatus(id, status),
    onSuccess: () => {
      pushToast({ kind: 'success', title: 'Domain status updated' });
      void queryClient.invalidateQueries({ queryKey: domainKeys.all });
    },
    onError: (error) => pushError('Domain update failed', error),
  });
  const suppress = (id: number) => {
    const reason = window.prompt('Suppression reason', 'operator-suppressed');
    if (reason !== null && reason.trim()) {
      frontierAction.mutate({ id, action: 'suppress', reason: reason.trim() });
    }
  };

  return (
    <div className="two-column">
      <PageSection title="Frontier" actions={frontierSummary.data ? <><StatusBadge tone="info">{frontierSummary.data.sweep ? `Cursor ${frontierSummary.data.sweep.persisted_cursor}` : 'No sweep round'}</StatusBadge><StatusBadge tone="info">{frontierSummary.data.counts.frontier.eligible} eligible</StatusBadge><span className="timestamp">Counted {formatTimestamp(frontierSummary.data.counts.computed_at)}</span><button className="secondary small" type="button" disabled={frontierSummary.isFetching} onClick={() => void recomputeCounts()}>Recompute</button></> : frontierSummary.isError ? <StatusBadge tone="bad">Summary unavailable</StatusBadge> : undefined}>
        <QueryState loading={frontier.isPending} error={!frontierItems.length ? frontier.error : null} staleError={frontierItems.length && !frontier.isFetchNextPageError ? frontier.error : null} empty={!frontierItems.length} emptyLabel="The frontier is empty" refreshing={frontier.isFetching && !frontier.isPending && !frontier.isFetchingNextPage} onRetry={() => void frontier.refetch()}>
          <div className="data-list dense">
            {frontierItems.map((item) => <div className="data-row" key={item.id}><div><strong>{item.url}</strong><small>Score {item.score} · topic {item.topic_score} · uncertainty {item.uncertainty} · processing failures {item.processing_consecutive_failures}{item.last_processing_error_kind ? ` · ${item.last_processing_error_kind}` : ''}{item.last_fetch_error_kind ? ` · fetch ${item.last_fetch_error_kind}` : ''}{item.last_http_status ? ` · HTTP ${item.last_http_status}` : ''}{item.suppression_reason ? ` · ${item.suppression_reason}` : ''}</small></div><div className="row-tools"><button className="icon-button secondary" type="button" title="Retry" aria-label={`Retry ${item.url}`} disabled={frontierAction.isPending} onClick={() => frontierAction.mutate({ id: item.id, action: 'retry' })}><RefreshCcw size={16} /></button><button className="icon-button secondary" type="button" title="Suppress" aria-label={`Suppress ${item.url}`} disabled={frontierAction.isPending} onClick={() => suppress(item.id)}><ShieldOff size={16} /></button></div></div>)}
          </div>
          <CursorLoadMore hasMore={frontier.hasNextPage} loading={frontier.isFetchingNextPage} error={cursorLoadError(frontier)} onLoad={() => void frontier.fetchNextPage()} onRetry={() => void frontier.fetchNextPage()} />
        </QueryState>
      </PageSection>

      <PageSection title="Domains">
        <QueryState loading={domains.isPending} error={!domainItems.length ? domains.error : null} staleError={domainItems.length && !domains.isFetchNextPageError ? domains.error : null} empty={!domainItems.length} emptyLabel="No domains have been discovered" refreshing={domains.isFetching && !domains.isPending && !domains.isFetchingNextPage} onRetry={() => void domains.refetch()}>
          <div className="data-list dense">
            {domainItems.map((item) => <div className={`data-row ${domainId === item.id ? 'selected' : ''}`} key={item.id}><div><strong>{item.apex_hostname}</strong><small>Package #{item.site_ai_package_id}{item.site_ai_package_waiting ? ` · waiting for #${item.pending_site_ai_package_id ?? '?'}` : ''}</small></div><div className="row-tools"><StatusBadge tone={item.site_ai_package_waiting ? 'warn' : toneFor(item.status)}>{item.site_ai_package_waiting ? 'waiting' : (item.status ?? 'unknown')}</StatusBadge><select aria-label={`Status for ${item.apex_hostname}`} value={item.status} disabled={domainStatus.isPending} onChange={(event) => domainStatus.mutate({ id: item.id, status: event.target.value })}><option value="active">Active</option><option value="paused">Paused</option><option value="banned">Banned</option></select><button className="icon-button secondary" type="button" title="View domain captures" aria-label={`View captures for ${item.apex_hostname}`} onClick={() => setDomainId(item.id)}><Eye size={16} /></button></div></div>)}
          </div>
          <CursorLoadMore hasMore={domains.hasNextPage} loading={domains.isFetchingNextPage} error={cursorLoadError(domains)} onLoad={() => void domains.fetchNextPage()} onRetry={() => void domains.fetchNextPage()} label="More domains" />
        </QueryState>
        {domainId !== null ? <QueryState loading={domainCaptures.isPending} error={!captureItems.length ? domainCaptures.error : null} staleError={captureItems.length && !domainCaptures.isFetchNextPageError ? domainCaptures.error : null} empty={!captureItems.length} emptyLabel="No captures for this domain" refreshing={domainCaptures.isFetching && !domainCaptures.isPending && !domainCaptures.isFetchingNextPage} onRetry={() => void domainCaptures.refetch()}><div className="data-list dense inset-list">{captureItems.map((row) => <div className="data-row" key={`${row.kind}:${row.id}`}><div><strong>{row.final_url}</strong><small>{row.kind.toUpperCase()} #{row.id} · {formatTimestamp(row.captured_at)} · HTTP {row.http_status ?? 'n/a'}</small></div></div>)}</div><CursorLoadMore hasMore={domainCaptures.hasNextPage} loading={domainCaptures.isFetchingNextPage} error={cursorLoadError(domainCaptures)} onLoad={() => void domainCaptures.fetchNextPage()} onRetry={() => void domainCaptures.fetchNextPage()} label="Older domain captures" /></QueryState> : null}
      </PageSection>
    </div>
  );
};
