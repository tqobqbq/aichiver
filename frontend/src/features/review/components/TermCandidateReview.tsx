import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, MinusCircle, X } from 'lucide-react';
import { JsonBlock, PageSection, QueryState, StatusBadge, toneFor } from '@/shared/components/Console';
import { useToast } from '@/shared/lib/toast';
import { reviewApi, reviewKeys } from '../api';
import { termDecisionPayload } from '../pagePayload';
import type { TermCandidate, TermDecision } from '../types';

const canPersist = (candidate: TermCandidate): boolean => {
  try {
    termDecisionPayload(candidate, 'approve');
    return true;
  } catch {
    return false;
  }
};

export const TermCandidateReview = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const candidates = useQuery({ queryKey: reviewKeys.terms, queryFn: reviewApi.termCandidates });
  const decision = useMutation({
    mutationFn: ({ candidate, value }: { candidate: TermCandidate; value: TermDecision }) => (
      reviewApi.termDecision(candidate.id, termDecisionPayload(candidate, value))
    ),
    onSuccess: async () => {
      pushToast({ kind: 'success', title: 'Term decision recorded' });
      await queryClient.invalidateQueries({ queryKey: reviewKeys.terms });
    },
    onError: (error) => pushError('Term decision failed', error),
  });
  const rows = candidates.data?.items ?? [];

  return (
    <PageSection title="Term Candidate Review" actions={<StatusBadge tone="info">{rows.length} candidates</StatusBadge>}>
      <QueryState
        loading={candidates.isPending}
        error={candidates.error}
        empty={!rows.length}
        emptyLabel="No term candidates"
        refreshing={candidates.isFetching && !candidates.isPending}
        onRetry={() => void candidates.refetch()}
      >
        <div className="term-candidate-list">
          {rows.map((candidate) => {
            const boundedEvidence = canPersist(candidate);
            return (
              <article className="term-candidate" key={candidate.id}>
                <header>
                  <div><span className="eyebrow">Candidate #{candidate.id}</span><h3>{candidate.term}</h3></div>
                  <StatusBadge tone={toneFor(candidate.status)}>{candidate.status ?? 'pending'}</StatusBadge>
                </header>
                {candidate.evidence ? (
                  <details className="detail-section" open>
                    <summary>Bounded content evidence</summary>
                    <JsonBlock value={candidate.evidence} />
                  </details>
                ) : <p className="muted-copy">No bounded evidence; approve and reject are disabled.</p>}
                <div className="term-decision-actions">
                  <button
                    type="button"
                    disabled={decision.isPending || !boundedEvidence}
                    onClick={() => decision.mutate({ candidate, value: 'approve' })}
                  ><Check size={16} />Approve</button>
                  <button
                    className="secondary"
                    type="button"
                    disabled={decision.isPending || !boundedEvidence}
                    onClick={() => decision.mutate({ candidate, value: 'reject' })}
                  ><X size={16} />Reject</button>
                  <button
                    className="secondary"
                    type="button"
                    disabled={decision.isPending}
                    onClick={() => decision.mutate({ candidate, value: 'abstain' })}
                  ><MinusCircle size={16} />Abstain</button>
                </div>
              </article>
            );
          })}
        </div>
      </QueryState>
    </PageSection>
  );
};
