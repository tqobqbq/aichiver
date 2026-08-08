import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FileCode2 } from 'lucide-react';
import { api } from '../api/client';
import type {
  DomainItem,
  SiteAiFilePayload,
  SiteAiFileItem,
  SiteAiJob,
  SiteAiJobState,
  SiteAiPackageSummary,
  SiteAiReviewAction,
  SiteAiStartOperation,
} from '../api/types';
import { CursorLoadMore, QueryState, formatBytes, formatUnix } from '../components/Console';
import { Panel } from '../components/Panel';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '../lib/pagination';
import {
  isCompleteSiteAiDiff,
  mergeSiteAiDiffPages,
  mergeSiteAiFileLists,
  mergeSiteAiFilePages,
} from '../lib/siteAiPages';
import { humanizeStatus, statusTone } from '../lib/status';
import { useToast } from '../lib/toast';

const ACTIVE_WORK_STATES = new Set<SiteAiJobState>([
  'generating', 'validating', 'publishing', 'activated', 'canceling', 'aborting',
  'rejecting', 'fencing', 'draining',
]);

const REVIEW_RECEIPT_TITLES: Record<SiteAiReviewAction, string> = {
  modify: 'Modification queued',
  reject: 'Rejection queued',
  accept: 'Acceptance queued',
};

const Detail = ({ title, value }: { title: string; value: unknown }) => {
  if (value === null || value === undefined) return null;
  return <details className="detail-section"><summary>{title}</summary><pre>{JSON.stringify(value, null, 2)}</pre></details>;
};

const FileBrowser = ({
  items,
  selected,
  onSelect,
  content,
  loading,
  hasMoreItems,
  loadingMoreItems,
  itemsError,
  onMoreItems,
  hasMoreContent,
  loadingMoreContent,
  contentError,
  onMoreContent,
  onRetryContent,
}: {
  items: SiteAiFileItem[];
  selected: string | null;
  onSelect: (path: string) => void;
  content?: SiteAiFilePayload;
  loading: boolean;
  hasMoreItems: boolean;
  loadingMoreItems: boolean;
  itemsError: Error | null;
  onMoreItems: () => void;
  hasMoreContent: boolean;
  loadingMoreContent: boolean;
  contentError: Error | null;
  onMoreContent: () => void;
  onRetryContent: () => void;
}) => (
  <div className="package-file-browser">
    <div className="file-tree compact-file-tree">
      {items.map((item) => (
        <button type="button" className={selected === item.path ? 'selected' : ''} key={item.path} onClick={() => onSelect(item.path)}>
          <FileCode2 size={15} /><span>{item.path}</span><small>{item.type} · {formatBytes(item.size)}{item.executable ? ' · executable' : ''}</small>
        </button>
      ))}
      <CursorLoadMore hasMore={hasMoreItems} loading={loadingMoreItems} error={itemsError} onLoad={onMoreItems} onRetry={onMoreItems} label="Load more files" />
    </div>
    {loading ? <div className="state compact-state">Loading file</div> : contentError ? <div className="state error" role="alert"><span>{contentError.message}</span><button className="secondary small" type="button" onClick={onRetryContent}>Retry</button></div> : selected ? (
      <div className="package-file-content">
        <div><strong>{content?.path ?? selected}</strong><small>{content?.encoding ?? '…'} · {formatBytes(content?.content_bytes)} / {formatBytes(content?.size)}{content?.executable ? ' · executable' : ''} · sha256 {content?.sha256.slice(0, 12) ?? '…'}</small></div>
        <pre className="code-block">{content?.content ?? ''}</pre>
        <CursorLoadMore hasMore={hasMoreContent} loading={loadingMoreContent} error={null} onLoad={onMoreContent} label="Load next file range" />
      </div>
    ) : <div className="state compact-state">Select a file</div>}
  </div>
);

export const SiteAiWorkspace = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();

  const domains = useInfiniteQuery({
    queryKey: ['domains'], queryFn: ({ pageParam }) => api.domains(pageParam),
    initialPageParam: null as string | null, getNextPageParam: cursorFromPage,
  });
  const packages = useInfiniteQuery({
    queryKey: ['site-ai', 'packages'], queryFn: ({ pageParam }) => api.siteAiPackages(pageParam),
    initialPageParam: null as string | null, getNextPageParam: cursorFromPage,
  });
  const jobs = useInfiniteQuery({
    queryKey: ['site-ai', 'jobs'], queryFn: ({ pageParam }) => api.siteAiJobs(pageParam),
    initialPageParam: null as string | null, getNextPageParam: cursorFromPage,
    refetchInterval: (query) => {
      const pages = query.state.data?.pages ?? [];
      return pages.some((page) => page.items?.some((job) => ACTIVE_WORK_STATES.has(job.state))) ? 2500 : false;
    },
  });

  const domainItems = useMemo(() => flattenCursorPages(domains.data, (row: DomainItem) => String(row.id)), [domains.data]);
  const packageItems = useMemo(() => flattenCursorPages(packages.data, (row: SiteAiPackageSummary) => String(row.id)), [packages.data]);
  const jobItems = useMemo(() => flattenCursorPages(jobs.data, (row: SiteAiJob) => String(row.job_id)), [jobs.data]);

  const [apexId, setApexId] = useState<number | null>(null);
  const [operation, setOperation] = useState<SiteAiStartOperation>('select');
  const [instruction, setInstruction] = useState('');
  const [selectedJobId, setSelectedJobId] = useState<number | null>(null);
  const [reviewInstruction, setReviewInstruction] = useState('');
  const [selectedCandidateFile, setSelectedCandidateFile] = useState<string | null>(null);
  const [selectedPackageId, setSelectedPackageId] = useState<number | null>(null);
  const [selectedPackageFile, setSelectedPackageFile] = useState<string | null>(null);

  useEffect(() => { if (apexId === null && domainItems.length) setApexId(domainItems[0].id); }, [apexId, domainItems]);
  useEffect(() => { if (selectedJobId === null && jobItems.length) setSelectedJobId(jobItems[0].job_id); }, [jobItems, selectedJobId]);
  useEffect(() => { if (selectedPackageId === null && packageItems.length) setSelectedPackageId(packageItems[0].id); }, [packageItems, selectedPackageId]);

  const selectedApex = domainItems.find((row) => row.id === apexId) ?? null;
  const currentPackageId = selectedApex?.site_ai_package_id ?? null;
  const currentPackageQuery = useQuery({
    queryKey: ['site-ai', 'packages', currentPackageId],
    queryFn: () => api.siteAiPackage(currentPackageId as number),
    enabled: currentPackageId !== null,
  });
  const currentPackage = currentPackageQuery.data?.id === currentPackageId
    ? currentPackageQuery.data
    : null;
  useEffect(() => {
    if (jobs.dataUpdatedAt === 0) return;
    const refreshRoutingState = [
      queryClient.invalidateQueries({ queryKey: ['domains'], exact: true }),
      queryClient.invalidateQueries({ queryKey: ['site-ai', 'packages'], exact: true }),
    ];
    if (currentPackageId !== null) {
      refreshRoutingState.push(queryClient.invalidateQueries({
        queryKey: ['site-ai', 'packages', currentPackageId],
        exact: true,
      }));
    }
    void Promise.all(refreshRoutingState);
  }, [currentPackageId, jobs.dataUpdatedAt, queryClient]);
  const routingCanceled = Boolean(
    selectedApex?.site_ai_package_waiting || currentPackage?.status === 'updating',
  );
  const packageStateUnknown = selectedApex !== null && currentPackage === null;
  const routingMessage = routingCanceled
    ? 'Routed requests are canceled while the apex is waiting or its current package is updating. Scheduler cursors still advance without recording an attempt.'
    : packageStateUnknown
      ? currentPackageQuery.isError
        ? 'The current package state is unavailable. New workflows remain disabled until it can be verified.'
        : 'Checking the current package state before enabling new workflows.'
      : 'Only the current active package handles requests. A pending package never runs before activation.';
  useEffect(() => {
    if (
      operation === 'repair'
      && (selectedApex?.site_ai_package_id === 0 || currentPackage?.status === 'updating')
    ) setOperation('select');
  }, [currentPackage?.status, operation, selectedApex?.site_ai_package_id]);

  const job = useQuery({
    queryKey: ['site-ai', 'jobs', selectedJobId], queryFn: () => api.siteAiJob(selectedJobId as number),
    enabled: selectedJobId !== null,
    refetchInterval: (query) => {
      const state = query.state.data?.state;
      return state !== undefined && ACTIVE_WORK_STATES.has(state) ? 2500 : false;
    },
  });
  const currentJob = (
    job.data?.job_id === selectedJobId ? job.data : undefined
  ) ?? jobItems.find((row) => row.job_id === selectedJobId) ?? null;
  const candidateDigest = currentJob?.candidate_digest ?? null;
  const jobDiff = useInfiniteQuery({
    queryKey: ['site-ai', 'jobs', selectedJobId, 'diff', candidateDigest],
    queryFn: ({ pageParam }) => api.siteAiJobDiff(selectedJobId as number, candidateDigest as string, pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.has_more && page.next_offset !== null ? page.next_offset : undefined,
    enabled: selectedJobId !== null && candidateDigest !== null,
  });
  const diffContent = useMemo(
    () => mergeSiteAiDiffPages(jobDiff.data?.pages, candidateDigest ?? ''),
    [candidateDigest, jobDiff.data],
  );
  const candidateFiles = useInfiniteQuery({
    queryKey: ['site-ai', 'jobs', selectedJobId, 'candidate', candidateDigest, 'files'],
    queryFn: ({ pageParam }) => api.siteAiCandidateFiles(selectedJobId as number, candidateDigest as string, pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.has_more && page.next_offset !== null ? page.next_offset : undefined,
    enabled: selectedJobId !== null && candidateDigest !== null,
  });
  const candidateFileList = useMemo(
    () => mergeSiteAiFileLists(candidateFiles.data?.pages, candidateDigest ?? undefined),
    [candidateDigest, candidateFiles.data],
  );
  const candidateFileItems = candidateFileList.value?.items ?? [];
  useEffect(() => {
    const items = candidateFileItems;
    if (items.length && !items.some((item) => item.path === selectedCandidateFile)) setSelectedCandidateFile(items[0].path);
    if (!items.length) setSelectedCandidateFile(null);
  }, [candidateFileItems, selectedCandidateFile]);
  const candidateFile = useInfiniteQuery({
    queryKey: ['site-ai', 'jobs', selectedJobId, 'candidate', candidateDigest, 'file', selectedCandidateFile],
    queryFn: ({ pageParam }) => api.siteAiCandidateFile(selectedJobId as number, candidateDigest as string, selectedCandidateFile as string, pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.has_more && page.next_offset !== null ? page.next_offset : undefined,
    enabled: selectedJobId !== null && candidateDigest !== null && selectedCandidateFile !== null,
  });
  const candidateFileContent = useMemo(
    () => mergeSiteAiFilePages(candidateFile.data?.pages, candidateDigest ?? undefined),
    [candidateDigest, candidateFile.data],
  );

  const packageFiles = useInfiniteQuery({
    queryKey: ['site-ai', 'packages', selectedPackageId, 'files'],
    queryFn: ({ pageParam }) => api.siteAiPackageFiles(selectedPackageId as number, pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.has_more && page.next_offset !== null ? page.next_offset : undefined,
    enabled: selectedPackageId !== null,
  });
  const packageFileList = useMemo(
    () => mergeSiteAiFileLists(packageFiles.data?.pages),
    [packageFiles.data],
  );
  const packageFileItems = packageFileList.value?.items ?? [];
  useEffect(() => {
    const items = packageFileItems;
    if (items.length && !items.some((item) => item.path === selectedPackageFile)) setSelectedPackageFile(items[0].path);
    if (!items.length) setSelectedPackageFile(null);
  }, [packageFileItems, selectedPackageFile]);
  const packageFile = useInfiniteQuery({
    queryKey: ['site-ai', 'packages', selectedPackageId, 'files', selectedPackageFile],
    queryFn: ({ pageParam }) => api.siteAiPackageFile(selectedPackageId as number, selectedPackageFile as string, pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.has_more && page.next_offset !== null ? page.next_offset : undefined,
    enabled: selectedPackageId !== null && selectedPackageFile !== null,
  });
  const packageFileContent = useMemo(
    () => mergeSiteAiFilePages(packageFile.data?.pages),
    [packageFile.data],
  );

  const refresh = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['site-ai'] }),
      queryClient.invalidateQueries({ queryKey: ['domains'] }),
    ]);
  };
  const startJob = useMutation({
    mutationFn: () => {
      if (!selectedApex) throw new Error('Select an apex');
      if (operation === 'repair' && selectedApex.site_ai_package_id === 0) {
        throw new Error('The default package must be repaired in the main project');
      }
      return api.siteAiStartJob({
        apex_domain_id: selectedApex.id,
        operation,
        ...(operation === 'repair' ? { target_package_id: selectedApex.site_ai_package_id } : {}),
        ...(instruction.trim() ? { instruction: instruction.trim() } : {}),
      });
    },
    onSuccess: (receipt) => {
      setSelectedJobId(receipt.job_id); setInstruction('');
      pushToast({ kind: 'success', title: `Workflow #${receipt.job_id} started` });
      void refresh();
    },
    onError: (error) => pushError('Unable to start Site-AI workflow', error),
  });
  const reviewJob = useMutation({
    mutationFn: ({ action }: { action: SiteAiReviewAction }) => {
      if (!currentJob) throw new Error('Select a job');
      if (action === 'modify' && !reviewInstruction.trim()) throw new Error('Modification instruction is required');
      const digest = currentJob.state === 'activation_failed' && action === 'modify' ? null : currentJob.candidate_digest ?? null;
      return api.siteAiReviewJob(currentJob.job_id, action, digest, currentJob.claim_epoch, action === 'modify' ? reviewInstruction.trim() : undefined);
    },
    onSuccess: (receipt, variables) => {
      setReviewInstruction('');
      setSelectedJobId(receipt.job_id);
      pushToast({ kind: 'success', title: `${REVIEW_RECEIPT_TITLES[variables.action]} for workflow #${receipt.job_id}` });
      void refresh();
    },
    onError: (error) => pushError('Review action failed', error),
  });
  const cancelJob = useMutation({
    mutationFn: () => {
      if (!currentJob) throw new Error('Select a job');
      return api.siteAiCancelJob(currentJob.job_id);
    },
    onSuccess: (receipt) => { pushToast({ kind: 'success', title: `Workflow #${receipt.job_id} is canceling` }); void refresh(); },
    onError: (error) => pushError('Cancel failed', error),
  });
  const deletePackage = useMutation({
    mutationFn: (packageId: number) => api.siteAiDeletePackage(packageId),
    onSuccess: (receipt) => { setSelectedJobId(receipt.job_id); pushToast({ kind: 'success', title: `Delete workflow #${receipt.job_id} started` }); void refresh(); },
    onError: (error) => pushError('Package delete failed', error),
  });

  const submitStart = (event: FormEvent) => { event.preventDefault(); if (!startJob.isPending) startJob.mutate(); };
  const allowed = new Set(currentJob?.allowed_actions ?? []);

  return (
    <div className="page-stack" aria-label="Site AI">
      <div className="two-column">
        <Panel title="Apex workflow" pill={routingCanceled ? 'Routing canceled' : packageStateUnknown ? 'Checking' : 'Ready'} pillTone={routingCanceled || packageStateUnknown ? 'warn' : 'ok'}>
          <QueryState loading={domains.isPending} error={!domainItems.length ? domains.error : null} empty={!domainItems.length} emptyLabel="No apex domains">
            <form className="inline-form compact-form" onSubmit={submitStart}>
              <label className="field grow"><span>Apex</span><select value={apexId ?? ''} onChange={(event) => setApexId(Number(event.target.value))}>{domainItems.map((row) => <option key={row.id} value={row.id}>{row.apex_hostname}</option>)}</select></label>
              <label className="field"><span>Workflow</span><select value={operation} onChange={(event) => setOperation(event.target.value as SiteAiStartOperation)}><option value="select">LLM decide: keep, reuse, or create</option><option value="repair" disabled={selectedApex?.site_ai_package_id === 0 || currentPackage?.status === 'updating'}>Repair current package</option></select></label>
              {operation === 'repair' ? <label className="field"><span>Target package</span><output>#{selectedApex?.site_ai_package_id}</output></label> : null}
              <label className="field grow"><span>Instruction</span><input value={instruction} onChange={(event) => setInstruction(event.target.value)} placeholder="Optional generation context" /></label>
              <button type="submit" disabled={startJob.isPending || routingCanceled || packageStateUnknown}>{startJob.isPending ? 'Starting' : 'Start'}</button>
            </form>
            {selectedApex ? <><dl className="kv-grid site-ai-binding"><dt>Current</dt><dd>package #{selectedApex.site_ai_package_id}{currentPackage ? ` · ${currentPackage.status}` : ''}</dd><dt>Pending</dt><dd>{selectedApex.pending_site_ai_package_id === null ? 'none' : `package #${selectedApex.pending_site_ai_package_id}`}</dd><dt>Waiting</dt><dd>{selectedApex.site_ai_package_waiting ? 'yes' : 'no'}</dd></dl><div className="notice">{routingMessage}</div></> : null}
            <CursorLoadMore hasMore={domains.hasNextPage} loading={domains.isFetchingNextPage} error={cursorLoadError(domains)} onLoad={() => void domains.fetchNextPage()} onRetry={() => void domains.fetchNextPage()} label="More apex domains" />
          </QueryState>
        </Panel>

        <Panel title="Unfinished jobs" pill={`${jobItems.length}`} pillTone={jobs.isError ? 'bad' : null}>
          <QueryState loading={jobs.isPending} error={!jobItems.length ? jobs.error : null} empty={!jobItems.length} emptyLabel="No unfinished Site-AI work">
            <div className="data-list dense">{jobItems.map((row) => <button type="button" className={`data-row button-row-item ${row.job_id === selectedJobId ? 'selected' : ''}`} key={row.job_id} onClick={() => setSelectedJobId(row.job_id)}><div><strong>#{row.job_id} · {row.operation}</strong><small>apex {row.apex_domain_id ?? 'n/a'} · package {row.target_package_id ?? 'undecided'} · {formatUnix(row.updated_at)}</small></div><span className={`pill ${statusTone(row.state)}`}>{humanizeStatus(row.state)}</span></button>)}</div>
            <CursorLoadMore hasMore={jobs.hasNextPage} loading={jobs.isFetchingNextPage} error={cursorLoadError(jobs)} onLoad={() => void jobs.fetchNextPage()} onRetry={() => void jobs.fetchNextPage()} label="More jobs" />
          </QueryState>
        </Panel>
      </div>

      <Panel title={currentJob ? `Workflow #${currentJob.job_id}` : 'Human review'} pill={currentJob ? humanizeStatus(currentJob.state) : 'No selection'} pillTone={statusTone(currentJob?.state)}>
        {!currentJob ? <div className="state">Select an unfinished job</div> : <QueryState loading={job.isPending} error={!job.data ? job.error : null} staleError={job.data ? job.error : null} onRetry={() => void job.refetch()}>
          <dl className="kv-grid"><dt>Operation</dt><dd>{currentJob.operation}</dd><dt>Apex</dt><dd>{currentJob.apex_domain_id ?? 'package-wide'}</dd><dt>Target</dt><dd>{currentJob.target_package_id ?? 'not selected'}</dd><dt>Digest</dt><dd><code>{currentJob.candidate_digest ?? 'not validated'}</code></dd><dt>Latest instruction</dt><dd>{currentJob.review_instruction ?? 'none'}</dd></dl>
          {currentJob.review ? <dl className="kv-grid"><dt>Reviewed proof</dt><dd><code>{currentJob.review.candidate_digest}</code> · epoch {currentJob.review.reviewed_epoch} · {currentJob.review.matches_candidate ? 'bound to candidate' : 'superseded'}</dd></dl> : null}
          <Detail title="Effective validation limits (frozen)" value={currentJob.review?.effective_limits.validation} />
          <Detail title="Effective runtime limits (frozen)" value={currentJob.review?.effective_limits.runtime} />
          {currentJob.candidate_digest ? <details className="detail-section" open><summary>Candidate diff</summary><QueryState loading={jobDiff.isPending} error={diffContent.error ?? (!jobDiff.data ? jobDiff.error : null)} onRetry={() => void jobDiff.refetch()}><div className="package-file-heading"><span>{formatBytes(diffContent.value?.content_bytes)} / {formatBytes(diffContent.value?.total_bytes)} · sha256 {diffContent.value?.sha256.slice(0, 12) ?? '…'}</span></div><pre className="diff-block">{diffContent.value?.content ?? ''}</pre><CursorLoadMore hasMore={jobDiff.hasNextPage} loading={jobDiff.isFetchingNextPage} error={cursorLoadError(jobDiff)} onLoad={() => void jobDiff.fetchNextPage()} onRetry={() => void jobDiff.fetchNextPage()} label="Load next diff range" /></QueryState></details> : null}
          {currentJob.candidate_digest ? <QueryState loading={candidateFiles.isPending} error={candidateFileList.error ?? (!candidateFiles.data ? candidateFiles.error : null)} empty={candidateFileList.value?.total === 0} emptyLabel="Candidate has no files" onRetry={() => void candidateFiles.refetch()}><div className="package-file-heading"><h3>Candidate files</h3><span>{candidateFileList.value?.loaded ?? 0} / {candidateFileList.value?.total ?? 0} · tree {candidateFileList.value?.treeDigest.slice(0, 12) ?? '…'}</span></div><FileBrowser items={candidateFileItems} selected={selectedCandidateFile} onSelect={setSelectedCandidateFile} content={candidateFileContent.value} loading={candidateFile.isPending} hasMoreItems={candidateFiles.hasNextPage} loadingMoreItems={candidateFiles.isFetchingNextPage} itemsError={cursorLoadError(candidateFiles)} onMoreItems={() => void candidateFiles.fetchNextPage()} hasMoreContent={candidateFile.hasNextPage} loadingMoreContent={candidateFile.isFetchingNextPage} contentError={candidateFileContent.error ?? candidateFile.error} onMoreContent={() => void candidateFile.fetchNextPage()} onRetryContent={() => void candidateFile.refetch()} /></QueryState> : null}
          <div className="site-ai-review-actions">
            {allowed.has('modify') ? <label className="field grow"><span>Modification instruction</span><input value={reviewInstruction} onChange={(event) => setReviewInstruction(event.target.value)} /></label> : null}
            {allowed.has('modify') ? <button type="button" disabled={reviewJob.isPending || !reviewInstruction.trim()} onClick={() => reviewJob.mutate({ action: 'modify' })}>Request changes</button> : null}
            {allowed.has('reject') ? <button className="secondary" type="button" disabled={reviewJob.isPending} onClick={() => window.confirm('Reject this candidate?') && reviewJob.mutate({ action: 'reject' })}>Reject</button> : null}
            {allowed.has('accept') ? <button type="button" disabled={reviewJob.isPending || !isCompleteSiteAiDiff(diffContent.value) || Boolean(diffContent.error || jobDiff.error)} onClick={() => window.confirm('Accept this candidate and begin publication?') && reviewJob.mutate({ action: 'accept' })}>Accept</button> : null}
            {allowed.has('cancel') ? <button className="secondary" type="button" disabled={cancelJob.isPending} onClick={() => cancelJob.mutate()}>Cancel</button> : null}
          </div>
        </QueryState>}
      </Panel>

      <Panel title="Package registry" pill={`${packageItems.length}`} pillTone={packages.isError ? 'bad' : null}>
        <QueryState loading={packages.isPending} error={!packageItems.length ? packages.error : null} empty={!packageItems.length} emptyLabel="No packages">
          <div className="site-ai-package-layout">
            <div className="data-list dense">{packageItems.map((row) => <button type="button" className={`data-row button-row-item ${row.id === selectedPackageId ? 'selected' : ''}`} key={row.id} onClick={() => setSelectedPackageId(row.id)}><div><strong>package #{row.id}{row.id === 0 ? ' · default' : ''}</strong><small>{row.current_binding_count} current · {row.pending_binding_count} pending · {formatUnix(row.updated_at)}</small></div><span className={`pill ${statusTone(row.status)}`}>{row.status}</span></button>)}</div>
            <div>
              <QueryState loading={packageFiles.isPending} error={packageFileList.error ?? (!packageFiles.data ? packageFiles.error : null)} empty={packageFileList.value?.total === 0} emptyLabel="No package files" onRetry={() => void packageFiles.refetch()}><div className="package-file-heading"><span>{packageFileList.value?.loaded ?? 0} / {packageFileList.value?.total ?? 0} · tree {packageFileList.value?.treeDigest.slice(0, 12) ?? '…'}</span></div><FileBrowser items={packageFileItems} selected={selectedPackageFile} onSelect={setSelectedPackageFile} content={packageFileContent.value} loading={packageFile.isPending} hasMoreItems={packageFiles.hasNextPage} loadingMoreItems={packageFiles.isFetchingNextPage} itemsError={cursorLoadError(packageFiles)} onMoreItems={() => void packageFiles.fetchNextPage()} hasMoreContent={packageFile.hasNextPage} loadingMoreContent={packageFile.isFetchingNextPage} contentError={packageFileContent.error ?? packageFile.error} onMoreContent={() => void packageFile.fetchNextPage()} onRetryContent={() => void packageFile.refetch()} /></QueryState>
              {selectedPackageId !== null && selectedPackageId !== 0 ? <button className="secondary site-ai-delete" type="button" disabled={deletePackage.isPending} onClick={() => window.confirm(`Delete package #${selectedPackageId} and route its apexes to package 0?`) && deletePackage.mutate(selectedPackageId)}>Delete package</button> : null}
            </div>
          </div>
          <CursorLoadMore hasMore={packages.hasNextPage} loading={packages.isFetchingNextPage} error={cursorLoadError(packages)} onLoad={() => void packages.fetchNextPage()} onRetry={() => void packages.fetchNextPage()} label="More packages" />
        </QueryState>
      </Panel>
    </div>
  );
};
