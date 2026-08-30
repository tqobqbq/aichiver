import { useState } from 'react';
import { LearningStatus } from './components/LearningStatus';
import { TermCandidateReview } from './components/TermCandidateReview';
import { TopicPageReview } from './components/TopicPageReview';

const PAGE_REVIEW = 'topic_relevance';
const TERM_REVIEW = 'term_candidates';
const LEARNING_STATUS = 'learning_status';

export const ReviewPage = () => {
  const [view, setView] = useState(PAGE_REVIEW);
  const tabs = [
    { id: PAGE_REVIEW, label: 'Page Topic Review' },
    { id: TERM_REVIEW, label: 'Term Candidates' },
    { id: LEARNING_STATUS, label: 'Learning Status' },
  ];

  return (
    <div className="page-stack">
      <div className="review-tabs" role="tablist">
        {tabs.map((tab) => (
          <button
            type="button"
            role="tab"
            aria-selected={view === tab.id}
            className={view === tab.id ? 'active' : ''}
            key={tab.id}
            onClick={() => setView(tab.id)}
          >{tab.label}</button>
        ))}
      </div>
      {view === PAGE_REVIEW ? <TopicPageReview /> : null}
      {view === TERM_REVIEW ? <TermCandidateReview /> : null}
      {view === LEARNING_STATUS ? <LearningStatus /> : null}
    </div>
  );
};
