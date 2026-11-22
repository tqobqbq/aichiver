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
  contrasting: 'Later positive contrast observed',
  pending: 'Awaiting later evidence',
  unobserved: 'No observations recorded',
};

const percentage = (value: number | null) => value === null ? 'No data' : formatPercent(value);
const difference = (value: number | null) => value === null
  ? 'No data'
  : `${value > 0 ? '+' : ''}${Number((value * 100).toFixed(1))} pp`;
const isManual = (candidate: TermCandidate) => candidate.status === 'pin' || candidate.status === 'veto';

const TermCard = ({ candidate, busy, onDecision }: {
  candidate: TermCandidate;
  busy: boolean;
  onDecision: (candidate: TermCandidate, value: TermDecision) => void;
}) => (
  <article className="term-candidate">
    <header>
      <div><span className="eyebrow">{isManual(candidate) ? 'Manual decision' : 'Term'}</span><h3>{candidate.term}</h3></div>
      <StatusBadge status={candidate.status} tone={candidate.evidence_status === 'contrasting' && !isManual(candidate) ? 'ok' : undefined}>
        {candidate.status === 'pin' ? 'Pinned' : candidate.status === 'veto' ? 'Excluded' : candidate.evidence_status === 'contrasting' ? 'Enabled' : 'Pending'}
      </StatusBadge>
    </header>
    <dl className="status-detail-grid term-discovery">
      <div><dt>Proposal source</dt><dd>{humanizeStatus(candidate.proposal_source, 'Not recorded')}</dd></div>
      <div><dt>Discovery hits</dt><dd>{candidate.discovery_positive_hits} (excluded from later counts)</dd></div>
      <div><dt>Evidence</dt><dd>{evidenceLabels[candidate.evidence_status]}</dd></div>
    </dl>
    <section className="detail-section" aria-label="Later labeled observations">
      <h4>Later labeled observations</h4>
      <dl className="status-detail-grid">
        <div><dt>Positive hits / observations</dt><dd>{candidate.positive_hits} / {candidate.positive_exposure}</dd></div>
        <div><dt>Positive rate</dt><dd>{percentage(candidate.positive_rate)}</dd></div>
        <div><dt>Negative hits / observations</dt><dd>{candidate.negative_hits} / {candidate.negative_exposure}</dd></div>
        <div><dt>Negative rate</dt><dd>{percentage(candidate.negative_rate)}</dd></div>
        <div><dt>Rate difference</dt><dd>{difference(candidate.rate_difference)}</dd></div>
        <div><dt>Rank margin</dt><dd>{candidate.contrast_margin === null ? 'No data' : candidate.contrast_margin.toFixed(3)}</dd></div>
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
    <TermCard key={candidate.term} candidate={candidate} busy={decision.isPending}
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
            <p>Received {data.evidence.positive_observations} positive and {data.evidence.negative_observations} negative labeled observations.</p>
            <p className="muted">Counts reflect new labeled observations received here, not unique pages across the crawl. Model predictions do not validate terms.</p>
            <p className="muted">Re-labeling the same capture does not add observations or rewrite past totals.</p>
            <p className="muted">Automatic candidates need at least {data.evidence.min_positive_hits} later positive hits, {data.evidence.min_negative_exposure} later negative observations, and a positive rank margin. Discovery is excluded.</p>
            <p className="muted">Rank margin is a conservative comparison heuristic, not a confidence estimate.</p>
            <p className="muted">Pinned terms and automatic candidates act as topic keywords: a link whose text or URL contains one is admitted, and matches count toward the page keyword score. Excluded terms never do.</p>
            {data.evidence.positive_observations + data.evidence.negative_observations === 0 ? (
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
