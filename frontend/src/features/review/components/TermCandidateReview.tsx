import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, X } from 'lucide-react';
import { PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { formatPercent } from '@/shared/lib/format';
import { humanizeStatus } from '@/shared/lib/status';
import { useToast } from '@/shared/lib/toast';
import { reviewApi, reviewKeys } from '../api';
import type { TermCandidate, TermDecision, TermEvidenceStatus } from '../types';
import './TermCandidateReview.css';

const evidenceLabels: Record<TermEvidenceStatus, string> = {
  contrasting: 'Far more frequent in later positives than in reference pages',
  pending: 'Awaiting later evidence',
  unobserved: 'No observations recorded',
};

const percentage = (value: number | null) => value === null ? 'No data' : formatPercent(value);
const isManual = (candidate: TermCandidate) => candidate.status === 'pin' || candidate.status === 'veto';

const statusBadgeLabel = (candidate: TermCandidate) => {
  if (candidate.status === 'pin') return 'Pinned';
  if (candidate.status === 'veto') return 'Excluded';
  if (candidate.evidence_status !== 'contrasting') return 'Pending';
  if (candidate.tier === 'tier_a') return 'Enabled (Tier A)';
  if (candidate.tier === 'tier_b') return 'Context (Tier B)';
  return 'Enabled';
};

const TermCard = ({ candidate, referenceHosts, busy, onDecision }: {
  candidate: TermCandidate;
  referenceHosts: number;
  busy: boolean;
  onDecision: (candidate: TermCandidate, value: TermDecision) => void;
}) => (
  <article className="term-candidate">
    <header>
      <div><span className="eyebrow">{isManual(candidate) ? 'Manual decision' : 'Term'}</span><h3>{candidate.term}</h3></div>
      <StatusBadge status={candidate.status} tone={candidate.evidence_status === 'contrasting' && !isManual(candidate) ? 'ok' : undefined}>
        {statusBadgeLabel(candidate)}
      </StatusBadge>
    </header>
    <dl className="status-detail-grid term-discovery">
      <div><dt>Proposal source</dt><dd>{humanizeStatus(candidate.proposal_source, 'Not recorded')}</dd></div>
      <div><dt>Discovery hits</dt><dd>{candidate.discovery_positive_hits} (excluded from later counts)</dd></div>
      <div><dt>Evidence</dt><dd>{evidenceLabels[candidate.evidence_status]}</dd></div>
    </dl>
    <section className="detail-section" aria-label="Evidence after discovery">
      <h4>Evidence after discovery</h4>
      <dl className="status-detail-grid">
        <div><dt>Positive hits / observations</dt><dd>{candidate.positive_hits} / {candidate.positive_exposure}</dd></div>
        <div><dt>Positive rate</dt><dd>{percentage(candidate.positive_rate)}</dd></div>
        <div><dt>Negative hits / observations</dt><dd>{candidate.negative_hits ?? 0} / {candidate.negative_exposure ?? 0}</dd></div>
        <div><dt>Negative rate</dt><dd>{percentage(candidate.negative_rate ?? null)}</dd></div>
        <div><dt>Reference hits / hosts</dt><dd>{candidate.reference_hits === null ? 'Not counted yet' : `${candidate.reference_hits} / ${referenceHosts}`}</dd></div>
        <div><dt>Lift</dt><dd>{candidate.lift === null ? 'No data' : `${candidate.lift.toFixed(1)}×`}</dd></div>
      </dl>
    </section>
    <div className="term-decision-actions">
      <button type="button" disabled={busy || candidate.status === 'pin'} onClick={() => onDecision(candidate, 'pin')}>
        <Check size={16} />Pin
      </button>
      <button className="secondary" type="button" disabled={busy || candidate.status === 'veto'} onClick={() => onDecision(candidate, 'veto')}>
        <X size={16} />Exclude
      </button>
      <button className="secondary" type="button" disabled={busy || !isManual(candidate)} onClick={() => onDecision(candidate, 'clear')}>
        Use automatic decision
      </button>
    </div>
  </article>
);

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
  const data = candidates.data;
  const rows = data?.items ?? [];
  const manualCount = rows.filter(isManual).length;
  const renderCard = (candidate: TermCandidate) => (
    <TermCard key={candidate.term} candidate={candidate} referenceHosts={data?.evidence.reference_hosts ?? candidate.reference_pages} busy={decision.isPending}
      onDecision={(candidate, value) => decision.mutate({ candidate, value })} />
  );

  return (
    <PageSection title="Term Candidate Review" actions={data ? <>
      <StatusBadge tone="info">{manualCount} manual decisions</StatusBadge>
      <StatusBadge tone="info">{rows.length - manualCount} of {data.candidate_total} candidates</StatusBadge>
    </> : null}>
      <QueryState query={candidates}>
        {data ? <div className="term-review-content">
          <section className="term-evidence-summary" aria-label="Label evidence">
            <h3>Label evidence</h3>
            <p>Received {data.evidence.positive_observations} positive labeled observations; terms are compared with {data.evidence.reference_pages} reference pages.</p>
            <p className="muted">Counts reflect new labeled observations received here, not unique pages across the crawl. Model predictions do not validate terms.</p>
            <p className="muted">Re-labeling the same capture does not add observations or rewrite past totals.</p>
            <p className="muted">Automatic candidates need evidence from at least {data.evidence.min_positive_hits} positive hosts, a later positive match, and a conservative positive-to-background host rate ratio of at least {data.evidence.min_lift}.</p>
            <p className="muted">Reference hits are counted only as far as the lift decision needs, so common words show a capped count.</p>
            <p className="muted">Pinned and Tier A terms contribute to link admission and page scoring. Tier B terms contribute only to page scoring.</p>
            {data.evidence.positive_observations === 0 ? (
              <p className="term-evidence-empty" role="status">No new labeled evidence yet. Existing manual decisions remain available.</p>
            ) : null}
          </section>
          <section aria-label="Candidates and manual decisions">
            <h3 className="term-list-heading">Candidates and manual decisions</h3>
            {!data.candidate_total ? <p className="muted">No candidates meet the later-evidence requirements yet.</p> : null}
            <div className="term-candidate-list">{rows.map(renderCard)}</div>
          </section>
          <details className="term-pending">
            <summary>Pending proposals ({data.pending_total})</summary>
            <p className="muted">These proposals have not met the later-evidence requirements and are not in the candidate list. You can still pin or exclude them.</p>
            <p className="muted">Showing {data.pending_items.length} of {data.pending_total} pending proposals.</p>
            <div className="term-candidate-list">{data.pending_items.map(renderCard)}</div>
          </details>
        </div> : null}
      </QueryState>
    </PageSection>
  );
};
