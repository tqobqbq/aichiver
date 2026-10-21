import type {
  PageLabel,
  DiscoveryLabel,
  PageLabelPayload,
  TopicReviewItem,
} from './types';
import { captureIdFromWire } from '@/shared/api/wire';

export const canPersistPageLabel = (item: TopicReviewItem | null | undefined): boolean => Boolean(
  item?.evidence_complete
  && item.observed_capture_id
  && item.page_evidence
);

export const pageLabelPayload = (item: TopicReviewItem, label: PageLabel, discovery: DiscoveryLabel = 'unknown'): PageLabelPayload => {
  const observedCaptureId = item.observed_capture_id === null
    ? null
    : captureIdFromWire(item.observed_capture_id);
  if ((label !== 'abstain' || discovery !== 'unknown') && !canPersistPageLabel(item)) {
    throw new Error('A persisted page label requires current bounded capture evidence.');
  }
  return {
    url_id: item.url_id,
    observed_capture_id: observedCaptureId,
    label,
    discovery,
  };
};
