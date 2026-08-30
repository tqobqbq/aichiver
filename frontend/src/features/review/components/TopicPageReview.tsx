import { useMemo, useState } from 'react';
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { EyeOff } from 'lucide-react';
import { CursorLoadMore, PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { ApiError } from '@/shared/api/client';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';
import { useToast } from '@/shared/lib/toast';
import { reviewApi, reviewKeys } from '../api';
import { canPersistPageLabel, pageLabelPayload } from '../pagePayload';
import type { PageLabel, TopicReviewItem } from '../types';
import { LabelHistory } from './LabelHistory';
import { PageLabelActions } from './PageLabelActions';
import { PageReviewCard } from './PageReviewCard';

export const TopicPageReview = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [blind, setBlind] = useState(false);
  const [reviewedIds, setReviewedIds] = useState<readonly number[]>([]);
  const [selectedUrlId, setSelectedUrlId] = useState<number | null>(null);
  const [historyUrlId, setHistoryUrlId] = useState<number | null>(null);
  const [correctionItem, setCorrectionItem] = useState<TopicReviewItem | null>(null);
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

  const label = useMutation({
    mutationFn: ({ item, value }: { item: TopicReviewItem; value: PageLabel }) => (
      reviewApi.topicLabel(pageLabelPayload(item, value))
    ),
    onSuccess: async (result, variables) => {
      setReviewedIds((ids) => ids.includes(variables.item.url_id) ? ids : [...ids, variables.item.url_id]);
      setSelectedUrlId(null);
      setHistoryUrlId(variables.item.url_id);
      setCorrectionItem(variables.item);
      pushToast({
        kind: 'success',
        title: result.persisted === false || variables.value === 'abstain' ? 'Abstained; moved to next page' : 'Page label appended',
      });
      await queryClient.invalidateQueries({ queryKey: reviewKeys.topicQueue });
      await queryClient.invalidateQueries({ queryKey: reviewKeys.topicHistory(variables.item.url_id) });
    },
    onError: async (error, variables) => {
      pushError('Page label failed', error);
      if (error instanceof ApiError && error.status === 409) {
        setCorrectionItem((item) => item?.url_id === variables.item.url_id ? null : item);
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: reviewKeys.topicQueue }),
          queryClient.invalidateQueries({ queryKey: reviewKeys.topicHistory(variables.item.url_id) }),
        ]);
      }
    },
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
                <PageLabelActions
                  keyboard
                  canPersist={hasEvidence}
                  disabled={label.isPending}
                  onLabel={(value) => label.mutate({ item: current, value })}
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
      <LabelHistory
        urlId={historyUrlId}
        correctionItem={correctionItem}
        onUrlIdChange={(urlId) => { setHistoryUrlId(urlId); setCorrectionItem(null); }}
      />
    </div>
  );
};
