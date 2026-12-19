import { queryOptions } from '@tanstack/react-query';
import { getJson, postJson, queryString } from '@/shared/api/client';
import type {
  LearningStatusPayload,
  LLMBatchResult,
  PageLabelPayload,
  TermCandidatesPayload,
  TermDecisionPayload,
  TopicCurrentLabelPayload,
  TopicLabelRecord,
  TopicReviewQueuePayload,
} from './types';

export const reviewKeys = {
  all: ['review'] as const,
  topicQueue: ['review', 'topic', 'queue'] as const,
  currentLabel: (urlId: number | null) => ['review', 'topic', 'current-label', urlId] as const,
  terms: ['review', 'topic', 'terms'] as const,
  status: ['review', 'topic', 'status'] as const,
  labelMutation: ['review', 'human-label'] as const,
  batchMutation: ['review', 'llm-batch'] as const,
};

export const reviewApi = {
  topicQueue: (cursor?: string | null, limit = 25, predictions = false) =>
    getJson<TopicReviewQueuePayload>(`/api/topic-review/queue${queryString({ cursor, limit, predictions: predictions ? 1 : null })}`),
  currentLabel: (urlId: number) =>
    getJson<TopicCurrentLabelPayload>(`/api/topic-review/labels/${urlId}`),
  topicLabel: (payload: PageLabelPayload) =>
    postJson<TopicLabelRecord | null>('/api/topic-review/labels', payload),
  llmLabelsBatch: (cursor: string | null = null, limit = 25) =>
    postJson<LLMBatchResult>('/api/topic-review/llm-labels/batch', { limit, cursor }),
  termCandidates: () =>
    getJson<TermCandidatesPayload>('/api/topic-review/term-candidates'),
  termDecision: (term: string, payload: TermDecisionPayload) =>
    postJson('/api/topic-review/term-candidates/decision', { term, ...payload }),
  learningStatus: () =>
    getJson<LearningStatusPayload>('/api/topic-review/status'),
};

export const currentLabelOptions = (urlId: number | null) => queryOptions({
  queryKey: reviewKeys.currentLabel(urlId),
  queryFn: () => reviewApi.currentLabel(urlId!),
  enabled: urlId !== null,
  staleTime: Infinity,
  meta: { autoRefresh: false },
});
