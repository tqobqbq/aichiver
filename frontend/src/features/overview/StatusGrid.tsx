import { useQuery } from '@tanstack/react-query';
import { overviewApi, overviewKeys } from './api';
import { StatusCard } from '@/shared/components/Panel';
import { humanizeStatus, statusTone } from '@/shared/lib/status';
import type { StatusTone } from '@/shared/lib/status';
import type { RuntimeSlotStatus } from './types';

const errorCard = (label: string, error: Error) => (
  <StatusCard label={label} value="unavailable" tone="bad" detail={error.message} />
);

const runtimeStatus = (slot: RuntimeSlotStatus | undefined): string => {
  if (slot?.disabled) return 'disabled';
  if (slot?.degraded) return 'degraded';
  if (slot?.state) return slot.state;
  if (slot?.ready) return 'ready';
  if (slot?.available === false) return 'unavailable';
  if (slot?.available) return 'available';
  return 'unknown';
};

const runtimeTone = (slot: RuntimeSlotStatus | undefined): StatusTone => {
  if (slot?.disabled) return 'info';
  if (slot?.degraded) return 'warn';
  if (slot?.ready) return 'ok';
  if (slot?.available === false) return 'bad';
  return statusTone(slot?.state);
};

const runtimeDetail = (slot: RuntimeSlotStatus | undefined): string => {
  if (!slot) return 'No runtime status reported';
  const availability = slot.available === true
    ? 'Available'
    : slot.available === false
      ? 'Unavailable'
      : 'Availability unknown';
  return slot.error_kind ? `${availability} / ${slot.error_kind}` : availability;
};

const runtimeCard = (
  label: string,
  slot: RuntimeSlotStatus | undefined,
  loading: boolean,
) => (
  <StatusCard
    label={label}
    loading={loading}
    value={humanizeStatus(runtimeStatus(slot))}
    tone={runtimeTone(slot)}
    detail={runtimeDetail(slot)}
  />
);

export const StatusGrid = () => {
  const readiness = useQuery({
    queryKey: overviewKeys.readiness,
    queryFn: overviewApi.readiness,
  });
  const frontier = useQuery({
    queryKey: overviewKeys.frontier,
    queryFn: overviewApi.frontier,
  });

  const payload = readiness.data;
  const summary = payload?.execution_readiness ?? {};
  const runtimeSlots = payload?.runtime_slots;
  const authoringPreflight = payload?.authoring_preflight;
  const provider = authoringPreflight?.provider;
  const search = payload?.search ?? {};
  const governance = payload?.governance ?? {};

  const searchableCaptures = search.capture_count ?? 0;
  const metadataVisible = search.metadata_search_visible !== false;
  const contentSearch = search.content_search_enabled === true
    ? 'content enabled'
    : 'metadata only';
  const searchToneValue: StatusTone = metadataVisible
    ? searchableCaptures > 0 ? 'ok' : 'info'
    : 'bad';

  const activePackages = governance.active_package_count ?? 0;
  const updatingPackages = governance.updating_package_count ?? 0;
  const waitingApexes = governance.waiting_apex_count ?? 0;

  const frontierData = frontier.data;
  const eligible = frontierData?.eligible_count ?? 0;
  const failed = frontierData?.failed_count ?? 0;
  const frontierDetail = [
    `${frontierData?.total_count ?? 0} total`,
    `${failed} failed`,
    `${frontierData?.suppressed_count ?? 0} suppressed`,
    `sweep cursor ${frontierData?.sweep?.persisted_cursor ?? 0}`,
  ].join(' / ');
  const packageDetail = [
    `${updatingPackages} updating`,
    `${waitingApexes} waiting apex`,
    `${governance.unfinished_job_count ?? 0} unfinished jobs`,
  ].join(' / ');

  return (
    <section className="status-planes" aria-label="Operational status">
      <div className="status-plane" aria-label="Execution status">
        <h2>Execution</h2>
        <div className="status-grid">
          {readiness.isError
            ? errorCard('Execution runtime', readiness.error)
            : runtimeCard(
                'Execution runtime',
                runtimeSlots?.execution,
                readiness.isPending,
              )}
          {readiness.isError
            ? errorCard('Execution readiness', readiness.error)
            : (
                <StatusCard
                  label="Execution readiness"
                  loading={readiness.isPending}
                  value={humanizeStatus(summary.status)}
                  tone={statusTone(summary.status)}
                  detail={summary.reasons?.[0] ?? 'No execution readiness reasons reported'}
                />
              )}
          {frontier.isError
            ? errorCard('Frontier', frontier.error)
            : (
                <StatusCard
                  label="Frontier"
                  loading={frontier.isPending}
                  value={`${eligible} ready`}
                  tone={eligible > 0 ? 'ok' : failed > 0 ? 'warn' : 'info'}
                  detail={frontierDetail}
                />
              )}
          {readiness.isError
            ? errorCard('Search metadata', readiness.error)
            : (
                <StatusCard
                  label="Search metadata"
                  loading={readiness.isPending}
                  value={`${searchableCaptures} captures`}
                  tone={searchToneValue}
                  detail={search.ranking_visible === false
                    ? 'Ranking unavailable'
                    : `${contentSearch} / ranked search visible`}
                />
              )}
        </div>
      </div>
      <div className="status-plane" aria-label="Learning status">
        <h2>Learning</h2>
        <div className="status-grid">
          {readiness.isError
            ? errorCard('Learning runtime', readiness.error)
            : runtimeCard(
                'Learning runtime',
                runtimeSlots?.learning,
                readiness.isPending,
              )}
        </div>
      </div>
      <div className="status-plane" aria-label="Governance status">
        <h2>Governance</h2>
        <div className="status-grid">
          {readiness.isError
            ? errorCard('Governance runtime', readiness.error)
            : runtimeCard(
                'Governance runtime',
                runtimeSlots?.governance,
                readiness.isPending,
              )}
          {readiness.isError
            ? errorCard('Package facts', readiness.error)
            : (
                <StatusCard
                  label="Package facts"
                  loading={readiness.isPending}
                  value={`${activePackages} active`}
                  tone={updatingPackages > 0 || waitingApexes > 0
                    ? 'warn'
                    : activePackages > 0 ? 'ok' : 'info'}
                  detail={packageDetail}
                />
              )}
        </div>
      </div>
      <div className="status-plane" aria-label="Authoring status">
        <h2>Authoring</h2>
        <div className="status-grid">
          {readiness.isError
            ? errorCard('Authoring runtime', readiness.error)
            : runtimeCard(
                'Authoring runtime',
                runtimeSlots?.authoring,
                readiness.isPending,
              )}
          {readiness.isError
            ? errorCard('Authoring preflight', readiness.error)
            : (
                <StatusCard
                  label="Authoring preflight"
                  loading={readiness.isPending}
                  value={humanizeStatus(authoringPreflight?.status)}
                  tone={statusTone(authoringPreflight?.status)}
                  detail={authoringPreflight?.reasons?.[0] ?? 'No preflight reasons reported'}
                />
              )}
          {readiness.isError
            ? errorCard('Authoring provider', readiness.error)
            : (
                <StatusCard
                  label="Authoring provider"
                  loading={readiness.isPending}
                  value={humanizeStatus(provider?.status)}
                  tone={statusTone(provider?.status)}
                  detail={[
                    provider?.provider_name,
                    provider?.transport,
                  ].filter(Boolean).join(' / ')
                    || provider?.reason
                    || 'Provider metadata unavailable'}
                />
              )}
        </div>
      </div>
    </section>
  );
};
