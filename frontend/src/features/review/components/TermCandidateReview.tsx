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
      reviewApi.termDecision(candidate.id, { decision: value })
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
            <article className="term-candidate" key={candidate.id}>
              <header>
                <div><span className="eyebrow">Candidate #{candidate.id}</span><h3>{candidate.term}</h3></div>
                <StatusBadge tone={toneFor(candidate.status)}>{candidate.status}</StatusBadge>
              </header>
              {candidate.evidence ? (
                <details className="detail-section" open>
                  <summary>Current word statistics</summary>
                  <JsonBlock value={candidate.evidence} />
                </details>
              ) : null}
              {candidate.reviewed_at !== null ? (
                <details className="detail-section">
                  <summary>Latest review</summary>
                  <time>{new Date(candidate.reviewed_at * 1000).toLocaleString()}</time>
                </details>
              ) : null}
              <div className="term-decision-actions">
                <button
                  type="button"
                  disabled={decision.isPending}
                  onClick={() => decision.mutate({ candidate, value: 'approve' })}
                ><Check size={16} />Approve</button>
                <button
                  className="secondary"
                  type="button"
                  disabled={decision.isPending}
                  onClick={() => decision.mutate({ candidate, value: 'reject' })}
                ><X size={16} />Reject</button>
              </div>
            </article>
          ))}
        </div>
      </QueryState>
    </PageSection>
  );
};
