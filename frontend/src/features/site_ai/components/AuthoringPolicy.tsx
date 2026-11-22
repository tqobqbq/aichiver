import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiAuthoringPolicy } from '../types';
import { domainKeys } from '@/shared/api/domains';
import { PageSection, QueryState } from '@/shared/components/Console';
import { useToast } from '@/shared/lib/toast';

const thresholdValues = (value: string) => value.trim() === '' ? [] : value.split(',').map(Number);

export const AuthoringPolicy = () => {
  const policy = useQuery({ queryKey: siteAiKeys.authoringPolicy, queryFn: siteAiApi.authoringPolicy });
  return (
    <PageSection title="Authoring policy">
      <QueryState query={policy}>
        {policy.data ? <PolicyFields policy={policy.data} /> : null}
      </QueryState>
    </PageSection>
  );
};

const PolicyFields = ({ policy }: { policy: SiteAiAuthoringPolicy }) => {
  const queryClient = useQueryClient();
  const { pushError } = useToast();
  const [successDraft, setSuccessDraft] = useState<string | null>(null);
  const [failureDraft, setFailureDraft] = useState<string | null>(null);
  const [thresholdsDraft, setThresholdsDraft] = useState<string | null>(null);
  const [notesDraft, setNotesDraft] = useState<boolean | null>(null);
  const successWeight = successDraft ?? String(policy.success_weight);
  const failureWeight = failureDraft ?? String(policy.failure_weight);
  const thresholds = thresholdsDraft ?? policy.thresholds.join(',');
  const update = useMutation({
    mutationFn: siteAiApi.updateAuthoringPolicy,
    scope: { id: 'authoring-policy' },
    onSuccess: (saved, variables) => {
      queryClient.setQueryData(siteAiKeys.authoringPolicy, saved);
      if (variables.success_weight !== undefined) {
        setSuccessDraft((draft) => draft !== null && Number(draft) === variables.success_weight ? null : draft);
      }
      if (variables.failure_weight !== undefined) {
        setFailureDraft((draft) => draft !== null && Number(draft) === variables.failure_weight ? null : draft);
      }
      if (variables.thresholds !== undefined) {
        const submitted = variables.thresholds.join(',');
        setThresholdsDraft((draft) => draft !== null &&
          thresholdValues(draft).join(',') === submitted ? null : draft);
      }
      if (variables.global_notes_auto !== undefined) {
        setNotesDraft((draft) => draft === variables.global_notes_auto ? null : draft);
      }
      void queryClient.invalidateQueries({ queryKey: domainKeys.all });
    },
    onError: (error) => pushError('Unable to save authoring policy', error),
  });

  return (
    <>
      <div className="inline-form">
        <label className="field">
          <span>Success weight</span>
          <input type="number" min={1} max={2_147_483_647} step={1} required value={successWeight}
            onChange={(event) => setSuccessDraft(event.target.value)}
            onBlur={(event) => {
              if (event.currentTarget.reportValidity() && Number(successWeight) !== policy.success_weight) {
                update.mutate({ success_weight: Number(successWeight) });
              }
            }} />
        </label>
        <label className="field">
          <span>Failure weight</span>
          <input type="number" min={1} max={2_147_483_647} step={1} required value={failureWeight}
            onChange={(event) => setFailureDraft(event.target.value)}
            onBlur={(event) => {
              if (event.currentTarget.reportValidity() && Number(failureWeight) !== policy.failure_weight) {
                update.mutate({ failure_weight: Number(failureWeight) });
              }
            }} />
        </label>
        <label className="field grow">
          <span>Thresholds (comma-separated)</span>
          <input value={thresholds}
            onChange={(event) => {
              event.currentTarget.setCustomValidity('');
              setThresholdsDraft(event.target.value);
            }}
            onBlur={(event) => {
              const values = thresholdValues(thresholds);
              const valid = values.every((value, index) => Number.isInteger(value) &&
                value >= 1 && value <= 2_147_483_647 && (index === 0 || value > values[index - 1]));
              event.currentTarget.setCustomValidity(valid ? '' : 'Use strictly increasing integers from 1 to 2147483647.');
              if (event.currentTarget.reportValidity() && values.join(',') !== policy.thresholds.join(',')) {
                update.mutate({ thresholds: values });
              }
            }} />
        </label>
        <label className="field">
          <span>GLOBAL_NOTES</span>
          <select value={(notesDraft ?? policy.global_notes_auto) ? 'auto' : 'manual'}
            onChange={(event) => {
              const value = event.target.value === 'auto';
              setNotesDraft(value);
              update.mutate({ global_notes_auto: value });
            }}>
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
