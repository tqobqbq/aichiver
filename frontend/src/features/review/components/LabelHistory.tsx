import { useMemo, useState, type FormEvent } from 'react';
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { CursorLoadMore, JsonBlock, PageSection, QueryState, StatusBadge, toneFor } from '@/shared/components/Console';
import { ApiError } from '@/shared/api/client';
import { formatTimestamp } from '@/shared/lib/format';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';
import { useToast } from '@/shared/lib/toast';
import { reviewApi, reviewKeys } from '../api';
import { canPersistPageLabel, pageLabelPayload } from '../pagePayload';
import type { PageLabel, TopicLabelRecord, TopicReviewItem } from '../types';
import { PageLabelActions } from './PageLabelActions';

const CORRECTION_LABELS = ['strong', 'weak', 'irrelevant'] as const satisfies readonly PageLabel[];

export const LabelHistory = ({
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
  const history = useInfiniteQuery({
    queryKey: reviewKeys.topicHistory(urlId),
    queryFn: ({ pageParam }) => reviewApi.topicHistory(urlId as number, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
    enabled: urlId !== null,
  });
  const rows = useMemo(
    () => flattenCursorPages(history.data, (item: TopicLabelRecord) => String(item.id)),
    [history.data],
  );
  const firstPage = history.data?.pages[0];
  const authoritative = firstPage?.authoritative ?? firstPage?.latest ?? null;
  const latestAppend = firstPage?.latest_append ?? rows[0] ?? null;
  const currentEvidence = (
    firstPage?.review_item
    ?? (correctionItem?.url_id === urlId ? correctionItem : null)
  );
  const canCorrect = currentEvidence !== null && currentEvidence.url_id === urlId;
  const hasEvidence = canCorrect && canPersistPageLabel(currentEvidence);

  const correction = useMutation({
    mutationFn: (label: PageLabel) => {
      if (!canCorrect || currentEvidence === null) throw new Error('Current page evidence is unavailable; refresh history before correcting.');
      return reviewApi.topicLabel(pageLabelPayload(currentEvidence, label));
    },
    onSuccess: async () => {
      pushToast({ kind: 'success', title: 'Correction appended' });
      await queryClient.invalidateQueries({ queryKey: reviewKeys.topicHistory(urlId) });
      await queryClient.invalidateQueries({ queryKey: reviewKeys.topicQueue });
    },
    onError: async (error) => {
      pushError('Correction failed', error);
      if (error instanceof ApiError && error.status === 409) {
        await queryClient.invalidateQueries({ queryKey: reviewKeys.topicHistory(urlId) });
      }
    },
  });

  const open = (event: FormEvent) => {
    event.preventDefault();
    const parsed = Number(lookup);
    if (!Number.isSafeInteger(parsed)) {
      pushError('History lookup failed', new Error('URL ID must be a safe integer.'));
      return;
    }
    onUrlIdChange(parsed);
  };

  return (
    <PageSection
      title="Label History"
      actions={authoritative ? (
        <StatusBadge tone={toneFor(authoritative.label)}>
          {authoritative.label} · authoritative {authoritative.source ?? 'source'}
        </StatusBadge>
      ) : undefined}
    >
      <div className="append-only-notice">
        Corrections append a new page label; history is never rewritten. Page-head rebuilds resolve human over LLM, then the newest label within the same source. Existing link gradients are not retroactively undone.
      </div>
      {firstPage?.subject ? (
        <a className="history-subject-link" href={firstPage.subject.url} target="_blank" rel="noreferrer">
          URL #{firstPage.subject.url_id} · {firstPage.subject.url}
        </a>
      ) : null}
      {urlId === null ? <div className="state">Open history from a review item or enter a URL ID.</div> : (
        <QueryState
          loading={history.isPending}
          error={!rows.length ? history.error : null}
          staleError={rows.length && !history.isFetchNextPageError ? history.error : null}
          empty={!rows.length}
          emptyLabel="No persisted labels for this URL"
          refreshing={history.isFetching && !history.isPending && !history.isFetchingNextPage}
          onRetry={() => void history.refetch()}
        >
          <div className="data-list dense">
            {rows.map((record) => (
              <article className="label-history-row" key={record.id}>
                <div className="data-row">
                  <div>
                    <strong>{record.label}</strong>
                    <small>
                      {formatTimestamp(record.created_at)} · {record.source ?? 'unknown source'} · {record.provider ?? 'unknown provider'}
                      {record.model ? ` · ${record.model}` : ''}
                    </small>
                  </div>
                  <div className="row-tools">
                    {record.id === authoritative?.id ? <StatusBadge tone="ok">authoritative</StatusBadge> : null}
                    {record.id === latestAppend?.id ? <StatusBadge tone="info">latest append</StatusBadge> : null}
                    <StatusBadge tone={toneFor(record.label)}>#{record.id}</StatusBadge>
                  </div>
                </div>
                {record.reason_codes?.length ? <p className="reason-codes">{record.reason_codes.join(' · ')}</p> : null}
                {record.evidence?.length ? (
                  <details className="detail-section"><summary>Bounded evidence</summary><JsonBlock value={record.evidence} /></details>
                ) : null}
              </article>
            ))}
          </div>
          <CursorLoadMore
            hasMore={history.hasNextPage}
            loading={history.isFetchingNextPage}
            error={cursorLoadError(history)}
            onLoad={() => void history.fetchNextPage()}
            onRetry={() => void history.fetchNextPage()}
            label="Older labels"
          />
        </QueryState>
      )}
      <div className="correction-box">
        <h3>Append a correction</h3>
        <p className="muted-copy">
          {canCorrect
            ? 'The current page evidence is frozen with the new label; the previous row remains intact.'
            : 'Current immutable page evidence is unavailable; refresh the capture before correcting.'}
        </p>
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
        <button className="secondary" type="submit" disabled={!lookup}>Open history</button>
      </form>
    </PageSection>
  );
};
