import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { KeyValueList, Panel } from '../components/Panel';
import { humanizeStatus, statusTone } from '../lib/status';

export const OperatorDashboard = () => {
  const operator = useQuery({ queryKey: ['operator'], queryFn: api.operator });

  const failed = operator.isError;
  const payload = operator.data;
  const loading = operator.isPending;

  const schema = payload?.schema ?? {};
  const readiness = payload?.readiness ?? {};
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
        { primary: 'Gate', secondary: readiness.reasons?.[0] ?? readiness.status ?? 'no gate reason' },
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
        { primary: 'Round', secondary: String(sweep.round_number ?? 0) },
        { primary: 'Watermark', secondary: `${sweep.watermark ?? 0} / scan ${sweep.scan_id ?? 0}` },
        { primary: 'Queue size', secondary: String(sweep.queue_size ?? 0) },
        { primary: 'Selected', secondary: String(sweep.selected_count ?? 0) },
        { primary: 'Unflushed', secondary: String(sweep.unflushed_outcomes ?? 0) },
      ];

  const packageRows = failed
    ? []
    : (siteAi.packages ?? []).map((row) => ({
        primary: `${row.apex_hostname ?? 'apex'} #${row.id}`,
        secondary: `${row.status ?? 'unknown'} / trial ${row.consecutive_successes ?? 0} / prod ${
          row.production_success_count ?? 0
        }`,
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
        pill={failed ? 'Unavailable' : loading ? 'Loading' : `round ${sweep.round_number ?? 0}`}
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
