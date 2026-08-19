import { useQuery } from '@tanstack/react-query';
import { overviewApi, overviewKeys } from './api';
import { QueryState, PageSection, StatusBadge, formatUnix } from '@/shared/components/Console';
import { OperatorDashboard } from '@/features/overview/OperatorDashboard';
import { StatusGrid } from '@/features/overview/StatusGrid';
import { SpaLink } from '@/shared/lib/navigation';

export const OverviewPage = () => {
  const executions = useQuery({ queryKey: overviewKeys.executions, queryFn: () => overviewApi.executions() });
  const captures = (executions.data?.items ?? []).slice(0, 12);
  return (
    <div className="page-stack">
      <StatusGrid />
      <OperatorDashboard />
      <PageSection title="Recent Activity" actions={<SpaLink className="text-link" href="/archive">Open archive</SpaLink>}>
        <QueryState loading={executions.isPending} error={!executions.data ? executions.error : null} staleError={executions.data ? executions.error : null} empty={!captures.length} emptyLabel="No recent activity" refreshing={executions.isFetching && !executions.isPending} onRetry={() => void executions.refetch()}>
          <div className="data-list">
            {captures.map((row) => (
              <div className="data-row" key={`${row.kind}-${row.id}`}>
                <div><strong>{String(row.final_url ?? 'Unknown URL')}</strong><small>Package {String(row.package_id ?? 'n/a')} · {formatUnix(row.captured_at)}</small></div>
                <StatusBadge tone="info">{row.kind.toUpperCase()}</StatusBadge>
              </div>
            ))}
          </div>
        </QueryState>
      </PageSection>
    </div>
  );
};
