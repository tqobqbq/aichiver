import { useEffect } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { EyeOff } from 'lucide-react';
import { CursorLoadMore, PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { useCursorList } from '@/shared/lib/pagination';
import { currentLabelOptions, reviewApi, reviewKeys } from '../api';
import type { TopicReviewSubject } from '../types';
import type { TopicReviewSession } from '../useTopicReviewSession';
import { CurrentLabel } from './CurrentLabel';
import { PageLabelForm } from './PageLabelForm';
import { PageReviewCard } from './PageReviewCard';

const subjectKey = (item: TopicReviewSubject) => String(item.url_id);

export const TopicPageReview = ({ session }: { session: TopicReviewSession }) => {
  const queryClient = useQueryClient();
  const { blind, setBlind, reviewedIds, selectedUrlId, setSelectedUrlId, batch, batchCursor, batchPending, labelPending } = session;
  const { query: queue, items } = useCursorList({
    queryKey: reviewKeys.topicQueue,
    fetchPage: reviewApi.topicQueue,
    itemKey: subjectKey,
    meta: { autoRefresh: false },
  });
  const available = items.filter((item) => !reviewedIds.includes(item.url_id));
  const current = available.find((item) => item.url_id === selectedUrlId) ?? available[0] ?? null;
  const currentId = current?.url_id ?? null;
  const nextId = available[available.findIndex((item) => item.url_id === currentId) + 1]?.url_id;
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
          {available.length > 1 && current ? (
            <select aria-label="Review item" value={current.url_id} onChange={(event) => session.selectUrl(Number(event.target.value))}>
              {available.map((item) => <option key={item.url_id} value={item.url_id}>#{item.url_id} · {item.url.slice(0, 72)}</option>)}
            </select>
          ) : null}
        </>}
      >
        {batch.data ? <p role="status">Last LLM batch: {batch.data.persisted_count} saved, {batch.data.abstained_count} abstained, {batch.data.human_label_kept_count} human labels kept, {batch.data.skipped_no_evidence_count} without evidence, {batch.data.skipped_input_limit_count} over the input limit, {batch.data.skipped_evidence_changed_count} with changed evidence.</p> : null}
        <QueryState query={queue} empty={!current} emptyLabel="No unreviewed pages in the loaded queue">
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
        <CursorLoadMore query={queue} label="Load more pages" />
      </PageSection>
      <CurrentLabel session={session} />
    </div>
  );
};
