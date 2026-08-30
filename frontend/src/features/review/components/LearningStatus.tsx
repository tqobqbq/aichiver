import { useQuery } from '@tanstack/react-query';
import { PageSection, QueryState, StatusBadge, toneFor } from '@/shared/components/Console';
import { formatPercent, formatTimestamp } from '@/shared/lib/format';
import { reviewApi, reviewKeys } from '../api';
import type { DurableCheckpoint } from '../types';

const durableCount = (available: boolean, value: number | null): number | string => (
  available && value !== null ? value : 'Unavailable'
);

const CheckpointCard = ({ checkpoint }: { checkpoint: DurableCheckpoint }) => (
  <article className="checkpoint-card">
    <header>
      <h3>{checkpoint.family}</h3>
      <StatusBadge tone={toneFor(checkpoint.state)}>{checkpoint.state}</StatusBadge>
    </header>
    <dl className="status-detail-grid">
      <div><dt>Generation</dt><dd>{checkpoint.generation ?? 'Not recorded'}</dd></div>
      <div><dt>Lineage</dt><dd>{checkpoint.lineage ?? 'Not recorded'}</dd></div>
      <div><dt>Feature schema</dt><dd>{checkpoint.feature_schema_version ?? 'Not recorded'}</dd></div>
      <div><dt>Samples</dt><dd>{checkpoint.sample_count ?? 'Not recorded'}</dd></div>
      <div><dt>Member updates</dt><dd>{checkpoint.member_update_counts?.join(' / ') || 'Not recorded'}</dd></div>
      <div><dt>Calibration</dt><dd>{checkpoint.calibration_contract ?? 'Not recorded'}</dd></div>
      <div><dt>Model digest</dt><dd>{checkpoint.family_model_digest ?? 'Not recorded'}</dd></div>
    </dl>
  </article>
);

export const LearningStatus = () => {
  const status = useQuery({ queryKey: reviewKeys.status, queryFn: reviewApi.learningStatus });
  const data = status.data;

  return (
    <QueryState
      loading={status.isPending}
      error={data ? null : status.error}
      staleError={data ? status.error : null}
      empty={false}
      refreshing={status.isFetching && !status.isPending}
      onRetry={() => void status.refetch()}
    >
      {data ? <div className="learning-status-layout">
        <PageSection
          title="Durable Learning Checkpoints"
          actions={<StatusBadge tone={data.policy.available ? toneFor(data.policy.mode) : 'bad'}>{data.policy.mode}</StatusBadge>}
        >
          <dl className="status-detail-grid policy-status-grid">
            <div><dt>Policy version</dt><dd>{data.policy.version ?? 'Unavailable'}</dd></div>
            <div><dt>Prediction</dt><dd>{data.policy.predict === undefined ? 'Unavailable' : data.policy.predict ? 'enabled' : 'disabled'}</dd></div>
            <div><dt>Updates</dt><dd>{data.policy.update === undefined ? 'Unavailable' : data.policy.update ? 'enabled' : 'disabled'}</dd></div>
            <div><dt>Admission</dt><dd>{data.policy.admission === undefined ? 'Unavailable' : data.policy.admission ? 'enabled' : 'disabled'}</dd></div>
            <div><dt>Ordinary gate</dt><dd>{data.policy.ordinary_gate === undefined ? 'Unavailable' : data.policy.ordinary_gate ? 'enabled' : 'disabled'}</dd></div>
            <div><dt>Expansion in V</dt><dd>{data.policy.expansion_in_value === undefined ? 'Unavailable' : data.policy.expansion_in_value ? 'enabled' : 'disabled'}</dd></div>
          </dl>
          {data.checkpoints.families.length ? (
            <div className="checkpoint-list">{data.checkpoints.families.map((checkpoint) => (
              <CheckpointCard checkpoint={checkpoint} key={checkpoint.family} />
            ))}</div>
          ) : <div className="state compact-state">No successful learning checkpoint</div>}
        </PageSection>
        <PageSection title="Durable Sweep Snapshot">
          {data.sweep ? (
            <dl className="status-detail-grid sweep-status-grid">
              <div><dt>Persisted cursor</dt><dd>{data.sweep.cursor}</dd></div>
              <div><dt>Fixed tail</dt><dd>{data.sweep.fixed_tail}</dd></div>
              <div><dt>Completion</dt><dd>{formatPercent(data.sweep.completion)}</dd></div>
              <div><dt>Threshold round</dt><dd>{data.sweep.threshold_round}</dd></div>
              <div><dt>Policy version</dt><dd>{data.sweep.urgency_policy_version}</dd></div>
              <div><dt>Sweep started</dt><dd>{formatTimestamp(data.sweep.sweep_started_at)}</dd></div>
          </dl>
          ) : <div className="state compact-state">No durable sweep snapshot</div>}
          <div className="durable-feedback">
            <strong>Durable feedback counts</strong>
            <dl className="status-detail-grid">
              <div><dt>Exact expansion</dt><dd>{durableCount(data.feedback.durable_counts_available, data.feedback.exact_expansion_count)}</dd></div>
              <div><dt>Lower-bound telemetry</dt><dd>{durableCount(data.feedback.durable_counts_available, data.feedback.lower_bound_telemetry_count)}</dd></div>
              <div><dt>Weak expansion</dt><dd>{durableCount(data.feedback.durable_counts_available, data.feedback.weak_expansion_count)}</dd></div>
            </dl>
            {!data.feedback.durable_counts_available ? <p>{data.feedback.reason ?? 'No durable feedback counters are available.'}</p> : null}
          </div>
        </PageSection>
      </div> : null}
    </QueryState>
  );
};
