import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiGlobalNotesReview, SiteAiGlobalNotesReviews } from '../types';
import { QueryState } from '@/shared/components/Console';
import { Panel } from '@/shared/components/Panel';
import { useToast } from '@/shared/lib/toast';

export const GlobalNotesReview = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const reviews = useQuery({
    queryKey: siteAiKeys.globalNotesReviews,
    queryFn: siteAiApi.globalNotesReviews,
    refetchInterval: 2500,
  });
  const decide = useMutation({
    mutationFn: ({ review, approve }: { review: SiteAiGlobalNotesReview; approve: boolean }) =>
      approve
        ? siteAiApi.approveGlobalNotes(review.job_id, review.turn_id)
        : siteAiApi.rejectGlobalNotes(review.job_id, review.turn_id),
    onSuccess: (receipt) => {
      queryClient.setQueryData<SiteAiGlobalNotesReviews>(siteAiKeys.globalNotesReviews, (current) => ({
        items: (current?.items ?? []).filter((review) =>
          review.job_id !== receipt.job_id || review.turn_id !== receipt.turn_id),
      }));
      pushToast({ kind: 'success', title: `Global notes ${receipt.decision}` });
      void queryClient.invalidateQueries({ queryKey: siteAiKeys.globalNotesReviews });
    },
    onError: (error) => {
      pushError('Unable to review global notes', error);
      void queryClient.invalidateQueries({ queryKey: siteAiKeys.globalNotesReviews });
    },
  });

  return (
    <Panel title="GLOBAL_NOTES review">
      <p className="muted">Approve replaces the shared notes with this edit. Notes review is independent of package review.</p>
      <QueryState
        loading={reviews.isPending}
        error={!reviews.data ? reviews.error : null}
        staleError={reviews.data ? reviews.error : null}
        empty={reviews.data?.items.length === 0}
        emptyLabel="No notes awaiting review"
        onRetry={() => void reviews.refetch()}
      >
        {reviews.data?.items.map((review, index) => (
          <details className="detail-section" key={`${review.job_id}:${review.turn_id}`} open>
            <summary>Workflow #{review.job_id} · notes update {index + 1}</summary>
            <pre className="diff-block" aria-label={`GLOBAL_NOTES diff for workflow #${review.job_id}`}>{review.diff}</pre>
            <div className="site-ai-review-actions">
              <button type="button" disabled={decide.isPending || Boolean(reviews.error)}
                onClick={() => decide.mutate({ review, approve: true })}>Approve notes</button>
              <button className="secondary" type="button" disabled={decide.isPending || Boolean(reviews.error)}
                onClick={() => decide.mutate({ review, approve: false })}>Reject notes</button>
            </div>
          </details>
        ))}
      </QueryState>
    </Panel>
  );
};
