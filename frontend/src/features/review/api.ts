import { getJson, postJson, queryString } from '@/shared/api/client';
import type {
  LearningStatusPayload,
  LLMBatchResult,
  PageLabelPayload,
  TermCandidatesPayload,
  TermDecisionPayload,
  TopicLabelHistoryPayload,
  TopicReviewQueuePayload,
} from './types';

export const reviewKeys = {
  all: ['review'] as const,
  topicQueue: ['review', 'topic', 'queue'] as const,
  topicHistory: (urlId: number | null) => ['review', 'topic', 'history', urlId] as const,
  terms: ['review', 'topic', 'terms'] as const,
  status: ['review', 'topic', 'status'] as const,
};

export const reviewApi = {
  topicQueue: (cursor?: string | null, limit = 25) =>
    getJson<TopicReviewQueuePayload>(`/api/topic-review/queue${queryString({ cursor, limit })}`),
  topicHistory: (urlId: number, cursor?: string | null) =>
    getJson<TopicLabelHistoryPayload>(`/api/topic-review/labels/${urlId}/history${queryString({ cursor })}`),
  topicLabel: (payload: PageLabelPayload) =>
    postJson<{
      persisted: boolean;
      id: number | null;
      url_id: number;
      label: PageLabelPayload['label'];
      source: 'human';
    }>('/api/topic-review/labels', payload),
  llmLabelsBatch: (cursor: string | null = null, limit = 25) =>
    postJson<LLMBatchResult>('/api/topic-review/llm-labels/batch', { limit, cursor }),
  termCandidates: () =>
    getJson<TermCandidatesPayload>('/api/topic-review/term-candidates'),
  termDecision: (candidateId: string, payload: TermDecisionPayload) =>
    postJson(`/api/topic-review/term-candidates/${candidateId}/decision`, payload),
  learningStatus: () =>
    getJson<LearningStatusPayload>('/api/topic-review/status'),
};
