import { getJson, postJson, queryString } from '@/shared/api/client';
import type {
  HumanLabelHistoryPayload,
  HumanLabelQueue,
  HumanLabelSpecs,
  HumanSubjectId,
  TopicLabelHistoryPayload,
  TopicReviewQueuePayload,
} from './types';

export const reviewKeys = {
  all: ['review'] as const,
  specs: ['review', 'specs'] as const,
  topic: ['review', 'topic'] as const,
  topicQueue: ['review', 'topic', 'queue'] as const,
  queue: (kind: string, subjectKind: string) =>
    ['review', 'human', 'queue', kind, subjectKind] as const,
  history: (kind: string, subjectKind: string, subjectId: HumanSubjectId | null) =>
    ['review', 'human', 'history', kind, subjectKind, subjectId] as const,
};

export const reviewApi = {
  specs: () => getJson<HumanLabelSpecs>('/api/human-labels/specs'),
  queue: (kind: string, subjectKind: string, afterId?: HumanSubjectId | null) =>
    getJson<HumanLabelQueue>(`/api/human-labels/queue${queryString({
      kind,
      subject_kind: subjectKind,
      after_id: afterId,
    })}`),
  label: (payload: Record<string, unknown>) => postJson('/api/human-labels', payload),
  history: (
    kind: string,
    subjectKind: string,
    subjectId: HumanSubjectId,
    beforeId?: number | null,
  ) => getJson<HumanLabelHistoryPayload>(`/api/human-labels/history${queryString({
    kind,
    subject_kind: subjectKind,
    subject_id: subjectId,
    before_id: beforeId,
  })}`),
  topicQueue: (cursor?: string | null, limit = 25) =>
    getJson<TopicReviewQueuePayload>(`/api/topic-review/queue${queryString({ cursor, limit })}`),
  topicHistory: (urlId: number, cursor?: string | null) =>
    getJson<TopicLabelHistoryPayload>(`/api/topic-review/labels/${urlId}/history${queryString({ cursor })}`),
  topicLabel: (urlId: number, label: string, evidence?: Record<string, unknown>) =>
    postJson('/api/topic-review/labels', {
      url_id: urlId,
      label,
      reviewer: 'operator',
      evidence,
    }),
};
