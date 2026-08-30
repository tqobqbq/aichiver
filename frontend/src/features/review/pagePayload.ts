import type {
  PageEvidenceItem,
  PageLabel,
  PageLabelPayload,
  TermCandidate,
  TermDecisionPayload,
  TopicReviewItem,
} from './types';
import { captureIdFromWire } from '@/shared/api/wire';

const CODE = /^[a-z][a-z0-9_.-]{0,63}$/;

const boundedExcerpt = (value: string): string => value.trim().replace(/\s+/g, ' ').slice(0, 512);

const isEvidenceItem = (value: unknown): value is PageEvidenceItem => {
  if (!value || typeof value !== 'object') return false;
  const item = value as Partial<PageEvidenceItem>;
  return typeof item.code === 'string'
    && CODE.test(item.code)
    && typeof item.excerpt === 'string'
    && boundedExcerpt(item.excerpt).length > 0;
};

const objectExcerpt = (value: unknown): string => {
  try {
    const serialized = JSON.stringify(value);
    return typeof serialized === 'string' ? boundedExcerpt(serialized) : '';
  } catch {
    return '';
  }
};

export const pageEvidenceForSubmission = (item: TopicReviewItem): PageEvidenceItem[] => {
  const readable = boundedExcerpt(item.page_evidence?.readable_text ?? '');
  if (readable) return [{ code: 'readable_text', excerpt: readable }];
  const keywordExcerpt = objectExcerpt(item.page_evidence?.keyword_matches);
  if (keywordExcerpt && keywordExcerpt !== '[]') {
    return [{ code: 'keyword_matches', excerpt: keywordExcerpt }];
  }
  const domExcerpt = objectExcerpt(item.page_evidence?.dom);
  if (domExcerpt && domExcerpt !== '{}') return [{ code: 'page_dom', excerpt: domExcerpt }];
  return [];
};

export const canPersistPageLabel = (item: TopicReviewItem | null | undefined): boolean => Boolean(
  item?.evidence_complete
  && item.observed_capture_id
  && item.page_evidence
  && pageEvidenceForSubmission(item).length,
);

const reasonCodes = (label: PageLabel): string[] => [
  label === 'abstain' ? 'human_abstain' : 'human_review',
];

export const pageLabelPayload = (item: TopicReviewItem, label: PageLabel): PageLabelPayload => {
  const evidence = pageEvidenceForSubmission(item);
  const observedCaptureId = item.observed_capture_id === null
    ? null
    : captureIdFromWire(item.observed_capture_id);
  if (label !== 'abstain' && (evidence.length === 0 || observedCaptureId === null)) {
    throw new Error('A persisted page label requires current bounded capture evidence.');
  }
  return {
    url_id: item.url_id,
    observed_capture_id: observedCaptureId,
    label,
    confidence: 1,
    reason_codes: reasonCodes(label),
    evidence,
  };
};

export const termDecisionPayload = (
  candidate: TermCandidate,
  decision: TermDecisionPayload['decision'],
): TermDecisionPayload => {
  const evidence = Array.isArray(candidate.evidence)
    ? candidate.evidence.filter(isEvidenceItem).slice(0, 16)
    : (() => {
      const excerpt = objectExcerpt(candidate.evidence);
      return excerpt && excerpt !== '{}'
        ? [{ code: 'term_candidate_evidence', excerpt }]
        : [];
    })();
  if (decision !== 'abstain' && evidence.length === 0) {
    throw new Error('A term decision requires bounded candidate evidence.');
  }
  return {
    decision,
    confidence: 1,
    reason_codes: [decision === 'abstain' ? 'human_abstain' : 'human_review'],
    evidence,
  };
};
