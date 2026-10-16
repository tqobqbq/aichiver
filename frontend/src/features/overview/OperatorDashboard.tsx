import { useQuery, useQueryClient } from '@tanstack/react-query';
import { overviewApi, overviewKeys } from './api';
import { recomputeMeta } from '@/shared/api/refresh';
import { KeyValueList, Panel } from '@/shared/components/Panel';
import { formatTimestamp } from '@/shared/lib/format';
import { humanizeStatus, statusTone } from '@/shared/lib/status';

/** State the instant the backend measured these counts, never the fetch time. */
const CountsFooter = ({ computedAt, recomputing, onRecompute }: {
  computedAt: number;
  recomputing: boolean;
  onRecompute: () => void;
}) => (
  <div className="section-actions">
    <span className="timestamp">Counted {formatTimestamp(computedAt)}</span>
    <button className="secondary small" type="button" disabled={recomputing} onClick={onRecompute}>
      Recompute
    </button>
  </div>
);

export const OperatorDashboard = () => {
  const queryClient = useQueryClient();
  // An explicit recompute makes the backend measure the counts again. Failures
  // land in the query cache and render through the request error state.
  const recompute = () => queryClient.fetchQuery({
    queryKey: overviewKeys.operator,
    queryFn: () => overviewApi.operator(true),
    staleTime: 0,
  }).catch(() => undefined);
  const operator = useQuery({
    queryKey: overviewKeys.operator,
    queryFn: () => overviewApi.operator(),
    meta: recomputeMeta(recompute),
  });

  if (operator.isPending) {
    return <p aria-busy="true">Loading operator overview…</p>;
  }
  if (operator.isError) {
    return <p className="error-banner">Operator overview failed to load: {operator.error.message}</p>;
  }

  const { schema, execution_readiness: executionReadiness, counts, site_ai: siteAi } = operator.data;
  const { frontier, site_ai_packages: packages } = counts;
  const schemaRows = [
    {
      primary: 'DB schema',
      secondary: [schema.revision, schema.expected_revision].filter(Boolean).join(' / ') || 'revision unavailable',
    },
    { primary: 'Execution readiness', secondary: executionReadiness.reasons[0] ?? executionReadiness.status },
  ];
  const frontierRows = [
    { primary: 'Total', secondary: String(frontier.total) },
    { primary: 'Eligible', secondary: String(frontier.eligible) },
    { primary: 'Suppressed', secondary: String(frontier.suppressed) },
    { primary: 'Failed', secondary: String(frontier.failed) },
  ];
  const scaleRows = [
    { primary: 'Packages', secondary: `${packages.total} total / ${packages.active} active / ${packages.updating} updating` },
    { primary: 'Waiting apexes', secondary: String(packages.waiting_apex) },
    { primary: 'Unfinished jobs', secondary: String(counts.llm_jobs.unfinished) },
  ];
  const packageRows = siteAi.packages.map((row) => ({
    primary: `package #${row.id}`,
    secondary: `${row.status} / ${row.current_binding_count} current / ${row.pending_binding_count} pending`,
  }));
  const countsFooter = (
    <CountsFooter
      computedAt={counts.computed_at}
      recomputing={operator.isFetching}
      onRecompute={() => void recompute()}
    />
  );

  return (
    <section className="workspace operator-dashboard" aria-label="Operator dashboard">
      <Panel
        title="Schema & Gate"
        pill={humanizeStatus(schema.status)}
        pillTone={statusTone(schema.status)}
      >
        <KeyValueList rows={schemaRows} emptyLabel="Schema data unavailable" />
      </Panel>
      <Panel
        title="Frontier Queue"
        pill={`${frontier.eligible} ready`}
        pillTone={frontier.eligible > 0 ? 'ok' : 'info'}
      >
        <KeyValueList rows={frontierRows} emptyLabel="Frontier data unavailable" />
        {countsFooter}
      </Panel>
      <Panel
        title="Site AI Scale"
        pill={`${packages.total} packages`}
        pillTone={packages.total > 0 ? 'ok' : 'info'}
      >
        <KeyValueList rows={scaleRows} emptyLabel="Package counts unavailable" />
        {countsFooter}
      </Panel>
      <Panel
        title="Site AI Packages"
        pill={`${packageRows.length} shown`}
        pillTone={packageRows.length > 0 ? 'ok' : 'info'}
      >
        <KeyValueList rows={packageRows} emptyLabel="Package data unavailable" />
      </Panel>
    </section>
  );
};
