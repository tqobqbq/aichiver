import { useMemo } from 'react';
import { useInfiniteQuery } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import { mergeDiffPages, nextContentOffset } from '../pages';
import { useSourceFiles } from '../useSourceFiles';
import type { SiteAiJob } from '../types';
import { FileBrowser } from './FileBrowser';
import { CursorLoadMore, QueryState } from '@/shared/components/Console';
import { formatBytes } from '@/shared/lib/format';

export const useCandidateChanges = (job: Pick<SiteAiJob, 'job_id' | 'candidate_commit_oid'> | null) => {
  const candidateCommitOid = job?.candidate_commit_oid ?? null;
  const jobDiff = useInfiniteQuery({
    queryKey: siteAiKeys.diff(job?.job_id ?? null, candidateCommitOid),
    queryFn: ({ pageParam }) => siteAiApi.jobDiff(job!.job_id, candidateCommitOid!, pageParam),
    initialPageParam: 0,
    getNextPageParam: nextContentOffset,
    staleTime: 'static',
    enabled: candidateCommitOid !== null,
  });
  const diffContent = useMemo(() => mergeDiffPages(jobDiff.data?.pages), [jobDiff.data]);
  const source = useSourceFiles(job && candidateCommitOid
    ? { kind: 'candidate', jobId: job.job_id, commitOid: candidateCommitOid }
    : null);
  return { candidateCommitOid, jobDiff, diffContent, source, readError: diffContent.error ?? jobDiff.error ?? source.error };
};

export const CandidateChanges = ({ changes }: { changes: ReturnType<typeof useCandidateChanges> }) => {
  const { candidateCommitOid, jobDiff, diffContent, source } = changes;
  if (!candidateCommitOid) return <p className="muted">本轮尚无候选改动。</p>;
  return <>
    <details className="detail-section" open>
      <summary>Candidate diff</summary>
      <QueryState query={jobDiff} error={diffContent.error}>
        <div className="package-file-heading"><span>{formatBytes(diffContent.value?.content_bytes)} / {formatBytes(diffContent.value?.total_bytes)} · base {diffContent.value?.base_commit_oid?.slice(0, 12) ?? 'empty'}</span></div>
        <pre className="diff-block">{(diffContent.value?.content ?? '').split('\n').map((line, index) => <span key={index} className={`diff-line ${line.startsWith('@@') ? 'hunk' : line.startsWith('+') ? 'added' : line.startsWith('-') ? 'removed' : ''}`}>{line}{'\n'}</span>)}</pre>
        <CursorLoadMore query={jobDiff} label="Load next diff range" />
      </QueryState>
    </details>
    <QueryState query={source.itemsQuery} error={source.fileList.error} empty={source.fileList.value?.total === 0} emptyLabel="Candidate has no files">
      <div className="package-file-heading"><h3>Candidate files</h3><span>{source.fileList.value?.loaded ?? 0} / {source.fileList.value?.total ?? 0} · commit {candidateCommitOid.slice(0, 12)}</span></div>
      <FileBrowser {...source} />
    </QueryState>
  </>;
};
