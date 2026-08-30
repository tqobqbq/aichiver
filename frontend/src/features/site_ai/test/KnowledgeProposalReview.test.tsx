import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { siteAiApi } from '@/features/site_ai/api';
import { KnowledgeProposalReview } from '@/features/site_ai/components/KnowledgeProposalReview';
import type {
  SiteAiKnowledgePromotionReceipt,
  SiteAiKnowledgeProposal,
} from '@/features/site_ai/types';
import { ToastProvider } from '@/shared/lib/toast';

const manifestSha256 = 'a'.repeat(64);
const candidateSha256 = 'b'.repeat(64);

const proposal: SiteAiKnowledgeProposal = {
  profile: 'aichiver-site-ai-knowledge-proposal-v1',
  job_id: 7,
  apex_domain_id: 11,
  candidate_commit_oid: 'opaque-commit',
  review_epoch: 3,
  manifest_sha256: manifestSha256,
  captured_at: '2026-08-24T12:00:00+00:00',
  topics: [{
    candidate_path: 'principles/example.md',
    candidate_sha256: candidateSha256,
    content: 'Candidate-specific draft.',
    suggested_approved_path: 'principles/example.md',
    expected_approved_sha256: null,
    promoted: false,
  }],
  requires_explicit_promotion: true,
};

const receipt: SiteAiKnowledgePromotionReceipt = {
  profile: 'aichiver-site-ai-knowledge-promotion-v1',
  promoted_at: '2026-08-24T12:01:00+00:00',
  job_id: 7,
  apex_domain_id: 11,
  candidate_commit_oid: 'opaque-commit',
  review_epoch: 3,
  manifest_sha256: manifestSha256,
  candidate_path: 'principles/example.md',
  candidate_sha256: candidateSha256,
  approved_path: 'shared/example.md',
  previous_approved_sha256: null,
  approved_sha256: 'c'.repeat(64),
  approved_bytes: 27,
  reviewed_generic_attestation: true,
};

const promotedProposal: SiteAiKnowledgeProposal = {
  ...proposal,
  topics: proposal.topics.map((topic) => ({ ...topic, promoted: true })),
};

afterEach(() => vi.restoreAllMocks());

describe('knowledge proposal review', () => {
  it('requires an independent explicit attestation and promotion', async () => {
    const inspect = vi.spyOn(siteAiApi, 'knowledgeProposal')
      .mockResolvedValueOnce(proposal)
      .mockResolvedValue(promotedProposal);
    const promote = vi.spyOn(siteAiApi, 'promoteKnowledge').mockResolvedValue(receipt);
    const queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false, staleTime: Number.POSITIVE_INFINITY },
        mutations: { retry: false },
      },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <ToastProvider>
          <KnowledgeProposalReview
            jobId={7}
            apexDomainId={11}
            candidateCommitOid="opaque-commit"
            reviewEpoch={3}
          />
        </ToastProvider>
      </QueryClientProvider>,
    );
    const user = userEvent.setup();

    expect(await screen.findByText(
      'Accept does not promote knowledge. Review and promote each reusable topic explicitly.',
    )).toBeVisible();
    expect(inspect).toHaveBeenCalledWith(7, 11, 'opaque-commit', 3, null);
    const promoteButton = await screen.findByRole('button', { name: 'Promote' });
    expect(promoteButton).toBeDisabled();

    const approvedPath = screen.getByLabelText('Approved knowledge path');
    await user.clear(approvedPath);
    await user.type(approvedPath, 'shared/example.md');
    const content = screen.getByLabelText('Reviewed generic content');
    await user.clear(content);
    await user.type(content, 'Reviewed generic knowledge.');
    await user.click(screen.getByLabelText(
      'I attest that this reviewed text is generic, reusable knowledge.',
    ));
    await user.click(promoteButton);

    await waitFor(() => expect(promote).toHaveBeenCalledWith(7, {
      apex_domain_id: 11,
      candidate_commit_oid: 'opaque-commit',
      review_epoch: 3,
      manifest_sha256: manifestSha256,
      candidate_path: 'principles/example.md',
      candidate_sha256: candidateSha256,
      approved_path: 'shared/example.md',
      reviewed_content: 'Reviewed generic knowledge.',
      expected_approved_sha256: null,
      reviewed_generic_attestation: true,
    }));
    expect(await screen.findByRole('button', { name: 'Promoted' })).toBeDisabled();
    expect(screen.getByLabelText('Approved knowledge path')).toBeDisabled();
    expect(screen.getByLabelText('Reviewed generic content')).toBeDisabled();
    expect(queryClient.getQueryData([
      'site-ai',
      'jobs',
      7,
      'knowledge-proposal',
      11,
      'opaque-commit',
      3,
      manifestSha256,
    ])).toEqual(promotedProposal);
  });
});
