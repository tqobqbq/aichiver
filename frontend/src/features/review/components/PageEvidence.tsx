import type { KeywordMatch, TopicReviewItem } from '../types';
import { formatPercent } from '@/shared/lib/format';

const keywordDescription = (match: KeywordMatch): string => [
  match.kind,
  match.occurrences === undefined ? null : `${match.occurrences} occurrence${match.occurrences === 1 ? '' : 's'}`,
].filter(Boolean).join(' · ');

const KeywordBreakdown = ({ item }: { item: TopicReviewItem }) => {
  const matches = (item.page_evidence?.keyword_matches ?? []).filter((value): value is KeywordMatch => (
      Boolean(value) && typeof value === 'object' && typeof value.term === 'string'
  ));
  return matches.length ? (
      <ul className="keyword-breakdown">
        {matches.map((match, index) => (
          <li key={`${match.term}-${index}`}>
            <strong>{match.term}</strong>
            <span>{keywordDescription(match) || 'matched'}</span>
          </li>
        ))}
      </ul>
    ) : <p className="muted-copy">No keyword matches.</p>;
};

const ModelProjection = ({ item }: { item: TopicReviewItem }) => {
  const direct = item.page_direct_model;
  const projection = item.current_projection;

  return (
    <div className="model-evidence-grid">
      <section aria-label="PageDirectModel prediction">
        <h4>PageDirectModel</h4>
        <dl className="metric-row">
          <div><dt>Mean</dt><dd>{formatPercent(direct?.mean)}</dd></div>
          <div><dt>Trust</dt><dd>{formatPercent(direct?.trust)}</dd></div>
          <div><dt>Disagreement</dt><dd>{formatPercent(direct?.disagreement)}</dd></div>
        </dl>
      </section>
      <section aria-label="Current operational projection">
        <h4>Current projection</h4>
        <dl className="metric-row">
          <div><dt>D</dt><dd>{formatPercent(projection?.d)}</dd></div>
          <div><dt>E1</dt><dd>{formatPercent(projection?.e1)}</dd></div>
          <div><dt>V</dt><dd>{formatPercent(projection?.v)}</dd></div>
        </dl>
      </section>
      {direct ? <p className="model-lineage">{
        [
          direct.lineage ? `Lineage ${direct.lineage}` : null,
          direct.served_update_counter === null ? null : `served update ${direct.served_update_counter}`,
          direct.evidence_count === null ? null : `evidence ${direct.evidence_count}`,
        ].filter(Boolean).join(' · ') || 'No durable model lineage details'
      }</p> : null}
    </div>
  );
};

export const PageEvidence = ({ item, blind }: { item: TopicReviewItem; blind: boolean }) => (
  <div className="page-evidence">
    <section className="readable-evidence" aria-label="Readable page text">
      <h3>Readable text</h3>
      {item.page_evidence?.readable_text.trim()
        ? <>
          <pre>{item.page_evidence.readable_text}</pre>
          <dl className="evidence-summary">
            <div><dt>Feature schema</dt><dd>{item.page_evidence.feature_schema_version}</dd></div>
            <div><dt>Characters</dt><dd>{item.page_evidence.readable_char_count}</dd></div>
            <div><dt>Tokens</dt><dd>{item.page_evidence.token_count}</dd></div>
            <div><dt>Features</dt><dd>{item.page_evidence.feature_count}</dd></div>
          </dl>
          {item.page_evidence.readable_text_truncated_for_review || item.page_evidence.feature_vector_truncated
            ? <p className="evidence-warning">Evidence was bounded for review or feature extraction.</p>
            : null}
        </>
        : <p className="muted-copy">No readable text was supplied. Only abstain is safe without bounded page evidence.</p>}
    </section>
    {blind ? (
      <div className="blind-panel" role="status">
        Blind mode is on. Rule hints, keyword matches, PageDirectModel output, and the D/E1/V projection are hidden until you decide.
      </div>
    ) : <>
      <section aria-label="Keyword breakdown">
        <h3>Keyword breakdown</h3>
        <KeywordBreakdown item={item} />
      </section>
      <ModelProjection item={item} />
    </>}
  </div>
);
