import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { StatusCard } from '../components/Panel';
import { humanizeStatus, statusTone } from '../lib/status';
import type { StatusTone } from '../api/types';

const errorCard = (label: string, error: Error) => (
  <StatusCard label={label} value="unavailable" tone="bad" detail={error.message} />
);

export const StatusGrid = () => {
  const readiness = useQuery({ queryKey: ['readiness'], queryFn: api.readiness });
  const frontier = useQuery({ queryKey: ['frontier-summary'], queryFn: api.frontierSummary });

  const payload = readiness.data;
  const summary = payload?.readiness_summary ?? {};
  const provider = payload?.ai_provider ?? {};
  const search = payload?.search ?? {};
  const governance = payload?.governance ?? {};

  const searchableCaptures = search.capture_count ?? 0;
  const metadataVisible = search.metadata_search_visible !== false;
  const contentSearch = search.content_search_enabled === true ? 'content enabled' : 'metadata only';
  const searchToneValue: StatusTone = metadataVisible ? (searchableCaptures > 0 ? 'ok' : 'info') : 'bad';

  const activePackages = governance.active_package_count ?? 0;
  const updatingPackages = governance.updating_package_count ?? 0;
  const waitingApexes = governance.waiting_apex_count ?? 0;

  const frontierData = frontier.data;
  const eligible = frontierData?.eligible_count ?? 0;
  const failed = frontierData?.failed_count ?? 0;

  return (
    <section className="status-grid" aria-label="Operational status">
      {readiness.isError ? (
        errorCard('Readiness', readiness.error)
      ) : (
        <StatusCard
          label="Readiness"
          loading={readiness.isPending}
          value={humanizeStatus(summary.status)}
          tone={statusTone(summary.status)}
          detail={summary.reasons?.[0] ?? 'No readiness reasons reported'}
        />
      )}
      {readiness.isError ? (
        errorCard('AI Provider', readiness.error)
      ) : (
        <StatusCard
          label="AI Provider"
          loading={readiness.isPending}
          value={humanizeStatus(provider.status)}
          tone={statusTone(provider.status)}
          detail={[provider.provider_name, provider.transport].filter(Boolean).join(' / ') || 'Provider metadata unavailable'}
        />
      )}
      {frontier.isError ? (
        errorCard('Frontier', frontier.error)
      ) : (
        <StatusCard
          label="Frontier"
          loading={frontier.isPending}
          value={`${eligible} ready`}
          tone={eligible > 0 ? 'ok' : failed > 0 ? 'warn' : 'info'}
          detail={`${frontierData?.total_count ?? 0} total / ${failed} failed / ${
            frontierData?.suppressed_count ?? 0
          } suppressed / sweep cursor ${frontierData?.sweep?.persisted_cursor ?? 0}`}
        />
      )}
      {readiness.isError ? (
        errorCard('Search Metadata', readiness.error)
      ) : (
        <StatusCard
          label="Search Metadata"
          loading={readiness.isPending}
          value={`${searchableCaptures} captures`}
          tone={searchToneValue}
          detail={search.ranking_visible === false ? 'Ranking unavailable' : `${contentSearch} / ranked search visible`}
        />
      )}
      {readiness.isError ? (
        errorCard('Site AI', readiness.error)
      ) : (
        <StatusCard
          label="Site AI"
          loading={readiness.isPending}
          value={`${activePackages} active`}
          tone={updatingPackages > 0 || waitingApexes > 0 ? 'warn' : activePackages > 0 ? 'ok' : 'info'}
          detail={`${updatingPackages} updating / ${waitingApexes} waiting apex / ${governance.unfinished_job_count ?? 0} unfinished jobs`}
        />
      )}
    </section>
  );
};
