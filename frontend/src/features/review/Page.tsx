import { useState } from 'react';
import { LearningStatus } from './components/LearningStatus';
import { TermCandidateReview } from './components/TermCandidateReview';
import { TopicPageReview } from './components/TopicPageReview';
import { useTopicReviewSession } from './useTopicReviewSession';

const PAGE_REVIEW = 'topic_relevance';
const TERM_REVIEW = 'term_candidates';
const LEARNING_STATUS = 'learning_status';

export const ReviewPage = () => {
  const session = useTopicReviewSession();
  const [view, setView] = useState(PAGE_REVIEW);
  const [focusedTab, setFocusedTab] = useState(PAGE_REVIEW);
  const tabs = [
    { id: PAGE_REVIEW, label: 'Page Topic Review' },
    { id: TERM_REVIEW, label: 'Term Candidates' },
    { id: LEARNING_STATUS, label: 'Learning Status' },
  ];

  return (
    <div className="page-stack">
      <div className="review-tabs" role="tablist" aria-label="Review views" onKeyDown={(event) => {
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
        const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
        const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
        if (index < 0) return;
        event.preventDefault();
        buttons[(index + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length].focus();
      }}>
        {tabs.map((tab) => (
          <button
            type="button"
            role="tab"
            id={`review-tab-${tab.id}`}
            aria-controls="review-panel"
            aria-selected={view === tab.id}
            tabIndex={focusedTab === tab.id ? 0 : -1}
            key={tab.id}
            onFocus={() => setFocusedTab(tab.id)}
            onClick={() => setView(tab.id)}
          >{tab.label}</button>
        ))}
      </div>
      <div className="page-stack" role="tabpanel" id="review-panel" aria-labelledby={`review-tab-${view}`}>
        {view === PAGE_REVIEW ? <TopicPageReview session={session} /> : null}
        {view === TERM_REVIEW ? <TermCandidateReview /> : null}
        {view === LEARNING_STATUS ? <LearningStatus /> : null}
      </div>
    </div>
  );
};
