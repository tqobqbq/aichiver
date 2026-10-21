import { useMemo, useState } from 'react';
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { EyeOff } from 'lucide-react';
import { CursorLoadMore, PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { ApiError } from '@/shared/api/client';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';
import { useToast } from '@/shared/lib/toast';
import { reviewApi, reviewKeys } from '../api';
import { canPersistPageLabel, pageLabelPayload } from '../pagePayload';
import type { DiscoveryLabel, PageLabel, TopicReviewItem } from '../types';
import { DiscoveryLabelSelect } from './DiscoveryLabelSelect';
import { CurrentLabel } from './CurrentLabel';
import { PageLabelActions } from './PageLabelActions';
import { PageReviewCard } from './PageReviewCard';

export const TopicPageReview = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [blind, setBlind] = useState(false);
  const [discoveryChoice, setDiscoveryChoice] = useState<{ urlId: number; value: DiscoveryLabel } | null>(null);
  const [reviewedIds, setReviewedIds] = useState<readonly number[]>([]);
  const [selectedUrlId, setSelectedUrlId] = useState<number | null>(null);
  const [historyUrlId, setHistoryUrlId] = useState<number | null>(null);
  const [correctionItem, setCorrectionItem] = useState<TopicReviewItem | null>(null);
  const [batchCursor, setBatchCursor] = useState<string | null>(null);
  const queue = useInfiniteQuery({
    queryKey: reviewKeys.topicQueue,
    queryFn: ({ pageParam }) => reviewApi.topicQueue(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
  });
  const items = useMemo(
    () => flattenCursorPages(queue.data, (item: TopicReviewItem) => String(item.url_id)),
    [queue.data],
  );
  const available = items.filter((item) => !reviewedIds.includes(item.url_id));
  const current = available.find((item) => item.url_id === selectedUrlId) ?? available[0] ?? null;
  const hasEvidence = canPersistPageLabel(current);
  const discovery = discoveryChoice?.urlId === current?.url_id ? discoveryChoice?.value ?? 'unknown' : 'unknown';

  const label = useMutation({
    mutationFn: ({ item, value, discovery }: { item: TopicReviewItem; value: PageLabel; discovery: DiscoveryLabel }) => (
      reviewApi.topicLabel(pageLabelPayload(item, value, discovery))
    ),
    onSuccess: async (result, variables) => {
      setReviewedIds((ids) => ids.includes(variables.item.url_id) ? ids : [...ids, variables.item.url_id]);
      setSelectedUrlId(null);
      setHistoryUrlId(variables.item.url_id);
      setCorrectionItem(variables.item);
      pushToast({
        kind: 'success',
        title: result.persisted === false ? 'Abstained; moved to next page' : 'Page label updated',
      });
      await queryClient.invalidateQueries({ queryKey: reviewKeys.topicQueue });
      await queryClient.invalidateQueries({ queryKey: reviewKeys.currentLabel(variables.item.url_id) });
    },
    onError: async (error, variables) => {
      pushError('Page label failed', error);
      if (error instanceof ApiError && error.status === 409) {
        setCorrectionItem((item) => item?.url_id === variables.item.url_id ? null : item);
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: reviewKeys.topicQueue }),
          queryClient.invalidateQueries({ queryKey: reviewKeys.currentLabel(variables.item.url_id) }),
        ]);
      }
    },
  });

  const batch = useMutation({
    mutationFn: () => reviewApi.llmLabelsBatch(batchCursor),
    onSuccess: (result) => {
      setBatchCursor(result.next_cursor);
      pushToast({ kind: 'success', title: `LLM batch finished: ${result.persisted_count} labels saved` });
    },
    onError: (error) => pushError('LLM batch failed', error),
    // Earlier pages may have committed even if a later provider call fails.
    onSettled: () => queryClient.invalidateQueries({ queryKey: reviewKeys.all }),
  });

  const openCurrentHistory = () => {
    if (!current) return;
    setHistoryUrlId(current.url_id);
    setCorrectionItem(current);
  };

  return (
    <div className="review-layout topic-review-layout">
      <PageSection
        title="Page Topic Review"
        actions={<>
          <StatusBadge tone="info">{available.length} loaded</StatusBadge>
          <button type="button" disabled={batch.isPending || label.isPending} onClick={() => batch.mutate()}>
            {batch.isPending ? 'Labeling pages…' : batchCursor ? 'Continue LLM batch (25 pages)' : 'Run LLM batch (25 pages)'}
          </button>
          {batchCursor ? <button type="button" className="secondary" disabled={batch.isPending} onClick={() => setBatchCursor(null)}>Restart LLM scan</button> : null}
          <label className="toggle compact blind-toggle">
            <input type="checkbox" checked={blind} onChange={(event) => setBlind(event.target.checked)} />
            <EyeOff size={15} aria-hidden="true" /><span>Blind mode</span>
          </label>
          {available.length > 1 && current ? (
            <select aria-label="Review item" value={current.url_id} onChange={(event) => setSelectedUrlId(Number(event.target.value))}>
              {available.map((item) => <option key={item.url_id} value={item.url_id}>#{item.url_id} · {(item.url ?? 'URL unavailable').slice(0, 72)}</option>)}
            </select>
          ) : null}
        </>}
      >
        {batch.data ? <p role="status">Last LLM batch: {batch.data.persisted_count} saved, {batch.data.abstained_count} abstained, {batch.data.skipped_no_evidence_count} without evidence.</p> : null}
        <QueryState
          loading={queue.isPending}
          error={!items.length ? queue.error : null}
          staleError={items.length ? queue.error : null}
          empty={!current}
          emptyLabel="No unreviewed pages in the loaded queue"
          refreshing={queue.isFetching && !queue.isPending && !queue.isFetchingNextPage}
          onRetry={() => void queue.refetch()}
        >
          {current ? (
            <PageReviewCard
              item={current}
              blind={blind}
              onHistory={openCurrentHistory}
              actions={<>
                {!hasEvidence ? <p className="evidence-warning">Current page evidence is incomplete. Abstain is the only valid decision.</p> : null}
                <DiscoveryLabelSelect
                  value={discovery}
                  disabled={!hasEvidence || label.isPending || batch.isPending}
                  onChange={(value) => setDiscoveryChoice({ urlId: current.url_id, value })}
                />
                <PageLabelActions
                  keyboard
                  canPersist={hasEvidence}
                  disabled={label.isPending || batch.isPending}
                  onLabel={(value) => label.mutate({ item: current, value, discovery })}
                />
              </>}
            />
          ) : null}
        </QueryState>
        <CursorLoadMore
          hasMore={queue.hasNextPage}
          loading={queue.isFetchingNextPage}
          error={cursorLoadError(queue)}
          onLoad={() => void queue.fetchNextPage()}
          onRetry={() => void queue.fetchNextPage()}
          label="Load more pages"
        />
      </PageSection>
      <CurrentLabel
        urlId={historyUrlId}
        correctionItem={correctionItem}
        onUrlIdChange={(urlId) => { setHistoryUrlId(urlId); setCorrectionItem(null); }}
      />
    </div>
  );
};
