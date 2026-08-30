import { useEffect, useMemo, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiReviewAction } from '../types';
import {
  isCompleteSiteAiDiff,
  mergeSiteAiCandidateFileLists,
  mergeSiteAiCandidateFilePages,
  mergeSiteAiDiffPages,
} from '../pages';
import { ACTIVE_JOB_STATES } from './JobList';
import { FileBrowser } from './FileBrowser';
import { KnowledgeProposalReview } from './KnowledgeProposalReview';
import { CursorLoadMore, QueryState, formatBytes } from '@/shared/components/Console';
import { Panel } from '@/shared/components/Panel';
import { cursorLoadError } from '@/shared/lib/pagination';
import { humanizeStatus, statusTone } from '@/shared/lib/status';
import { useToast } from '@/shared/lib/toast';

const RECEIPT_TITLES: Record<SiteAiReviewAction, string> = {
  modify: 'Modification queued',
  reject: 'Rejection queued',
  accept: 'Acceptance queued',
};

export const JobReview = ({
  jobId,
  onJobSelected,
}: {
  jobId: number | null;
  onJobSelected: (jobId: number) => void;
}) => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [reviewInstruction, setReviewInstruction] = useState('');
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const job = useQuery({
    queryKey: siteAiKeys.job(jobId),
    queryFn: () => siteAiApi.job(jobId as number),
    enabled: jobId !== null,
    refetchInterval: (query) => {
      const state = query.state.data?.state;
      return state !== undefined && ACTIVE_JOB_STATES.has(state) ? 2500 : false;
    },
  });
  const currentJob = job.data?.job_id === jobId ? job.data : null;
  const candidateCommitOid = currentJob?.candidate_commit_oid ?? null;
  const jobDiff = useInfiniteQuery({
    queryKey: siteAiKeys.diff(jobId, candidateCommitOid),
    queryFn: ({ pageParam }) => siteAiApi.jobDiff(jobId as number, candidateCommitOid as string, pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.has_more && page.next_offset !== null
      ? page.next_offset
      : undefined,
    enabled: jobId !== null && candidateCommitOid !== null,
  });
  const diffContent = useMemo(
    () => mergeSiteAiDiffPages(jobDiff.data?.pages, candidateCommitOid ?? ''),
    [candidateCommitOid, jobDiff.data],
  );
  const candidateFiles = useInfiniteQuery({
    queryKey: siteAiKeys.candidateFiles(jobId, candidateCommitOid),
    queryFn: ({ pageParam }) => siteAiApi.candidateFiles(
      jobId as number,
      candidateCommitOid as string,
      pageParam,
    ),
    initialPageParam: 0,
    getNextPageParam: (page) => page.has_more && page.next_offset !== null
      ? page.next_offset
      : undefined,
    enabled: jobId !== null && candidateCommitOid !== null,
  });
  const fileList = useMemo(
    () => mergeSiteAiCandidateFileLists(candidateFiles.data?.pages, candidateCommitOid ?? ''),
    [candidateCommitOid, candidateFiles.data],
  );
  const fileItems = fileList.value?.items ?? [];
  useEffect(() => {
    if (fileItems.length && !fileItems.some((item) => item.path === selectedFile)) {
      setSelectedFile(fileItems[0].path);
    }
    if (!fileItems.length) setSelectedFile(null);
  }, [fileItems, selectedFile]);
  const candidateFile = useInfiniteQuery({
    queryKey: siteAiKeys.candidateFile(jobId, candidateCommitOid, selectedFile),
    queryFn: ({ pageParam }) => siteAiApi.candidateFile(
      jobId as number,
      candidateCommitOid as string,
      selectedFile as string,
      pageParam,
    ),
    initialPageParam: 0,
    getNextPageParam: (page) => page.has_more && page.next_offset !== null
      ? page.next_offset
      : undefined,
    enabled: jobId !== null && candidateCommitOid !== null && selectedFile !== null,
  });
  const fileContent = useMemo(
    () => mergeSiteAiCandidateFilePages(candidateFile.data?.pages, candidateCommitOid ?? ''),
    [candidateCommitOid, candidateFile.data],
  );

  const refresh = () => queryClient.invalidateQueries({ queryKey: siteAiKeys.all });
  const reviewJob = useMutation({
    mutationFn: ({ action }: { action: SiteAiReviewAction }) => {
      if (!currentJob) throw new Error('Select a job');
      if (action === 'modify' && !reviewInstruction.trim()) {
        throw new Error('Modification instruction is required');
      }
      const commitOid = currentJob.state === 'activation_failed' && action === 'modify'
        ? null
        : currentJob.candidate_commit_oid ?? null;
      return siteAiApi.reviewJob(
        currentJob.job_id,
        action,
        commitOid,
        currentJob.claim_epoch,
        action === 'modify' ? reviewInstruction.trim() : undefined,
      );
    },
    onSuccess: (receipt, variables) => {
      setReviewInstruction('');
      onJobSelected(receipt.job_id);
      pushToast({
        kind: 'success',
        title: `${RECEIPT_TITLES[variables.action]} for workflow #${receipt.job_id}`,
      });
      void refresh();
    },
    onError: (error) => pushError('Review action failed', error),
  });
  const cancelJob = useMutation({
    mutationFn: () => {
      if (!currentJob) throw new Error('Select a job');
      return siteAiApi.cancelJob(currentJob.job_id);
    },
    onSuccess: (receipt) => {
      pushToast({ kind: 'success', title: `Workflow #${receipt.job_id} is canceling` });
      void refresh();
    },
    onError: (error) => pushError('Cancel failed', error),
  });
  const allowed = new Set(currentJob?.allowed_actions ?? []);

  return (
    <Panel
      title={currentJob ? `Workflow #${currentJob.job_id}` : 'Human review'}
      pill={currentJob ? humanizeStatus(currentJob.state) : 'No selection'}
      pillTone={statusTone(currentJob?.state)}
    >
      {jobId === null ? (
        <div className="state">Select an unfinished job</div>
      ) : (
        <QueryState
          loading={job.isPending}
          error={!currentJob ? job.error : null}
          staleError={currentJob ? job.error : null}
          onRetry={() => void job.refetch()}
        >
          {currentJob ? (
            <>
              <dl className="kv-grid"><dt>Operation</dt><dd>{currentJob.operation}</dd><dt>Apex</dt><dd>{currentJob.apex_domain_id ?? 'package-wide'}</dd><dt>Target</dt><dd>{currentJob.target_package_id ?? 'not selected'}</dd><dt>Candidate commit</dt><dd><code>{currentJob.candidate_commit_oid ?? 'not validated'}</code></dd><dt>Claim epoch</dt><dd>{currentJob.claim_epoch}</dd><dt>Latest instruction</dt><dd>{currentJob.review_instruction ?? 'none'}</dd></dl>
              {candidateCommitOid ? <details className="detail-section" open><summary>Candidate diff</summary><QueryState loading={jobDiff.isPending} error={diffContent.error ?? (!jobDiff.data ? jobDiff.error : null)} onRetry={() => void jobDiff.refetch()}><div className="package-file-heading"><span>{formatBytes(diffContent.value?.content_bytes)} / {formatBytes(diffContent.value?.total_bytes)} · base {diffContent.value?.base_commit_oid?.slice(0, 12) ?? 'empty'}</span></div><pre className="diff-block">{diffContent.value?.content ?? ''}</pre><CursorLoadMore hasMore={jobDiff.hasNextPage} loading={jobDiff.isFetchingNextPage} error={cursorLoadError(jobDiff)} onLoad={() => void jobDiff.fetchNextPage()} onRetry={() => void jobDiff.fetchNextPage()} label="Load next diff range" /></QueryState></details> : null}
              {candidateCommitOid ? <QueryState loading={candidateFiles.isPending} error={fileList.error ?? (!candidateFiles.data ? candidateFiles.error : null)} empty={fileList.value?.total === 0} emptyLabel="Candidate has no files" onRetry={() => void candidateFiles.refetch()}><div className="package-file-heading"><h3>Candidate files</h3><span>{fileList.value?.loaded ?? 0} / {fileList.value?.total ?? 0} · commit {fileList.value?.commitOid?.slice(0, 12) ?? '…'}</span></div><FileBrowser items={fileItems} selected={selectedFile} onSelect={setSelectedFile} content={fileContent.value} loading={candidateFile.isPending} hasMoreItems={candidateFiles.hasNextPage} loadingMoreItems={candidateFiles.isFetchingNextPage} itemsError={cursorLoadError(candidateFiles)} onMoreItems={() => void candidateFiles.fetchNextPage()} hasMoreContent={candidateFile.hasNextPage} loadingMoreContent={candidateFile.isFetchingNextPage} contentError={fileContent.error ?? candidateFile.error} onMoreContent={() => void candidateFile.fetchNextPage()} onRetryContent={() => void candidateFile.refetch()} /></QueryState> : null}
              {currentJob.state === 'awaiting_review'
                && currentJob.apex_domain_id !== null
                && candidateCommitOid !== null ? (
                  <KnowledgeProposalReview
                    jobId={currentJob.job_id}
                    apexDomainId={currentJob.apex_domain_id}
                    candidateCommitOid={candidateCommitOid}
                    reviewEpoch={currentJob.claim_epoch}
                  />
                ) : null}
              <div className="site-ai-review-actions">
                {allowed.has('modify') ? <label className="field grow"><span>Modification instruction</span><input value={reviewInstruction} onChange={(event) => setReviewInstruction(event.target.value)} /></label> : null}
                {allowed.has('modify') ? <button type="button" disabled={reviewJob.isPending || !reviewInstruction.trim()} onClick={() => reviewJob.mutate({ action: 'modify' })}>Request changes</button> : null}
                {allowed.has('reject') ? <button className="secondary" type="button" disabled={reviewJob.isPending} onClick={() => window.confirm('Reject this candidate?') && reviewJob.mutate({ action: 'reject' })}>Reject</button> : null}
                {allowed.has('accept') ? <button type="button" disabled={reviewJob.isPending || !isCompleteSiteAiDiff(diffContent.value) || Boolean(diffContent.error || jobDiff.error)} onClick={() => window.confirm('Accept this candidate and begin publication? Acceptance does not promote knowledge proposals.') && reviewJob.mutate({ action: 'accept' })}>Accept</button> : null}
                {allowed.has('cancel') ? <button className="secondary" type="button" disabled={cancelJob.isPending} onClick={() => cancelJob.mutate()}>Cancel</button> : null}
              </div>
            </>
          ) : null}
        </QueryState>
      )}
    </Panel>
  );
};
