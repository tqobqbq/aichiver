import { useQuery } from '@tanstack/react-query';
import { overviewApi, overviewKeys } from './api';
import { KeyValueList, Panel } from '@/shared/components/Panel';
import { humanizeStatus, statusTone } from '@/shared/lib/status';

export const OperatorDashboard = () => {
  const operator = useQuery({ queryKey: overviewKeys.operator, queryFn: overviewApi.operator });

  const failed = operator.isError;
  const payload = operator.data;
  const loading = operator.isPending;

  const schema = payload?.schema ?? {};
  const executionReadiness = payload?.execution_readiness ?? {};
  const runtime = payload?.runtime ?? {};
  const queue = payload?.frontier?.queue ?? {};
  const sweep = payload?.frontier?.runtime_queue ?? {};
  const siteAi = payload?.site_ai ?? {};

  const schemaRows = failed
    ? []
    : [
        {
          primary: 'DB schema',
          secondary: [schema.revision, schema.expected_revision].filter(Boolean).join(' / ') || 'revision unavailable',
        },
        { primary: 'Execution readiness', secondary: executionReadiness.reasons?.[0] ?? executionReadiness.status ?? 'no readiness reason' },
      ];

  const runtimeRows = failed
    ? []
    : (runtime.items ?? []).map((item) => ({
        primary: item.primary ?? 'Runtime check',
        secondary: `${item.status ?? 'unknown'} / ${item.secondary ?? 'status unavailable'}`,
      }));

  const frontierRows = failed
    ? []
    : [
        { primary: 'Total', secondary: String(queue.total ?? 0) },
        { primary: 'Eligible', secondary: String(queue.eligible ?? 0) },
        { primary: 'Suppressed', secondary: String(queue.suppressed ?? 0) },
        { primary: 'Failed', secondary: String(queue.failed ?? 0) },
      ];

  const sweepRows = failed
    ? []
    : [
        { primary: 'Persisted cursor', secondary: String(sweep.persisted_cursor ?? 0) },
        { primary: 'Volatile cursor', secondary: `${sweep.volatile_cursor ?? 0} / scan ${sweep.scan_id ?? 0}` },
        { primary: 'Queue size', secondary: String(sweep.queue_size ?? 0) },
        { primary: 'In flight', secondary: String(sweep.in_flight_count ?? 0) },
        { primary: 'Settled since flush', secondary: String(sweep.settled_since_flush ?? 0) },
      ];

  const packageRows = failed
    ? []
    : (siteAi.packages ?? []).map((row) => ({
        primary: `package #${row.id}`,
        secondary: `${row.status} / ${row.current_binding_count} current / ${row.pending_binding_count} pending`,
      }));

  return (
    <section className="workspace operator-dashboard" aria-label="Operator dashboard">
      {failed ? (
        <p className="error-banner" style={{ gridColumn: '1 / -1' }}>
          Operator overview failed to load: {operator.error.message}
        </p>
      ) : null}
      <Panel
        title="Schema & Gate"
        pill={failed ? 'Unavailable' : loading ? 'Loading' : humanizeStatus(schema.status)}
        pillTone={failed ? 'bad' : statusTone(schema.status)}
      >
        <KeyValueList rows={schemaRows} emptyLabel="Schema data unavailable" loading={loading} />
      </Panel>
      <Panel
        title="Runtime & Security"
        pill={failed ? 'Unavailable' : loading ? 'Loading' : humanizeStatus(runtime.status)}
        pillTone={failed ? 'bad' : statusTone(runtime.status)}
      >
        <KeyValueList rows={runtimeRows} emptyLabel="Runtime data unavailable" loading={loading} />
      </Panel>
      <Panel
        title="Frontier Queue"
        pill={failed ? 'Unavailable' : loading ? 'Loading' : `${queue.eligible ?? 0} ready`}
        pillTone={failed ? 'bad' : (queue.eligible ?? 0) > 0 ? 'ok' : 'info'}
      >
        <KeyValueList rows={frontierRows} emptyLabel="Frontier data unavailable" loading={loading} />
      </Panel>
      <Panel
        title="Sweep Status"
        pill={failed ? 'Unavailable' : loading ? 'Loading' : `cursor ${sweep.persisted_cursor ?? 0}`}
        pillTone={failed ? 'bad' : (sweep.queue_size ?? 0) > 0 ? 'ok' : 'info'}
      >
        <KeyValueList rows={sweepRows} emptyLabel="Sweep data unavailable" loading={loading} />
      </Panel>
      <Panel
        title="Site AI Packages"
        pill={failed ? 'Unavailable' : loading ? 'Loading' : `${siteAi.total ?? 0} packages`}
        pillTone={failed ? 'bad' : (siteAi.total ?? 0) > 0 ? 'ok' : 'info'}
      >
        <KeyValueList rows={packageRows} emptyLabel="Package data unavailable" loading={loading} />
      </Panel>
    </section>
  );
};
