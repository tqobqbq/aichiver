import { useEffect, useMemo, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiApexBinding, SiteAiReviewAction } from '../types';
import {
  mergeSiteAiCandidateFileLists,
  mergeSiteAiCandidateFilePages,
  mergeSiteAiDiffPages,
} from '../pages';
import { ACTIVE_JOB_STATES } from './JobList';
import { FileBrowser } from './FileBrowser';
import { isLiveQuery, pinnedContentOptions } from '@/shared/api/refresh';
import { CursorLoadMore, QueryState, formatBytes } from '@/shared/components/Console';
import { Panel } from '@/shared/components/Panel';
import { cursorLoadError } from '@/shared/lib/pagination';
import { humanizeStatus, statusTone } from '@/shared/lib/status';
import { useToast } from '@/shared/lib/toast';

const RECEIPT_TITLES: Record<SiteAiReviewAction, string> = {
  modify: 'Modification queued',
  reject: 'Candidate rejected',
  accept: 'Acceptance queued',
};

const bindingSource = ({ from_package_id: from }: SiteAiApexBinding) =>
  from === null ? '新主域' : from === 0 ? '当前使用 package 0' : `从 package ${from} 迁移，需人工审核`;

/** The additional apexes this candidate routes to its package; activation rechecks each one. */
const ApexBindings = ({ bindings }: { bindings: SiteAiApexBinding[] }) => (
  <section className="detail-section" aria-label="Additional apex bindings">
    <h3>附加主域绑定</h3>
    <ul>
      {bindings.map((binding) => (
        <li key={binding.apex_hostname}><code>{binding.apex_hostname}</code>：{bindingSource(binding)}</li>
      ))}
    </ul>
    <p className="muted">发布时逐项核对归属；提交后归属已变化的项会跳过并写入处置说明。</p>
  </section>
);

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
    ...pinnedContentOptions(candidateCommitOid),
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
    ...pinnedContentOptions(candidateCommitOid),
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
    ...pinnedContentOptions(candidateCommitOid),
    enabled: jobId !== null && candidateCommitOid !== null && selectedFile !== null,
  });
  const fileContent = useMemo(
    () => mergeSiteAiCandidateFilePages(candidateFile.data?.pages, candidateCommitOid ?? ''),
    [candidateCommitOid, candidateFile.data],
  );

  // Candidate bytes are pinned to their commit OID, so a review decision
  // only re-reads the live job facts around them.
  const refresh = () => queryClient.invalidateQueries({ queryKey: siteAiKeys.all, predicate: isLiveQuery });
  const reviewJob = useMutation({
    mutationFn: ({ action }: { action: SiteAiReviewAction }) => {
      if (!currentJob) throw new Error('Select a job');
      if (action === 'modify' && !reviewInstruction.trim()) {
        throw new Error('Modification instruction is required');
      }
      const commitOid = currentJob.candidate_commit_oid;
      if (!commitOid) throw new Error('This job has no candidate to review');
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
      pushToast({ kind: 'success', title: `Workflow #${receipt.job_id} was cancelled` });
      void refresh();
    },
    onError: (error) => pushError('Cancel failed', error),
  });
  const allowed = new Set(currentJob?.allowed_actions ?? []);
  const resumeJob = useMutation({
    mutationFn: () => {
      if (!currentJob) throw new Error('Select a job');
      return siteAiApi.resumeJob(currentJob.job_id);
    },
    onSuccess: (receipt) => {
      pushToast({ kind: 'success', title: `Workflow #${receipt.job_id} was requeued` });
      void refresh();
    },
    onError: (error) => pushError('Requeue failed', error),
  });

  return (
    <Panel
      title={currentJob ? `Workflow #${currentJob.job_id}` : 'Human review'}
      pill={currentJob ? humanizeStatus(currentJob.state) : 'No selection'}
      pillTone={statusTone(currentJob?.state)}
    >
      {jobId === null ? (
        <div className="state">Select an authoring job</div>
      ) : (
        <QueryState
          loading={job.isPending}
          error={!currentJob ? job.error : null}
          staleError={currentJob ? job.error : null}
          onRetry={() => void job.refetch()}
        >
          {currentJob ? (
            <>
              {currentJob.manual_review_required ? <p role="status">自动审核已达到返修上限，已转人工审核。</p> : null}
              {currentJob.review_rounds > 0 ? <p className="muted">自动返修轮数：{currentJob.review_rounds}</p> : null}
              {currentJob.resolution ? <p>生成 / 审核 / 处置说明：{currentJob.resolution}</p> : null}
              {currentJob.wait_for_apex_id != null ? <p role="status">等待域名 #{currentJob.wait_for_apex_id} 的任务结束后重新选包；等待期间不占 LLM 名额。</p> : null}
              {currentJob.apex_bindings.length > 0 ? <ApexBindings bindings={currentJob.apex_bindings} /> : null}
              <dl className="kv-grid"><dt>Operation</dt><dd>{currentJob.operation}</dd><dt>Apex</dt><dd>{currentJob.apex_domain_id ?? 'package scope'}</dd><dt>Target</dt><dd>{currentJob.target_package_id ?? 'not selected'}</dd><dt>Candidate commit</dt><dd><code>{currentJob.candidate_commit_oid ?? 'not validated'}</code></dd><dt>Claim epoch</dt><dd>{currentJob.claim_epoch}</dd><dt>Latest instruction</dt><dd>{currentJob.review_instruction ?? 'none'}</dd></dl>
              {candidateCommitOid ? <details className="detail-section" open><summary>Candidate diff</summary><QueryState loading={jobDiff.isPending} error={diffContent.error ?? (!jobDiff.data ? jobDiff.error : null)} onRetry={() => void jobDiff.refetch()}><div className="package-file-heading"><span>{formatBytes(diffContent.value?.content_bytes)} / {formatBytes(diffContent.value?.total_bytes)} · base {diffContent.value?.base_commit_oid?.slice(0, 12) ?? 'empty'}</span></div><pre className="diff-block">{diffContent.value?.content ?? ''}</pre><CursorLoadMore hasMore={jobDiff.hasNextPage} loading={jobDiff.isFetchingNextPage} error={cursorLoadError(jobDiff)} onLoad={() => void jobDiff.fetchNextPage()} onRetry={() => void jobDiff.fetchNextPage()} label="Load next diff range" /></QueryState></details> : null}
              {candidateCommitOid ? <QueryState loading={candidateFiles.isPending} error={fileList.error ?? (!candidateFiles.data ? candidateFiles.error : null)} empty={fileList.value?.total === 0} emptyLabel="Candidate has no files" onRetry={() => void candidateFiles.refetch()}><div className="package-file-heading"><h3>Candidate files</h3><span>{fileList.value?.loaded ?? 0} / {fileList.value?.total ?? 0} · commit {fileList.value?.commitOid?.slice(0, 12) ?? '…'}</span></div><FileBrowser items={fileItems} selected={selectedFile} onSelect={setSelectedFile} content={fileContent.value} loading={candidateFile.isPending} hasMoreItems={candidateFiles.hasNextPage} loadingMoreItems={candidateFiles.isFetchingNextPage} itemsError={cursorLoadError(candidateFiles)} onMoreItems={() => void candidateFiles.fetchNextPage()} hasMoreContent={candidateFile.hasNextPage} loadingMoreContent={candidateFile.isFetchingNextPage} contentError={fileContent.error ?? candidateFile.error} onMoreContent={() => void candidateFile.fetchNextPage()} onRetryContent={() => void candidateFile.refetch()} /></QueryState> : null}
              <div className="site-ai-review-actions">
                {allowed.has('modify') ? <label className="field grow"><span>Modification instruction</span><input value={reviewInstruction} onChange={(event) => setReviewInstruction(event.target.value)} /></label> : null}
                {allowed.has('modify') ? <button type="button" disabled={reviewJob.isPending || !reviewInstruction.trim()} onClick={() => reviewJob.mutate({ action: 'modify' })}>Request changes</button> : null}
                {allowed.has('reject') ? <button className="secondary" type="button" disabled={reviewJob.isPending} onClick={() => window.confirm('Reject this candidate?') && reviewJob.mutate({ action: 'reject' })}>Reject</button> : null}
                {allowed.has('accept') ? <button type="button" disabled={reviewJob.isPending || Boolean(diffContent.error || jobDiff.error)} onClick={() => window.confirm('Accept this candidate and begin publication?') && reviewJob.mutate({ action: 'accept' })}>Accept</button> : null}
                {allowed.has('cancel') ? <button className="secondary" type="button" disabled={cancelJob.isPending} onClick={() => cancelJob.mutate()}>Cancel</button> : null}
                {allowed.has('resume') ? <button type="button" disabled={resumeJob.isPending} onClick={() => resumeJob.mutate()}>重新排队</button> : null}
              </div>
              {allowed.has('accept') && !diffContent.error && !jobDiff.error && (!diffContent.value || diffContent.value.has_more) ? (
                <p role="status">{diffContent.value
                  ? `${formatBytes(diffContent.value.total_bytes - diffContent.value.content_bytes)} of this diff has not been loaded. You can accept the candidate now or load the remaining changes.`
                  : 'The diff has not been loaded. You can accept the candidate or wait to review the changes.'}</p>
              ) : null}
            </>
          ) : null}
        </QueryState>
      )}
    </Panel>
  );
};
