import { useMutation, useQueryClient } from '@tanstack/react-query';
import { overviewApi, overviewKeys } from './api';
import type { OperatorPayload } from './types';
import { PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { CountsStamp, estimatedUrlCount, useDisplayCountsQuery } from '@/shared/components/DisplayCounts';
import { useToast } from '@/shared/lib/toast';

const KeyValueList = ({ rows, emptyLabel }: {
  rows: Array<{ primary: string; secondary: string }>;
  emptyLabel: string;
}) => <ul className="list compact-list">
  {rows.length ? rows.map((row, index) => <li key={`${row.primary}-${index}`}><span>{row.primary}</span><span className="secondary">{row.secondary}</span></li>) : <li className="empty">{emptyLabel}</li>}
</ul>;

export const OperatorDashboard = () => {
  const { query: operator, recompute } = useDisplayCountsQuery(overviewKeys.operator, overviewApi.operator);
  return <QueryState query={operator}>
    {operator.data ? <Dashboard data={operator.data} busy={operator.isFetching || recompute.isPending} onRecompute={() => recompute.mutate()} /> : null}
  </QueryState>;
};

const Dashboard = ({ data, busy, onRecompute }: { data: OperatorPayload; busy: boolean; onRecompute: () => void }) => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const stop = useMutation({
    mutationFn: overviewApi.stopRun,
    onSuccess: (receipt) => {
      pushToast({
        kind: 'success',
        title: receipt.stopped ? 'Script run stopped' : 'Script run is no longer active',
        body: 'Stopping does not undo effects that already occurred.',
      });
      return queryClient.invalidateQueries({ queryKey: overviewKeys.operator });
    },
    onError: (error) => pushError('Could not stop script run', error),
  });
  const { db_schema: schema, execution_readiness: executionReadiness, authoring_preflight: preflight, counts } = data;
  const runtime = data.runtime.package_runtime;
  const { frontier, site_ai_packages: packages } = counts;
  const schemaRows = [
    { primary: 'DB schema', secondary: [schema.current_revision, schema.expected_revision].filter(Boolean).join(' / ') },
    ...(schema.status !== 'ready' ? [{ primary: 'Schema diagnostics', secondary: schema.reasons.join(' · ') }] : []),
    { primary: 'Execution readiness', secondary: executionReadiness.reasons[0] },
    { primary: 'Authoring preflight', secondary: preflight.reasons.join(' · ') || preflight.status },
  ];
  const frontierRows = [
    { primary: 'Estimated total', secondary: frontier.estimated_total === null ? 'Unavailable' : frontier.estimated_total.toLocaleString() },
  ];
  const scaleRows = [
    { primary: 'Packages', secondary: `${packages.total} total / ${packages.ready} ready / ${packages.waiting} waiting / ${packages.modifying} modifying / ${packages.unavailable} unavailable` },
    { primary: 'Waiting apexes', secondary: String(packages.waiting_apex) },
    { primary: 'Unfinished jobs', secondary: String(counts.authoring_workflows.unfinished) },
  ];
  const runtimeRows = [
    { primary: 'Cell target', secondary: String(runtime.cell_target) },
    { primary: 'Active runs', secondary: String(runtime.active_count) },
    { primary: 'Blocked packages', secondary: runtime.blocked_package_ids.length ? runtime.blocked_package_ids.map((id) => `#${id}`).join(', ') : 'None' },
  ];
  const countsFooter = <div className="section-actions"><CountsStamp computedAt={counts.computed_at} busy={busy} onRecompute={onRecompute} /></div>;

  return (
    <section className="workspace operator-dashboard" aria-label="Operator dashboard">
      <PageSection title="Schema & Gate" actions={<StatusBadge status={schema.status} />}>
        <KeyValueList rows={schemaRows} emptyLabel="Schema data unavailable" />
      </PageSection>
      <PageSection title="Runtime" actions={<StatusBadge tone={runtime.closed ? 'warn' : 'info'}>{runtime.closed ? 'Closed' : 'Open'}</StatusBadge>}>
        <KeyValueList rows={runtimeRows} emptyLabel="Runtime data unavailable" />
        {runtime.runs.length ? <div className="data-list dense">
          {runtime.runs.map((run) => <div className="data-row" key={run.run_id}><div><strong>Package #{run.package_id} · {run.entry}{run.function_name ? ` · ${run.function_name}` : ''}</strong><small>{run.run_id} · {run.state} · PID {run.pid ?? 'not started'}{run.url ? ` · ${run.url}` : ''}</small></div><button type="button" className="secondary" aria-label={`Stop run ${run.run_id}`} disabled={stop.isPending} onClick={() => stop.mutate(run.run_id)}>Stop</button></div>)}
        </div> : <p className="empty">No active script runs</p>}
        <p className="hint">Stop cancels a run; effects already produced are not rolled back.</p>
      </PageSection>
      <PageSection title="Frontier Queue" actions={<StatusBadge tone="info">{estimatedUrlCount(frontier.estimated_total)}</StatusBadge>}>
        <KeyValueList rows={frontierRows} emptyLabel="Frontier data unavailable" />
        {countsFooter}
      </PageSection>
      <PageSection title="Site AI Scale" actions={<StatusBadge tone="info">{packages.total} packages</StatusBadge>}>
        <KeyValueList rows={scaleRows} emptyLabel="Package counts unavailable" />
        {countsFooter}
      </PageSection>
    </section>
  );
};
