import { useEffect, useMemo } from 'react';
import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiJob, SiteAiJobState } from '../types';
import { domainKeys } from '@/shared/api/domains';
import { isLiveQuery } from '@/shared/api/refresh';
import { CursorLoadMore, QueryState } from '@/shared/components/Console';
import { Panel } from '@/shared/components/Panel';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';
import { humanizeStatus, statusTone } from '@/shared/lib/status';

export const ACTIVE_JOB_STATES = new Set<SiteAiJobState>([
  'queued', 'waiting_dependency', 'draining', 'cancelling', 'generating', 'validating', 'publishing',
]);

export const JobList = ({
  selectedJobId,
  onSelect,
}: {
  selectedJobId: number | null;
  onSelect: (jobId: number) => void;
}) => {
  const queryClient = useQueryClient();
  const jobs = useInfiniteQuery({
    queryKey: siteAiKeys.jobs,
    queryFn: ({ pageParam }) => siteAiApi.jobs(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
    refetchInterval: (query) => {
      const pages = query.state.data?.pages ?? [];
      return pages.some((page) => page.items?.some((job) => ACTIVE_JOB_STATES.has(job.state)))
        ? 2500
        : false;
    },
  });
  const jobItems = useMemo(
    () => flattenCursorPages(jobs.data, (row: SiteAiJob) => String(row.job_id)),
    [jobs.data],
  );

  useEffect(() => {
    if (selectedJobId === null && jobItems.length) onSelect(jobItems[0].job_id);
  }, [jobItems, onSelect, selectedJobId]);
  useEffect(() => {
    if (jobs.dataUpdatedAt === 0) return;
    void Promise.all([
      queryClient.invalidateQueries({ queryKey: domainKeys.all, exact: true }),
      queryClient.invalidateQueries({ queryKey: siteAiKeys.packages, predicate: isLiveQuery }),
    ]);
  }, [jobs.dataUpdatedAt, queryClient]);

  return (
    <Panel title="Authoring jobs" pill={`${jobItems.length}`} pillTone={jobs.isError ? 'bad' : null}>
      <QueryState
        loading={jobs.isPending}
        error={!jobItems.length ? jobs.error : null}
        empty={!jobItems.length}
        emptyLabel="No Site-AI authoring jobs"
      >
        <div className="data-list dense">
          {jobItems.map((row) => (
            <button
              type="button"
              className={`data-row button-row-item ${row.job_id === selectedJobId ? 'selected' : ''}`}
              key={row.job_id}
              onClick={() => onSelect(row.job_id)}
            >
              <div>
                <strong>#{row.job_id} · {row.operation}</strong>
                <small>apex {row.apex_domain_id ?? 'package scope'} · package {row.target_package_id ?? 'undecided'}</small>
                {row.wait_for_apex_id != null && <small>Waiting for apex {row.wait_for_apex_id}</small>}
              </div>
              <span className={`pill ${statusTone(row.state)}`}>{humanizeStatus(row.state)}</span>
            </button>
          ))}
        </div>
        <CursorLoadMore hasMore={jobs.hasNextPage} loading={jobs.isFetchingNextPage} error={cursorLoadError(jobs)} onLoad={() => void jobs.fetchNextPage()} onRetry={() => void jobs.fetchNextPage()} label="More jobs" />
      </QueryState>
    </Panel>
  );
};
