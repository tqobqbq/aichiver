import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { QueryState, PageSection, StatusBadge, formatUnix, toneFor } from '../components/Console';
import { OperatorDashboard } from '../panels/OperatorDashboard';
import { StatusGrid } from '../panels/StatusGrid';
import { SpaLink } from '../lib/navigation';

export const OverviewPage = () => {
  const executions = useQuery({ queryKey: ['executions', 'recent', 'overview'], queryFn: () => api.executions() });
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
                <StatusBadge tone={toneFor(row.status)}>{String(row.status ?? 'unknown')}</StatusBadge>
              </div>
            ))}
          </div>
        </QueryState>
      </PageSection>
    </div>
  );
};
