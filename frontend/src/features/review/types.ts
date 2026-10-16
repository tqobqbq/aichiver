export type PageLabel = 'strong' | 'weak' | 'irrelevant' | 'abstain';
type PersistedPageLabel = Exclude<PageLabel, 'abstain'>;

export interface PageEvidenceItem {
  code: string;
  excerpt: string;
}

export interface KeywordMatch {
  term: string;
  kind: string;
  occurrences: number;
}

interface PageProjection {
  d: number;
  e1: number | null;
  v: number;
}

interface PageFeatureEvidence {
  feature_schema_version: number;
  readable_text: string;
  readable_text_truncated_for_review: boolean;
  readable_char_count: number;
  token_count: number;
  feature_count: number;
  feature_vector_truncated: boolean;
  keyword_matches: KeywordMatch[];
  dom: {
    is_probably_readable: boolean;
    paragraph_count: number;
    content_block_count: number;
    candidate_content_block_count: number;
    template_noise_ratio: number;
    region_counts: Record<string, number>;
    language: string | null;
  };
}

interface PageDirectModelSummary {
  mean: number;
  trust: number;
  disagreement: number;
  evidence_count: number;
  lineage: string;
  served_update_counter: number;
}

export interface TopicReviewItem {
  url_id: number;
  url: string;
  observed_capture_id: string | null;
  review_reason: string;
  evidence_complete: boolean;
  page_evidence: PageFeatureEvidence | null;
  page_direct_model: PageDirectModelSummary | null;
  current_projection: PageProjection;
}

export interface TopicReviewQueuePayload {
  items: TopicReviewItem[];
  has_more: boolean;
  next_cursor: string | null;
}

export interface PageLabelPayload {
  url_id: number;
  observed_capture_id: string | null;
  label: PageLabel;
}

export interface LLMBatchResult {
  requested_limit: number;
  processed_count: number;
  persisted_count: number;
  abstained_count: number;
  skipped_no_evidence_count: number;
  has_more: boolean;
  next_cursor: string | null;
}

export interface TopicLabelRecord {
  id: number;
  label: PersistedPageLabel;
  source: 'human' | 'llm';
  provider: string;
  model: string | null;
  reason_codes: string[];
  evidence: PageEvidenceItem[];
  created_at: number;
}

export interface TopicLabelHistoryPayload {
  subject: { url_id: number; url: string };
  review_item: TopicReviewItem | null;
  items: TopicLabelRecord[];
  authoritative: TopicLabelRecord | null;
  latest: TopicLabelRecord | null;
  latest_append: TopicLabelRecord | null;
  has_more: boolean;
  next_cursor: string | null;
}

export type TermDecision = 'approve' | 'reject';

export interface TermStatistics {
  positive_weight: number;
  background_weight: number;
  positive_exposure: number;
  background_exposure: number;
  positive_rate: number | null;
  background_rate: number | null;
  rate_lift: number | null;
  score: number | null;
  qualified: boolean;
  reason: string;
}

export interface TermCandidate {
  id: string;
  term: string;
  status: 'pending' | 'approved' | 'rejected';
  evidence: TermStatistics;
  reviewed_at: number | null;
}

export interface TermCandidatesPayload { items: TermCandidate[] }

export interface TermDecisionPayload {
  decision: TermDecision;
}

export interface DurableCheckpoint {
  family: string;
  state: string;
  lineage?: string | null;
  feature_schema_version?: number | null;
  calibration_contract?: string | null;
  sample_count?: number;
  member_update_counts?: number[];
}

interface DurableSweepStatus {
  cursor: number;
  fixed_tail: number;
  threshold_round: number;
  urgency_policy_state: string;
  sweep_started_at: number | string;
  completion: number;
}

export interface LearningStatusPayload {
  policy: {
    available: boolean;
    version?: string | null;
    mode: string;
    predict?: boolean;
    update?: boolean;
    admission?: boolean;
    ordinary_gate?: boolean;
    expansion_in_value?: boolean;
  };
  checkpoints: { families: DurableCheckpoint[] };
  sweep: DurableSweepStatus | null;
}
