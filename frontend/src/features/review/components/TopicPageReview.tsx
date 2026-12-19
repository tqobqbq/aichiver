import { useEffect, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { EyeOff } from 'lucide-react';
import { CursorLoadMore, PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { formatPercent } from '@/shared/lib/format';
import { useCursorList } from '@/shared/lib/pagination';
import { currentLabelOptions, reviewApi, reviewKeys } from '../api';
import type { TopicReviewSubject } from '../types';
import type { TopicReviewSession } from '../useTopicReviewSession';
import { CurrentLabel } from './CurrentLabel';
import { PageLabelForm } from './PageLabelForm';
import { PageReviewCard } from './PageReviewCard';

const subjectKey = (item: TopicReviewSubject) => String(item.url_id);
type ReviewOrder = 'score' | 'strong' | 'discovery';

export const TopicPageReview = ({ session }: { session: TopicReviewSession }) => {
  const queryClient = useQueryClient();
  const { blind, setBlind, reviewedIds, selectedUrlId, setSelectedUrlId, batch, batchCursor, batchPending, labelPending } = session;
  const [sort, setSort] = useState<ReviewOrder>('score');
  const order = blind ? 'score' : sort;
  const ranked = order !== 'score';
  const { query: queue, items } = useCursorList({
    queryKey: reviewKeys.topicQueue,
    fetchPage: (cursor: string | null) => reviewApi.topicQueue(cursor, 25, ranked),
    itemKey: subjectKey,
    meta: { autoRefresh: false },
  });
  // Refetch the existing cursor chain so ordering also includes pages loaded before scoring.
  const { refetch } = queue;
  const needsScores = ranked && items.some((item) => item.strong === undefined);
  useEffect(() => {
    if (needsScores) void refetch();
  }, [needsScores, refetch]);
  const available = items.filter((item) => !reviewedIds.includes(item.url_id));
  if (order !== 'score') available.sort((a, b) => (b[order] ?? -1) - (a[order] ?? -1));
  const current = needsScores ? null : available.find((item) => item.url_id === selectedUrlId) ?? available[0] ?? null;
  const currentId = current?.url_id ?? null;
  const nextId = current ? available[available.indexOf(current) + 1]?.url_id : undefined;
  const detail = useQuery(currentLabelOptions(currentId));
  const payload = detail.data;

  useEffect(() => {
    if (currentId !== selectedUrlId) setSelectedUrlId(currentId);
  }, [currentId, selectedUrlId, setSelectedUrlId]);
  useEffect(() => {
    if (nextId !== undefined) void queryClient.prefetchQuery(currentLabelOptions(nextId));
  }, [nextId, queryClient]);

  return (
    <div className="review-layout topic-review-layout">
      <PageSection
        title="Page Topic Review"
        actions={<>
          <StatusBadge tone="info">{available.length} loaded</StatusBadge>
          <button type="button" disabled={batchPending || labelPending} onClick={() => batch.mutate(batchCursor)}>
            {batchPending ? 'Labeling pages…' : batchCursor ? 'Continue LLM batch (25 pages)' : 'Run LLM batch (25 pages)'}
          </button>
          {batchCursor ? <button type="button" className="secondary" disabled={batchPending} onClick={() => session.setBatchCursor(null)}>Restart LLM scan</button> : null}
          <label className="toggle compact blind-toggle">
            <input type="checkbox" checked={blind} onChange={(event) => setBlind(event.target.checked)} />
            <EyeOff size={15} aria-hidden="true" /><span>Blind mode</span>
          </label>
        </>}
      >
        <div className="review-queue-controls">
          {!blind ? <select className="review-order" aria-label="Order loaded pages" value={order} disabled={labelPending} onChange={(event) => {
            setSort(event.target.value as ReviewOrder);
            setSelectedUrlId(null);
          }}>
            <option value="score">Queue order</option>
            <option value="strong">Strongest first</option>
            <option value="discovery">Useful links first</option>
          </select> : null}
          {available.length > 1 && current ? (
            <select className="review-item" aria-label="Review item" value={current.url_id} onChange={(event) => session.selectUrl(Number(event.target.value))}>
              {available.map((item) => <option key={item.url_id} value={item.url_id}>
                {order === 'score' ? '' : `${formatPercent(item[order])} · `}#{item.url_id} · {item.url.slice(0, 72)}
              </option>)}
            </select>
          ) : null}
        </div>
        {batch.data ? <p role="status">Last LLM batch: {batch.data.persisted_count} saved, {batch.data.abstained_count} abstained, {batch.data.failed_count} failed, {batch.data.cancelled_count} cancelled, {batch.data.human_label_kept_count} human labels kept, {batch.data.skipped_no_evidence_count} without evidence, {batch.data.skipped_input_limit_count} over the input limit, {batch.data.skipped_evidence_changed_count} with changed evidence.</p> : null}
        <QueryState query={queue} error={needsScores ? queue.error : null} empty={!current}
          emptyLabel={needsScores ? 'Scoring loaded pages…' : 'No unreviewed pages in the loaded queue'}>
          {current ? <QueryState query={detail}>
            {payload ? <PageReviewCard
              item={payload.review_item}
              blind={blind}
              onCurrentLabel={() => session.openLabel(current.url_id)}
              actions={<PageLabelForm
                key={`${current.url_id}:${payload.review_item.observed_capture_id}:${payload.review_item.evidence_complete}:${blind}`}
                item={payload.review_item}
                defaultDiscovery={blind ? 'unknown' : payload.label?.discovery ?? 'unknown'}
                disabled={detail.isError || labelPending || batchPending}
                onLabel={(value, discovery) => session.submitLabel(payload.review_item, value, discovery, 'queue')}
              />}
            /> : null}
          </QueryState> : null}
        </QueryState>
        {!needsScores ? <CursorLoadMore query={queue} label="Load more pages" /> : null}
      </PageSection>
      <CurrentLabel session={session} />
    </div>
  );
};
