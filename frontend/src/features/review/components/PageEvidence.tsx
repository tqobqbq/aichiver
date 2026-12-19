import type { KeywordMatch, TopicReviewItem } from '../types';
import { formatPercent } from '@/shared/lib/format';

const keywordDescription = (match: KeywordMatch): string => (
  `${match.kind} · ${match.occurrences} occurrence${match.occurrences === 1 ? '' : 's'}`
);

const KeywordBreakdown = ({ item }: { item: TopicReviewItem }) => {
  const matches = item.page_evidence?.keyword_matches ?? [];
  return matches.length ? (
      <ul className="keyword-breakdown">
        {matches.map((match, index) => (
          <li key={`${match.term}-${index}`}>
            <strong>{match.term}</strong>
            <span>{keywordDescription(match)}</span>
          </li>
        ))}
      </ul>
    ) : <p className="muted">No keyword matches.</p>;
};

const ModelProjection = ({ item }: { item: TopicReviewItem }) => {
  const model = item.page_model;
  const projection = item.current_projection;

  return (
    <div className="model-evidence-grid">
      <section aria-label="Page model prediction">
        <h4>Page model</h4>
        <dl className="metric-row">
          <div><dt>Any relevance</dt><dd>{formatPercent(model?.value)}</dd></div>
          <div><dt>Strong</dt><dd>{formatPercent(model?.strong)}</dd></div>
          <div><dt>Weak</dt><dd>{formatPercent(model?.weak)}</dd></div>
          <div><dt>Useful links</dt><dd>{formatPercent(model?.discovery)}</dd></div>
          <div><dt>Expected score</dt><dd>{formatPercent(model?.expected_value)}</dd></div>
          <div><dt>Percentile</dt><dd>{formatPercent(model?.percentile)}</dd></div>
          <div><dt>Verify</dt><dd>{model ? (model.verify ? 'Yes' : 'No') : 'n/a'}</dd></div>
        </dl>
      </section>
      <section aria-label="Current operational projection">
        <h4>Current projection</h4>
        <dl className="metric-row">
          <div><dt>Score</dt><dd>{formatPercent(projection.score)}</dd></div>
          <div><dt>Page pct</dt><dd>{formatPercent(projection.page_percentile)}</dd></div>
          <div><dt>Parent pct</dt><dd>{formatPercent(projection.best_parent_percentile)}</dd></div>
          <div><dt>Admission p</dt><dd>{formatPercent(projection.admission_propensity)}</dd></div>
        </dl>
      </section>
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
            <div><dt>Characters</dt><dd>{item.page_evidence.readable_char_count}</dd></div>
            <div><dt>Tokens</dt><dd>{item.page_evidence.token_count}</dd></div>
            {!blind ? <div><dt>Keyword score</dt><dd>{item.page_evidence.keyword_score.toFixed(2)}</dd></div> : null}
          </dl>
          {item.page_evidence.readable_text_truncated_for_review || item.page_evidence.extraction_truncated
            ? <p className="evidence-warning">Evidence was bounded for review or feature extraction.</p>
            : null}
        </>
        : <p className="muted">No readable text was supplied. Only abstain is safe without bounded page evidence.</p>}
    </section>
    {item.page_evidence ? <section aria-label="DOM evidence">
      <h3>DOM evidence</h3>
      <dl className="evidence-summary">
        <div><dt>Probably readable</dt><dd>{item.page_evidence.dom.is_probably_readable ? 'Yes' : 'No'}</dd></div>
        <div><dt>Paragraphs</dt><dd>{item.page_evidence.dom.paragraph_count}</dd></div>
        <div><dt>Content blocks</dt><dd>{item.page_evidence.dom.content_block_count}</dd></div>
        <div><dt>Template noise</dt><dd>{formatPercent(item.page_evidence.dom.template_noise_ratio)}</dd></div>
        <div><dt>Language</dt><dd>{item.page_evidence.dom.language ?? 'Unknown'}</dd></div>
        {Object.entries(item.page_evidence.dom.region_counts).map(([region, count]) => (
          <div key={region}><dt>{region} regions</dt><dd>{count}</dd></div>
        ))}
      </dl>
    </section> : null}
    {blind ? (
      <div className="blind-panel" role="status">
        Blind mode is on. Stored labels, rule hints, keyword matches, page model output, and the current projection are hidden.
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
