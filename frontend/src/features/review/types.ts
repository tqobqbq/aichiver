import type { CaptureId } from '@/shared/api/wire';

export type HumanSubjectId = number | CaptureId;

interface HumanLabelSpec {
  kind: string;
  label?: string;
  subjects: string[];
  vocabulary: string[];
}

export interface HumanLabelSpecs { items?: HumanLabelSpec[] }
export interface HumanLabelQueueItem extends Record<string, unknown> { id: HumanSubjectId }
export interface HumanLabelQueue {
  kind?: string;
  subject_kind?: string;
  vocabulary?: string[];
  items?: HumanLabelQueueItem[];
  has_more?: boolean;
  next_cursor?: HumanSubjectId | null;
}
export interface HumanLabelRecord {
  id: number;
  label?: string;
  note?: string | null;
  reviewer?: string | null;
  evidence?: Record<string, unknown> | null;
  created_at?: number | null;
}
export interface HumanLabelHistoryPayload {
  items?: HumanLabelRecord[];
  latest?: HumanLabelRecord | null;
  has_more?: boolean;
  next_cursor?: string | number | null;
}
export interface TopicReviewItem extends Record<string, unknown> {
  url_id: number;
  url?: string;
  review_reason?: string;
}
export interface TopicReviewQueuePayload {
  items?: TopicReviewItem[];
  has_more?: boolean;
  next_cursor?: string | null;
}
export type TopicLabelHistoryPayload = HumanLabelHistoryPayload;
