import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render } from '@testing-library/react';
import { vi } from 'vitest';
import { reviewApi } from '../api';
import { ReviewPage } from '../Page';
import type { LLMBatchResult, TermCandidate, TermCandidatesPayload, TopicCurrentLabelPayload, TopicLabelRecord, TopicReviewItem } from '../types';
import { ToastProvider } from '@/shared/lib/toast';

export const page = (urlId: number, name = `page-${urlId}`): TopicReviewItem => ({
  url_id: urlId,
  url: `https://example.com/${name}`,
  observed_capture_id: String(urlId + 100),
  review_reason: 'high-topic',
  evidence_complete: true,
  page_evidence: {
    readable_text: `${name} readable archive content`,
    readable_text_truncated_for_review: false,
    readable_char_count: 100,
    token_count: 12,
    keyword_score: 3.0,
    extraction_truncated: false,
    keyword_matches: [{ term: 'archive', kind: 'approved', occurrences: 2 }],
    dom: {
      is_probably_readable: true, paragraph_count: 2, content_block_count: 3,
      template_noise_ratio: 0.1,
      region_counts: { main: 2, navigation: 1 }, language: 'en',
    },
  },
  page_model: { value: 0.62, strong: 0.2, weak: 0.42, discovery: 0.8, expected_value: 0.368, percentile: 0.9, verify: true },
  current_projection: { score: 0.6, page_percentile: 0.9, best_parent_percentile: null, admission_propensity: 1 },
});

export const record = (values: Partial<TopicLabelRecord> = {}): TopicLabelRecord => ({
  url_id: 1, label: 'strong', discovery: 'unknown', source: 'human', provider: 'operator-ui', model: null, created_at: 1000,
  ...values,
});

export const detail = (item: TopicReviewItem, label: TopicLabelRecord | null = null): TopicCurrentLabelPayload => ({
  subject: { url_id: item.url_id, url: item.url }, review_item: item, label,
});

export const batchResult = (values: Partial<LLMBatchResult> = {}): LLMBatchResult => ({
  persisted_count: 0, abstained_count: 0, failed_count: 0, cancelled_count: 0, human_label_kept_count: 0,
  skipped_no_evidence_count: 0, skipped_input_limit_count: 0, skipped_evidence_changed_count: 0,
  next_cursor: null, ...values,
});

export const termCandidate = (values: Partial<TermCandidate> = {}): TermCandidate => ({
  term: 'supported term', status: 'contrasting', evidence_status: 'contrasting',
  proposal_source: 'quoted_phrase', discovery_positive_hits: 1,
  positive_hits: 2, positive_exposure: 3, positive_rate: 2 / 3,
  negative_hits: 1, negative_exposure: 20, negative_rate: 0.05,
  reference_hits: 1, reference_pages: 2000, lift: 123.45, ...values,
});

export const termCandidates = (items: TermCandidate[] = [], values: Partial<TermCandidatesPayload> = {}): TermCandidatesPayload => ({
  items, candidate_total: items.filter((item) => item.status === 'contrasting').length,
  pending_items: [], pending_total: 0,
  evidence: {
    kind: 'later_positive_observations_against_reference_pages', positive_observations: 4, reference_pages: 2000,
    min_positive_hits: 2, min_lift: 100,
  },
  ...values,
});

export const mockReview = (items: TopicReviewItem[] = []) => ({
  queue: vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({
    items: items.map(({ url_id, url }) => ({ url_id, url })), has_more: false, next_cursor: null,
  }),
  details: vi.spyOn(reviewApi, 'currentLabel').mockImplementation(async (urlId) => detail(items.find((item) => item.url_id === urlId) ?? page(urlId))),
  save: vi.spyOn(reviewApi, 'topicLabel').mockImplementation(async ({ label, discovery }) => record({ label, discovery })),
});

export const renderPage = (client?: QueryClient) => {
  const queryClient = client ?? new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
  });
  return {
    queryClient,
    ...render(<QueryClientProvider client={queryClient}><ToastProvider><ReviewPage /></ToastProvider></QueryClientProvider>),
  };
};

export const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
