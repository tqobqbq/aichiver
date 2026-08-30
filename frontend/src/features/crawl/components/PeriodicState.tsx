import { useMemo } from 'react';
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { CirclePause, Play } from 'lucide-react';
import { crawlApi, crawlKeys } from '../api';
import type { CrawlPlanItem } from '../types';
import { CursorLoadMore, PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { formatTimestamp } from '@/shared/lib/format';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';
import { useToast } from '@/shared/lib/toast';

export const PeriodicState = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const plans = useInfiniteQuery({
    queryKey: crawlKeys.plans,
    queryFn: ({ pageParam }) => crawlApi.plans(pageParam),
    initialPageParam: null as number | null,
    getNextPageParam: cursorFromPage,
  });
  const planItems = useMemo(
    () => flattenCursorPages(plans.data, (item: CrawlPlanItem) => String(item.id)),
    [plans.data],
  );
  const update = useMutation({
    mutationFn: ({ id, expectedScheduleVersion, enabled }: {
      id: number;
      expectedScheduleVersion: number;
      enabled: boolean;
    }) => crawlApi.updatePlan(id, {
      expected_schedule_version: expectedScheduleVersion,
      enabled,
    }),
    onSuccess: () => {
      pushToast({ kind: 'success', title: 'Crawl plan updated' });
      void queryClient.invalidateQueries({ queryKey: crawlKeys.plans });
    },
    onError: (error) => {
      pushError('Plan update failed', error);
      void queryClient.invalidateQueries({ queryKey: crawlKeys.plans });
    },
  });

  return (
    <PageSection title="Crawl Plans">
      <QueryState loading={plans.isPending} error={!planItems.length ? plans.error : null} staleError={planItems.length && !plans.isFetchNextPageError ? plans.error : null} empty={!planItems.length} emptyLabel="No crawl plans are configured" refreshing={plans.isFetching && !plans.isPending && !plans.isFetchingNextPage} onRetry={() => void plans.refetch()}>
        <div className="data-list dense">{planItems.map((row) => <div className="data-row" key={row.id}><div><strong>{row.task_name}</strong><small>Package #{row.site_ai_package_id} · {row.apex_domain_id === null ? 'all apexes' : `apex #${row.apex_domain_id}`} · next {formatTimestamp(row.next_run_at)} · every {row.interval_seconds}s · failures {row.consecutive_failures}{row.last_error ? ` · ${row.last_error}` : ''}</small></div><div className="row-tools"><StatusBadge tone={row.enabled ? 'ok' : 'warn'}>{row.enabled ? 'enabled' : 'disabled'}</StatusBadge><button className="icon-button secondary" type="button" disabled={update.isPending} title={row.enabled ? 'Disable plan' : 'Enable plan'} aria-label={row.enabled ? `Disable ${row.task_name}` : `Enable ${row.task_name}`} onClick={() => update.mutate({ id: row.id, expectedScheduleVersion: row.schedule_version, enabled: !row.enabled })}>{row.enabled ? <CirclePause size={16} /> : <Play size={16} />}</button></div></div>)}</div>
        <CursorLoadMore hasMore={plans.hasNextPage} loading={plans.isFetchingNextPage} error={cursorLoadError(plans)} onLoad={() => void plans.fetchNextPage()} onRetry={() => void plans.fetchNextPage()} />
      </QueryState>
    </PageSection>
  );
};
