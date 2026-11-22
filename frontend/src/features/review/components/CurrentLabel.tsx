import { useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { PageSection, QueryState } from '@/shared/components/Console';
import { formatTimestamp } from '@/shared/lib/format';
import { useToast } from '@/shared/lib/toast';
import { currentLabelOptions } from '../api';
import type { TopicReviewSession } from '../useTopicReviewSession';
import { PageLabelForm } from './PageLabelForm';

export const CurrentLabel = ({ session }: { session: TopicReviewSession }) => {
  const { currentLabelUrlId: urlId, blind, labelPending, batchPending } = session;
  const { pushError } = useToast();
  const [lookup, setLookup] = useState('');
  const currentLabel = useQuery(currentLabelOptions(urlId));
  const payload = currentLabel.data;
  const record = payload?.label;

  const open = (event: FormEvent) => {
    event.preventDefault();
    const parsed = Number(lookup);
    if (!Number.isSafeInteger(parsed)) {
      pushError('Label lookup failed', new Error('URL ID must be a safe integer.'));
      return;
    }
    session.openLabel(parsed);
  };

  return (
    <PageSection title="Current Label">
      <div className="append-only-notice">The latest valid label replaces the previous label.</div>
      {urlId === null ? <div className="state">Open a label from a review item or enter a URL ID.</div> : (
        <QueryState query={currentLabel}>
          {payload ? <>
            <a className="history-subject-link" href={payload.subject.url} target="_blank" rel="noreferrer">
              URL #{payload.subject.url_id} · {payload.subject.url}
            </a>
            {blind ? <p className="muted">Stored labels are hidden in blind mode.</p> : record ? (
              <div className="data-row">
                <div>
                  <strong>{record.label} · {record.discovery}</strong>
                  <small>
                    {formatTimestamp(record.created_at)} · {record.source} · {record.provider}
                    {record.model ? ` · ${record.model}` : ''}
                  </small>
                </div>
              </div>
            ) : <div className="state compact-state">No persisted labels for this URL</div>}
            <div className="correction-box">
              <h3>Update the label</h3>
              <p className="muted">The new judgment will replace the current label.</p>
              <PageLabelForm
                key={`${urlId}:${payload.review_item.observed_capture_id}:${payload.review_item.evidence_complete}:${blind}`}
                correction
                item={payload.review_item}
                defaultDiscovery={blind ? 'unknown' : record?.discovery ?? 'unknown'}
                disabled={currentLabel.isError || labelPending || batchPending}
                onLabel={(value, discovery) => session.submitLabel(payload.review_item, value, discovery, 'correction')}
              />
            </div>
          </> : null}
        </QueryState>
      )}
      <form className="history-lookup" onSubmit={open}>
        <label className="field">
          <span>Open existing subject by ID</span>
          <input
            type="text"
            inputMode="numeric"
            pattern="-?(0|[1-9][0-9]*)"
            value={lookup}
            onChange={(event) => setLookup(event.target.value)}
          />
        </label>
        <button className="secondary" type="submit" disabled={!lookup}>Open label</button>
      </form>
    </PageSection>
  );
};
