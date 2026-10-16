import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiAuthoringPolicy } from '../types';
import { domainKeys } from '@/shared/api/domains';
import { QueryState } from '@/shared/components/Console';
import { Panel } from '@/shared/components/Panel';
import { useToast } from '@/shared/lib/toast';

export const AuthoringPolicy = () => {
  const policy = useQuery({
    queryKey: siteAiKeys.authoringPolicy,
    queryFn: siteAiApi.authoringPolicy,
  });

  return (
    <Panel title="Authoring policy">
      <QueryState loading={policy.isPending} error={policy.error}>
        {policy.data ? <PolicyFields key={JSON.stringify(policy.data)} policy={policy.data} /> : null}
      </QueryState>
    </Panel>
  );
};

const PolicyFields = ({ policy }: { policy: SiteAiAuthoringPolicy }) => {
  const queryClient = useQueryClient();
  const { pushError } = useToast();
  const [successWeight, setSuccessWeight] = useState(String(policy.success_weight));
  const [failureWeight, setFailureWeight] = useState(String(policy.failure_weight));
  const [thresholds, setThresholds] = useState(policy.thresholds);
  const update = useMutation({
    mutationFn: siteAiApi.updateAuthoringPolicy,
    onSuccess: (saved) => {
      setSuccessWeight(String(saved.success_weight));
      setFailureWeight(String(saved.failure_weight));
      setThresholds(saved.thresholds);
      queryClient.setQueryData(siteAiKeys.authoringPolicy, saved);
      void queryClient.invalidateQueries({ queryKey: domainKeys.all });
    },
    onError: (error) => pushError('Unable to save authoring policy', error),
  });

  return (
    <>
      <div className="inline-form">
        <label className="field">
          <span>Success weight</span>
          <input type="number" min={1} max={2_147_483_647} step={1} required value={successWeight} disabled={update.isPending}
            onChange={(event) => setSuccessWeight(event.target.value)}
            onBlur={(event) => {
              if (event.currentTarget.reportValidity() && Number(successWeight) !== policy.success_weight) {
                update.mutate({ success_weight: Number(successWeight) });
              }
            }} />
        </label>
        <label className="field">
          <span>Failure weight</span>
          <input type="number" min={1} max={2_147_483_647} step={1} required value={failureWeight} disabled={update.isPending}
            onChange={(event) => setFailureWeight(event.target.value)}
            onBlur={(event) => {
              if (event.currentTarget.reportValidity() && Number(failureWeight) !== policy.failure_weight) {
                update.mutate({ failure_weight: Number(failureWeight) });
              }
            }} />
        </label>
        <label className="field grow">
          <span>Thresholds (comma-separated)</span>
          <input value={thresholds} disabled={update.isPending}
            onChange={(event) => setThresholds(event.target.value)}
            onBlur={() => {
              if (thresholds !== policy.thresholds) update.mutate({ thresholds });
            }} />
        </label>
        <label className="field">
          <span>GLOBAL_NOTES</span>
          <select value={policy.global_notes_auto ? 'auto' : 'manual'} disabled={update.isPending}
            onChange={(event) => update.mutate({ global_notes_auto: event.target.value === 'auto' })}>
            <option value="auto">Auto</option>
            <option value="manual">Manual</option>
          </select>
        </label>
      </div>
      <p className="muted">Changes save automatically. Empty thresholds disable automatic authoring. Manual workflows do not consume automatic runs.</p>
      {update.isPending ? <p role="status">Saving policy…</p> : null}
    </>
  );
};
