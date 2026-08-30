import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type {
  SiteAiKnowledgeProposalTopic,
} from '../types';
import { QueryState } from '@/shared/components/Console';
import { useToast } from '@/shared/lib/toast';

interface KnowledgeProposalIdentity {
  jobId: number;
  apexDomainId: number;
  candidateCommitOid: string;
  reviewEpoch: number;
}

interface BoundManifest {
  identity: string;
  sha256: string;
}

export const KnowledgeProposalReview = ({
  jobId,
  apexDomainId,
  candidateCommitOid,
  reviewEpoch,
}: KnowledgeProposalIdentity) => {
  const queryClient = useQueryClient();
  const identity = useMemo(
    () => JSON.stringify([jobId, apexDomainId, candidateCommitOid, reviewEpoch]),
    [apexDomainId, candidateCommitOid, jobId, reviewEpoch],
  );
  const [boundManifest, setBoundManifest] = useState<BoundManifest | null>(null);
  const manifestSha256 = boundManifest?.identity === identity
    ? boundManifest.sha256
    : null;
  const queryKey = siteAiKeys.knowledgeProposal(
    jobId,
    apexDomainId,
    candidateCommitOid,
    reviewEpoch,
    manifestSha256,
  );
  const proposal = useQuery({
    queryKey,
    queryFn: () => siteAiApi.knowledgeProposal(
      jobId,
      apexDomainId,
      candidateCommitOid,
      reviewEpoch,
      manifestSha256,
    ),
  });

  useEffect(() => {
    const inspected = proposal.data;
    if (!inspected || inspected.manifest_sha256 === manifestSha256) return;
    const exactKey = siteAiKeys.knowledgeProposal(
      jobId,
      apexDomainId,
      candidateCommitOid,
      reviewEpoch,
      inspected.manifest_sha256,
    );
    queryClient.setQueryData(exactKey, inspected);
    setBoundManifest({ identity, sha256: inspected.manifest_sha256 });
  }, [
    apexDomainId,
    candidateCommitOid,
    identity,
    jobId,
    manifestSha256,
    proposal.data,
    queryClient,
    reviewEpoch,
  ]);

  return (
    <details className="detail-section knowledge-proposal" open>
      <summary>Knowledge proposal</summary>
      <p className="notice warn knowledge-promotion-warning">
        Accept does not promote knowledge. Review and promote each reusable topic explicitly.
      </p>
      <QueryState
        loading={proposal.isPending}
        error={proposal.error}
        empty={proposal.data?.topics.length === 0}
        emptyLabel="This candidate proposes no reusable knowledge"
        onRetry={() => void proposal.refetch()}
      >
        {proposal.data ? (
          <div className="knowledge-topic-list">
            {proposal.data.topics.map((topic) => (
              <KnowledgeTopic
                key={`${proposal.data.manifest_sha256}:${topic.candidate_path}:${topic.candidate_sha256}:${topic.promoted}`}
                identity={{ jobId, apexDomainId, candidateCommitOid, reviewEpoch }}
                manifestSha256={proposal.data.manifest_sha256}
                topic={topic}
              />
            ))}
          </div>
        ) : null}
      </QueryState>
    </details>
  );
};

const KnowledgeTopic = ({
  identity,
  manifestSha256,
  topic,
}: {
  identity: KnowledgeProposalIdentity;
  manifestSha256: string;
  topic: SiteAiKnowledgeProposalTopic;
}) => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [approvedPath, setApprovedPath] = useState(topic.suggested_approved_path);
  const [reviewedContent, setReviewedContent] = useState(topic.content);
  const [attested, setAttested] = useState(false);
  const exactQueryKey = siteAiKeys.knowledgeProposal(
    identity.jobId,
    identity.apexDomainId,
    identity.candidateCommitOid,
    identity.reviewEpoch,
    manifestSha256,
  );
  const promote = useMutation({
    mutationFn: () => {
      if (!attested) throw new Error('Generic knowledge attestation is required');
      return siteAiApi.promoteKnowledge(identity.jobId, {
        apex_domain_id: identity.apexDomainId,
        candidate_commit_oid: identity.candidateCommitOid,
        review_epoch: identity.reviewEpoch,
        manifest_sha256: manifestSha256,
        candidate_path: topic.candidate_path,
        candidate_sha256: topic.candidate_sha256,
        approved_path: approvedPath.trim(),
        reviewed_content: reviewedContent,
        expected_approved_sha256: topic.expected_approved_sha256,
        reviewed_generic_attestation: true,
      });
    },
    onSuccess: (receipt) => {
      pushToast({
        kind: 'success',
        title: `Promoted knowledge to ${receipt.approved_path}`,
      });
      return queryClient.invalidateQueries({ queryKey: exactQueryKey });
    },
    onError: (error) => pushError('Knowledge promotion failed', error),
  });
  const disabled = topic.promoted || promote.isPending;
  const ready = Boolean(approvedPath.trim() && reviewedContent.trim() && attested);

  return (
    <form
      className="knowledge-topic"
      onSubmit={(event) => {
        event.preventDefault();
        if (!disabled && ready) promote.mutate();
      }}
    >
      <div className="knowledge-topic-heading">
        <div>
          <span className="eyebrow">Candidate topic</span>
          <code>{topic.candidate_path}</code>
        </div>
        <span className={`badge ${topic.promoted ? 'ok' : 'info'}`}>
          {topic.promoted ? 'Promoted' : 'Review required'}
        </span>
      </div>
      <label className="field">
        <span>Approved knowledge path</span>
        <input
          value={approvedPath}
          disabled={disabled}
          onChange={(event) => setApprovedPath(event.target.value)}
        />
      </label>
      <label className="field">
        <span>Reviewed generic content</span>
        <textarea
          value={reviewedContent}
          disabled={disabled}
          rows={7}
          onChange={(event) => setReviewedContent(event.target.value)}
        />
      </label>
      <div className="knowledge-topic-proof">
        <span>Candidate SHA-256 <code>{topic.candidate_sha256}</code></span>
        <span>
          Approved baseline{' '}
          <code>{topic.expected_approved_sha256 ?? 'new file'}</code>
        </span>
      </div>
      <div className="knowledge-topic-actions">
        <label className="toggle knowledge-attestation">
          <input
            type="checkbox"
            checked={attested}
            disabled={disabled}
            onChange={(event) => setAttested(event.target.checked)}
          />
          <span>I attest that this reviewed text is generic, reusable knowledge.</span>
        </label>
        <button type="submit" disabled={disabled || !ready}>
          {topic.promoted ? 'Promoted' : promote.isPending ? 'Promoting' : 'Promote'}
        </button>
      </div>
    </form>
  );
};
