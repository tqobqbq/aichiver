import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, X } from 'lucide-react';
import { JsonBlock, PageSection, QueryState, StatusBadge, toneFor } from '@/shared/components/Console';
import { useToast } from '@/shared/lib/toast';
import { reviewApi, reviewKeys } from '../api';
import type { TermCandidate, TermDecision } from '../types';

export const TermCandidateReview = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const candidates = useQuery({ queryKey: reviewKeys.terms, queryFn: reviewApi.termCandidates });
  const decision = useMutation({
    mutationFn: ({ candidate, value }: { candidate: TermCandidate; value: TermDecision }) => (
      reviewApi.termDecision(candidate.term, { decision: value })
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
          {rows.map((candidate) => (
            <article className="term-candidate" key={candidate.term}>
              <header>
                <div><span className="eyebrow">Domain term</span><h3>{candidate.term}</h3></div>
                <StatusBadge tone={toneFor(candidate.status)}>{candidate.status}</StatusBadge>
              </header>
              <details className="detail-section" open>
                <summary>Current word statistics</summary>
                <JsonBlock value={candidate} />
              </details>
              <div className="term-decision-actions">
                <button
                  type="button"
                  disabled={decision.isPending}
                  onClick={() => decision.mutate({ candidate, value: 'pin' })}
                ><Check size={16} />Pin</button>
                <button
                  className="secondary"
                  type="button"
                  disabled={decision.isPending}
                  onClick={() => decision.mutate({ candidate, value: 'veto' })}
                ><X size={16} />Exclude</button>
                <button className="secondary" type="button" disabled={decision.isPending}
                  onClick={() => decision.mutate({ candidate, value: 'clear' })}>Use automatic decision</button>
              </div>
            </article>
          ))}
        </div>
      </QueryState>
    </PageSection>
  );
};
