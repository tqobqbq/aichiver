import type { SweepSnapshot } from '@/shared/api/frontier';

export type PageLabel = 'strong' | 'weak' | 'irrelevant' | 'abstain';
export type DiscoveryLabel = 'useful' | 'not_useful' | 'unknown';

export interface KeywordMatch {
  term: string;
  kind: string;
  occurrences: number;
}

interface PageProjection {
  score: number;
  epistemic: number | null;
  page_percentile: number | null;
  best_parent_percentile: number | null;
  admission_propensity: number;
}

interface PageFeatureEvidence {
  readable_text: string;
  readable_text_truncated_for_review: boolean;
  readable_char_count: number;
  token_count: number;
  keyword_score: number;
  extraction_truncated: boolean;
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

interface PageModelPrediction {
  value: number;
  epistemic: number | null;
  information: number | null;
  percentile: number | null;
  verify: boolean;
}

export interface TopicReviewItem {
  url_id: number;
  url: string;
  observed_capture_id: string | null;
  review_reason: string;
  evidence_complete: boolean;
  page_evidence: PageFeatureEvidence | null;
  page_model: PageModelPrediction | null;
  current_projection: PageProjection;
}

export interface TopicReviewSubject {
  url_id: number;
  url: string;
}

export interface TopicReviewQueuePayload {
  items: TopicReviewSubject[];
  has_more: boolean;
  next_cursor: string | null;
}

export interface PageLabelPayload {
  url_id: number;
  observed_capture_id: string;
  label: PageLabel;
  discovery: DiscoveryLabel;
}

export interface LLMBatchResult {
  persisted_count: number;
  abstained_count: number;
  human_label_kept_count: number;
  skipped_no_evidence_count: number;
  skipped_input_limit_count: number;
  skipped_evidence_changed_count: number;
  next_cursor: string | null;
}

export interface TopicLabelRecord {
  url_id: number;
  label: PageLabel;
  discovery: DiscoveryLabel;
  source: 'human' | 'llm';
  provider: string;
  model: string | null;
  created_at: number;
}

export interface TopicCurrentLabelPayload {
  subject: TopicReviewSubject;
  review_item: TopicReviewItem;
  label: TopicLabelRecord | null;
}

export type TermDecision = 'pin' | 'veto' | 'clear';
export type TermEvidenceStatus = 'contrasting' | 'pending' | 'unobserved';

export interface TermCandidate {
  term: string;
  status: TermEvidenceStatus | 'pin' | 'veto';
  evidence_status: TermEvidenceStatus;
  proposal_source: string | null;
  discovery_positive_hits: number;
  positive_hits: number;
  positive_exposure: number;
  positive_rate: number | null;
  negative_hits: number;
  negative_exposure: number;
  negative_rate: number | null;
  rate_difference: number | null;
  contrast_margin: number | null;
}

export interface TermCandidatesPayload {
  items: TermCandidate[];
  candidate_total: number;
  pending_items: TermCandidate[];
  pending_total: number;
  evidence: {
    kind: 'subsequent_labeled_observations';
    positive_observations: number;
    negative_observations: number;
    min_positive_hits: number;
    min_negative_exposure: number;
  };
}

export interface TermDecisionPayload {
  decision: TermDecision;
}

export interface LearningStatusPayload {
  policy: { available: boolean; version: string | null; learning_enabled: boolean; error: string | null };
  checkpoint: { state: 'committed' | 'missing'; bytes: number | null };
  sweep: (SweepSnapshot & { completion: number }) | null;
}
