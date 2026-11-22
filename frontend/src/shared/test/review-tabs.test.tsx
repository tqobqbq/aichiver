import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { ReviewPage } from '@/features/review/Page';

vi.mock('@/features/review/useTopicReviewSession', () => ({ useTopicReviewSession: () => ({}) }));
vi.mock('@/features/review/components/TopicPageReview', () => ({ TopicPageReview: () => <p>Page review content</p> }));
vi.mock('@/features/review/components/TermCandidateReview', () => ({ TermCandidateReview: () => <p>Term review content</p> }));
vi.mock('@/features/review/components/LearningStatus', () => ({ LearningStatus: () => <p>Learning content</p> }));

it('moves tab focus with arrows but activates only with Enter or Space', async () => {
  render(<ReviewPage />);
  const user = userEvent.setup();
  const page = screen.getByRole('tab', { name: 'Page Topic Review' });
  const terms = screen.getByRole('tab', { name: 'Term Candidates' });
  const learning = screen.getByRole('tab', { name: 'Learning Status' });
  expect(screen.getByRole('tablist')).toHaveAccessibleName('Review views');
  expect(page).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByRole('tabpanel')).toHaveAccessibleName('Page Topic Review');

  await user.tab();
  expect(page).toHaveFocus();
  await user.keyboard('{ArrowRight}');
  expect(terms).toHaveFocus();
  expect(terms).toHaveAttribute('tabindex', '0');
  expect(page).toHaveAttribute('tabindex', '-1');
  expect(page).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByText('Page review content')).toBeVisible();

  await user.keyboard('{Enter}');
  expect(terms).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByRole('tabpanel')).toHaveAccessibleName('Term Candidates');
  expect(terms).toHaveAttribute('aria-controls', screen.getByRole('tabpanel').id);
  expect(screen.getByText('Term review content')).toBeVisible();
  await user.keyboard('{ArrowRight}');
  expect(learning).toHaveFocus();
  expect(terms).toHaveAttribute('aria-selected', 'true');
  await user.keyboard(' ');
  expect(screen.getByRole('tabpanel')).toHaveAccessibleName('Learning Status');
  expect(screen.getByText('Learning content')).toBeVisible();

  await user.keyboard('{ArrowRight}');
  expect(page).toHaveFocus();
  await user.keyboard('{ArrowLeft}');
  expect(learning).toHaveFocus();
});
