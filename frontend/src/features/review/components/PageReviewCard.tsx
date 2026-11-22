import type { ReactNode } from 'react';
import { ExternalLink, History } from 'lucide-react';
import { StatusBadge } from '@/shared/components/Console';
import { CaptureLink } from '@/shared/components/CaptureLink';
import type { TopicReviewItem } from '../types';
import { PageEvidence } from './PageEvidence';

export const PageReviewCard = ({
  item,
  blind,
  actions,
  onCurrentLabel,
}: {
  item: TopicReviewItem;
  blind: boolean;
  actions: ReactNode;
  onCurrentLabel: () => void;
}) => (
  <article className="page-review-card">
    <header>
      <div>
        <span className="eyebrow">URL #{item.url_id}{item.observed_capture_id ? <> · <CaptureLink kind="get" id={item.observed_capture_id} url={item.url} /></> : null}</span>
        <a href={item.url} target="_blank" rel="noreferrer">
          {item.url}<ExternalLink size={14} aria-hidden="true" />
        </a>
      </div>
      {!blind ? <StatusBadge tone="info">{item.review_reason}</StatusBadge> : null}
    </header>
    <PageEvidence item={item} blind={blind} />
    {actions}
    <button className="secondary history-button" type="button" onClick={onCurrentLabel}>
      <History size={17} />Current label
    </button>
  </article>
);
