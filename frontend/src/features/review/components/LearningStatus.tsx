import { useQuery } from '@tanstack/react-query';
import { PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { formatPercent, formatTimestamp } from '@/shared/lib/format';
import { reviewApi, reviewKeys } from '../api';

export const LearningStatus = () => {
  const status = useQuery({ queryKey: reviewKeys.status, queryFn: reviewApi.learningStatus });
  const data = status.data;

  return (
    <QueryState query={status}>
      {data ? <div className="learning-status-layout">
        <PageSection
          title="Durable Learning Checkpoint"
          actions={<StatusBadge status={data.policy.learning_enabled ? 'ready' : 'disabled'} tone={data.policy.learning_enabled ? undefined : 'bad'} />}
        >
          <dl className="status-detail-grid policy-status-grid">
            <div><dt>Policy version</dt><dd>{data.policy.version ?? 'unavailable'}</dd></div>
            <div><dt>Page model</dt><dd>{data.checkpoint.state}{data.checkpoint.bytes != null ? ` · ${data.checkpoint.bytes} bytes` : ''}</dd></div>
          </dl>
          {data.policy.error ? <p className="evidence-warning">Learning disabled: {data.policy.error}</p> : null}
        </PageSection>
        <PageSection title="Durable Sweep Snapshot">
          {data.sweep ? (
            <dl className="status-detail-grid sweep-status-grid">
              <div><dt>Persisted cursor</dt><dd>{data.sweep.persisted_cursor}</dd></div>
              <div><dt>Fixed tail</dt><dd>{data.sweep.fixed_tail}</dd></div>
              <div><dt>Completion</dt><dd>{formatPercent(data.sweep.completion)}</dd></div>
              <div><dt>Threshold round</dt><dd>{data.sweep.threshold_round}</dd></div>
              <div><dt>Urgency policy</dt><dd><code>{data.sweep.urgency_policy_state}</code></dd></div>
              <div><dt>Sweep started</dt><dd>{formatTimestamp(data.sweep.sweep_started_at)}</dd></div>
          </dl>
          ) : <div className="state compact-state">No durable sweep snapshot</div>}
        </PageSection>
      </div> : null}
    </QueryState>
  );
};
