import type { ReactNode } from 'react';
import { ExternalLink, History } from 'lucide-react';
import { StatusBadge } from '@/shared/components/Console';
import type { TopicReviewItem } from '../types';
import { PageEvidence } from './PageEvidence';

export const PageReviewCard = ({
  item,
  blind,
  actions,
  onHistory,
}: {
  item: TopicReviewItem;
  blind: boolean;
  actions: ReactNode;
  onHistory: () => void;
}) => (
  <article className="page-review-card">
    <header>
      <div>
        <span className="eyebrow">URL #{item.url_id}{item.observed_capture_id ? ` · capture ${item.observed_capture_id}` : ''}</span>
        {item.url ? (
          <a href={item.url} target="_blank" rel="noreferrer">
            {item.url}<ExternalLink size={14} aria-hidden="true" />
          </a>
        ) : <strong>URL unavailable</strong>}
      </div>
      {!blind && item.review_reason ? <StatusBadge tone="info">{item.review_reason}</StatusBadge> : null}
    </header>
    <PageEvidence item={item} blind={blind} />
    {actions}
    <button className="secondary history-button" type="button" onClick={onHistory}>
      <History size={17} />Current label
    </button>
  </article>
);
