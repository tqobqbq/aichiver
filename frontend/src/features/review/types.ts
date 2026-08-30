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
  disagreement: number | null;
  evidence_count: number | null;
  lineage: string | null;
  served_update_counter: number | null;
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
  confidence: number;
  reason_codes: string[];
  evidence: PageEvidenceItem[];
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

export type TermDecision = 'approve' | 'reject' | 'abstain';

export interface TermCandidate {
  id: number;
  term: string;
  status?: string;
  evidence?: Record<string, unknown> | PageEvidenceItem[];
}

export interface TermCandidatesPayload { items?: TermCandidate[] }

export interface TermDecisionPayload {
  decision: TermDecision;
  confidence: number;
  reason_codes: string[];
  evidence: PageEvidenceItem[];
}

export interface DurableCheckpoint {
  family: string;
  state: string;
  generation?: number | null;
  lineage?: string | null;
  feature_schema_version?: number | null;
  calibration_contract?: string | null;
  sample_count?: number;
  member_update_counts?: number[];
  family_model_digest?: string | null;
}

interface DurableSweepStatus {
  cursor: number;
  fixed_tail: number;
  threshold_round: number;
  urgency_policy_version: string;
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
  feedback: {
    durable_counts_available: boolean;
    reason?: string | null;
    exact_expansion_count: number | null;
    lower_bound_telemetry_count: number | null;
    weak_expansion_count: number | null;
  };
}
