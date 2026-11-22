import { useRef, useState } from 'react';
import { useIsMutating, useMutation, useQueryClient } from '@tanstack/react-query';
import { ApiError } from '@/shared/api/client';
import { useToast } from '@/shared/lib/toast';
import { reviewApi, reviewKeys } from './api';
import type { DiscoveryLabel, PageLabel, PageLabelPayload, TopicCurrentLabelPayload, TopicReviewItem } from './types';

type LabelSubmission = {
  payload: PageLabelPayload;
  source: 'queue' | 'correction';
  navigation: number;
};

export const useTopicReviewSession = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [blind, setBlind] = useState(false);
  const [reviewedIds, setReviewedIds] = useState<readonly number[]>([]);
  const [selectedUrlId, setSelectedUrlId] = useState<number | null>(null);
  const [currentLabelUrlId, setCurrentLabelUrlId] = useState<number | null>(null);
  const [batchCursor, setBatchCursor] = useState<string | null>(null);
  const navigation = useRef(0);
  const labelPending = useIsMutating({ mutationKey: reviewKeys.labelMutation }) > 0;
  const batchPending = useIsMutating({ mutationKey: reviewKeys.batchMutation }) > 0;

  const finishReview = (urlId: number, submittedNavigation: number) => {
    setReviewedIds((ids) => ids.includes(urlId) ? ids : [...ids, urlId]);
    if (navigation.current === submittedNavigation) {
      setSelectedUrlId(null);
      setCurrentLabelUrlId(urlId);
    }
  };

  const label = useMutation({
    mutationKey: reviewKeys.labelMutation,
    mutationFn: ({ payload }: LabelSubmission) => reviewApi.topicLabel(payload),
    onSuccess: async (record, { payload, source, navigation: submittedNavigation }) => {
      if (record !== null) {
        // A pre-write detail read must not replace the committed human receipt.
        await queryClient.cancelQueries({ queryKey: reviewKeys.currentLabel(payload.url_id), exact: true });
        queryClient.setQueryData<TopicCurrentLabelPayload>(reviewKeys.currentLabel(payload.url_id), (old) => (
          old && { ...old, label: record }
        ));
      }
      if (source === 'queue') finishReview(payload.url_id, submittedNavigation);
      pushToast({ kind: 'success', title: 'Page label updated' });
      // The receipt updates the shared detail immediately; queue refresh must not lock the next card.
      void queryClient.invalidateQueries({ queryKey: reviewKeys.topicQueue });
    },
    onError: async (error, { payload, source }) => {
      pushError(source === 'queue' ? 'Page label failed' : 'Correction failed', error);
      if (error instanceof ApiError && error.status === 409) {
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: reviewKeys.topicQueue }),
          queryClient.invalidateQueries({ queryKey: reviewKeys.currentLabel(payload.url_id) }),
        ]);
      }
    },
  });

  const batch = useMutation({
    mutationKey: reviewKeys.batchMutation,
    mutationFn: (cursor: string | null) => reviewApi.llmLabelsBatch(cursor),
    onSuccess: (result) => {
      setBatchCursor(result.next_cursor);
      pushToast({ kind: 'success', title: `LLM batch finished: ${result.persisted_count} labels saved` });
    },
    onError: (error) => pushError('LLM batch failed', error),
    // Earlier pages may have committed even if a later provider call fails.
    onSettled: () => queryClient.invalidateQueries({ queryKey: reviewKeys.all }),
  });

  return {
    blind, setBlind, reviewedIds, selectedUrlId, setSelectedUrlId, currentLabelUrlId,
    batch, batchCursor, setBatchCursor, labelPending, batchPending,
    selectUrl: (urlId: number) => {
      navigation.current += 1;
      setSelectedUrlId(urlId);
    },
    openLabel: (urlId: number) => {
      navigation.current += 1;
      setCurrentLabelUrlId(urlId);
    },
    submitLabel: (item: TopicReviewItem, value: PageLabel, discovery: DiscoveryLabel, source: LabelSubmission['source']) => {
      if (value === 'abstain' && discovery === 'unknown') {
        if (source === 'queue') {
          finishReview(item.url_id, navigation.current);
          pushToast({ kind: 'success', title: 'Abstained; moved to next page' });
        }
        return;
      }
      label.mutate({
        payload: { url_id: item.url_id, observed_capture_id: item.observed_capture_id!, label: value, discovery },
        source,
        navigation: navigation.current,
      });
    },
  };
};

export type TopicReviewSession = ReturnType<typeof useTopicReviewSession>;
