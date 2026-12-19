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
    template_noise_ratio: number;
    region_counts: Record<string, number>;
    language: string | null;
  };
}

interface PageModelPrediction {
  value: number;
  strong: number | null;
  weak: number | null;
  discovery: number | null;
  expected_value: number | null;
  percentile: number | null;
  verify: boolean;
  acquisition?: number;
  disagreement?: number;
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
  strong?: number | null;
  discovery?: number | null;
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
  failed_count: number;
  cancelled_count: number;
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
  tier?: 'tier_a' | 'tier_b' | 'pending' | 'unobserved';
  proposal_source: string | null;
  discovery_positive_hits: number;
  positive_hits: number;
  positive_exposure: number;
  positive_rate: number | null;
  positive_hosts?: number;
  negative_hits?: number;
  negative_exposure?: number;
  negative_rate?: number | null;
  negative_hosts?: number;
  /** Matching reference hosts, counted only as far as the gate needs. */
  reference_hits: number | null;
  reference_pages: number;
  lift: number | null;
  coherence?: number;
  boundary_entropy?: number;
  weight?: number | null;
}

export interface TermCandidatesPayload {
  items: TermCandidate[];
  candidate_total: number;
  pending_items: TermCandidate[];
  pending_total: number;
  evidence: {
    kind: 'host_dispersed_dual_contrast_correlated' | 'later_positive_observations_against_reference_pages';
    positive_observations: number;
    negative_observations?: number;
    positive_hosts?: number;
    negative_hosts?: number;
    reference_pages: number;
    reference_hosts?: number;
    min_positive_hits: number;
    min_lift: number;
  };
}

export interface TermDecisionPayload {
  decision: TermDecision;
}

export interface LearningStatusPayload {
  policy: { available: boolean; version: string | null; learning_enabled: boolean; error: string | null };
  checkpoint: { state: 'committed' | 'pretrained' | 'missing'; bytes: number | null };
  sweep: (SweepSnapshot & { completion: number }) | null;
}
