import { useState, type FormEvent } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { PageSection, QueryState, StatusBadge, toneFor } from '@/shared/components/Console';
import { ApiError } from '@/shared/api/client';
import { formatTimestamp } from '@/shared/lib/format';
import { useToast } from '@/shared/lib/toast';
import { reviewApi, reviewKeys } from '../api';
import { canPersistPageLabel, pageLabelPayload } from '../pagePayload';
import type { DiscoveryLabel, PageLabel, TopicReviewItem } from '../types';
import { DiscoveryLabelSelect } from './DiscoveryLabelSelect';
import { PageLabelActions } from './PageLabelActions';

const CORRECTION_LABELS = ['strong', 'weak', 'irrelevant', 'abstain'] as const satisfies readonly PageLabel[];

export const CurrentLabel = ({
  urlId,
  correctionItem,
  onUrlIdChange,
}: {
  urlId: number | null;
  correctionItem: TopicReviewItem | null;
  onUrlIdChange: (urlId: number) => void;
}) => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [lookup, setLookup] = useState('');
  const [discoveryChoice, setDiscoveryChoice] = useState<{ urlId: number; value: DiscoveryLabel } | null>(null);
  const currentLabel = useQuery({
    queryKey: reviewKeys.currentLabel(urlId),
    queryFn: () => reviewApi.currentLabel(urlId as number),
    enabled: urlId !== null,
  });
  const payload = currentLabel.data;
  const authoritative = payload?.label ?? null;
  const rows = authoritative === null ? [] : [authoritative];
  const discovery = discoveryChoice?.urlId === urlId ? discoveryChoice?.value ?? 'unknown' : authoritative?.discovery ?? 'unknown';
  const currentEvidence = (
    payload?.review_item
    ?? (correctionItem?.url_id === urlId ? correctionItem : null)
  );
  const canCorrect = currentEvidence !== null && currentEvidence.url_id === urlId;
  const hasEvidence = canCorrect && canPersistPageLabel(currentEvidence);

  const correction = useMutation({
    mutationFn: (label: PageLabel) => {
      if (!canCorrect || currentEvidence === null) throw new Error('Current page evidence is unavailable; refresh the page before correcting.');
      return reviewApi.topicLabel(pageLabelPayload(currentEvidence, label, discovery));
    },
    onSuccess: async () => {
      pushToast({ kind: 'success', title: 'Label updated' });
      await queryClient.invalidateQueries({ queryKey: reviewKeys.currentLabel(urlId) });
      await queryClient.invalidateQueries({ queryKey: reviewKeys.topicQueue });
    },
    onError: async (error) => {
      pushError('Correction failed', error);
      if (error instanceof ApiError && error.status === 409) {
        await queryClient.invalidateQueries({ queryKey: reviewKeys.currentLabel(urlId) });
      }
    },
  });

  const open = (event: FormEvent) => {
    event.preventDefault();
    const parsed = Number(lookup);
    if (!Number.isSafeInteger(parsed)) {
      pushError('Label lookup failed', new Error('URL ID must be a safe integer.'));
      return;
    }
    onUrlIdChange(parsed);
  };

  return (
    <PageSection
      title="Current Label"
      actions={authoritative ? (
        <StatusBadge tone={toneFor(authoritative.label)}>
          {authoritative.label} · {authoritative.discovery} · authoritative {authoritative.source ?? 'source'}
        </StatusBadge>
      ) : undefined}
    >
      <div className="append-only-notice">
        The latest valid label replaces the previous label.
      </div>
      {payload?.subject ? (
        <a className="history-subject-link" href={payload.subject.url} target="_blank" rel="noreferrer">
          URL #{payload.subject.url_id} · {payload.subject.url}
        </a>
      ) : null}
      {urlId === null ? <div className="state">Open a label from a review item or enter a URL ID.</div> : (
        <QueryState
          loading={currentLabel.isPending}
          error={!rows.length ? currentLabel.error : null}
          staleError={rows.length ? currentLabel.error : null}
          empty={!rows.length}
          emptyLabel="No persisted labels for this URL"
          refreshing={currentLabel.isFetching && !currentLabel.isPending}
          onRetry={() => void currentLabel.refetch()}
        >
          <div className="data-list dense">
            {rows.map((record) => (
              <article className="label-history-row" key={record.id}>
                <div className="data-row">
                  <div>
                    <strong>{record.label} · {record.discovery}</strong>
                    <small>
                      {formatTimestamp(record.created_at)} · {record.source ?? 'unknown source'} · {record.provider ?? 'unknown provider'}
                      {record.model ? ` · ${record.model}` : ''}
                    </small>
                  </div>
                  <div className="row-tools">
                    {record.id === authoritative?.id ? <StatusBadge tone="ok">authoritative</StatusBadge> : null}
                    <StatusBadge tone={toneFor(record.label)}>#{record.id}</StatusBadge>
                  </div>
                </div>
                {record.reason_codes?.length ? <p className="reason-codes">{record.reason_codes.join(' · ')}</p> : null}
              </article>
            ))}
          </div>
        </QueryState>
      )}
      <div className="correction-box">
        <h3>Update the label</h3>
        <p className="muted-copy">
          {canCorrect
            ? 'The new judgment will replace the current label.'
            : 'Current page evidence is unavailable; refresh the capture before correcting.'}
        </p>
        <DiscoveryLabelSelect
          name="Correct discovery value"
          value={discovery}
          disabled={!hasEvidence || correction.isPending}
          onChange={(value) => { if (urlId !== null) setDiscoveryChoice({ urlId, value }); }}
        />
        <PageLabelActions
          labels={CORRECTION_LABELS}
          secondary
          ariaLabelPrefix="Correct to"
          canPersist={hasEvidence}
          disabled={correction.isPending || !canCorrect}
          onLabel={(label) => correction.mutate(label)}
        />
      </div>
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
