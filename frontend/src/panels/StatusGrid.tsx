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

  const statusCounts = governance.status_counts ?? {};
  const activeScripts = governance.active_script_count ?? 0;
  const trialScripts = statusCounts.trial ?? 0;
  const validatedScripts = statusCounts.validated ?? 0;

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
          } suppressed / sweep round ${frontierData?.sweep?.round_number ?? 0}`}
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
        errorCard('Site Crawlers', readiness.error)
      ) : (
        <StatusCard
          label="Site Crawlers"
          loading={readiness.isPending}
          value={`${activeScripts} active`}
          tone={activeScripts > 0 ? 'ok' : validatedScripts > 0 ? 'warn' : 'info'}
          detail={`${validatedScripts} validated / ${trialScripts} trial`}
        />
      )}
    </section>
  );
};
