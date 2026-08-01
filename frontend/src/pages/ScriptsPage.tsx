import { useEffect, useMemo, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Bot, Check, FileCode2, GitCompare, RotateCcw, Save, X } from 'lucide-react';
import { api } from '../api/client';
import type { FileItem, LlmJob, LlmJobsPayload } from '../api/types';
import { CursorLoadMore, JsonBlock, PageSection, QueryState, StatusBadge, formatUnix, toneFor } from '../components/Console';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '../lib/pagination';
import { useToast } from '../lib/toast';
import { SiteAiWorkspace } from '../panels/SiteAiWorkspace';

type JobTab = 'overview' | 'diff' | 'candidate';

export const ScriptsPage = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [target, setTarget] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [baseDigest, setBaseDigest] = useState('');
  const [dirty, setDirty] = useState(false);
  const [instruction, setInstruction] = useState('');
  const [diffText, setDiffText] = useState('');
  const [compareGenerated, setCompareGenerated] = useState('');
  const [selectedJobId, setSelectedJobId] = useState<number | null>(null);
  const [jobTab, setJobTab] = useState<JobTab>('overview');

  const files = useQuery({ queryKey: ['files'], queryFn: api.files });
  const file = useQuery({ queryKey: ['files', 'content', target], queryFn: () => api.fileContent(target as string), enabled: target !== null });
  const generatedFiles = useMemo(() => (files.data?.items ?? []).filter((item) => item.kind === 'generated'), [files.data]);
  const selectedGeneratedName = file.data?.kind === 'generated' && !file.data.path.includes('/') ? file.data.path : null;
  const generatedPreview = useQuery({
    queryKey: ['files', 'generated-preview', selectedGeneratedName],
    queryFn: () => api.generatedScriptPreview(selectedGeneratedName as string),
    enabled: selectedGeneratedName !== null,
  });
  const generatedDiff = useQuery({
    queryKey: ['files', 'generated-diff', selectedGeneratedName, compareGenerated],
    queryFn: () => api.generatedScriptDiff(selectedGeneratedName as string, compareGenerated),
    enabled: selectedGeneratedName !== null && Boolean(compareGenerated) && compareGenerated !== selectedGeneratedName,
  });
  const jobs = useInfiniteQuery({
    queryKey: ['llm-jobs'],
    queryFn: ({ pageParam }) => api.llmJobs(pageParam),
    initialPageParam: null as number | null,
    getNextPageParam: cursorFromPage,
    refetchInterval: (query) => {
      const data = query.state.data as { pages?: LlmJobsPayload[] } | undefined;
      return data?.pages?.some((page) => page.items?.some((job) => job.status === 'queued' || job.status === 'running')) ? 4000 : false;
    },
  });
  const jobItems = useMemo(() => flattenCursorPages(jobs.data, (job: LlmJob) => String(job.id)), [jobs.data]);
  const selectedJob = jobItems.find((job) => job.id === selectedJobId) ?? null;
  const jobArtifact = useQuery({
    queryKey: ['llm-jobs', selectedJobId, 'artifact', jobTab],
    queryFn: () => api.llmJobArtifact(selectedJobId as number, jobTab as 'diff' | 'candidate'),
    enabled: selectedJob?.status === 'completed' && jobTab !== 'overview',
  });

  useEffect(() => {
    const first = files.data?.items?.[0];
    if (target === null && first) setTarget(first.target);
  }, [files.data, target]);
  useEffect(() => {
    if (file.data && !dirty) {
      setDraft(file.data.content);
      setBaseDigest(file.data.sha256);
    }
  }, [dirty, file.data]);
  useEffect(() => {
    if (!selectedGeneratedName) {
      setCompareGenerated('');
      return;
    }
    const candidate = generatedFiles.find((item) => item.path !== selectedGeneratedName);
    setCompareGenerated(candidate?.path ?? '');
  }, [generatedFiles, selectedGeneratedName]);
  useEffect(() => {
    if (selectedJobId === null && jobItems.length) setSelectedJobId(jobItems[0].id);
  }, [jobItems, selectedJobId]);

  const grouped = useMemo(() => {
    const map = new Map<string, FileItem[]>();
    for (const item of files.data?.items ?? []) map.set(item.kind, [...(map.get(item.kind) ?? []), item]);
    return map;
  }, [files.data]);

  const save = useMutation({
    mutationFn: () => api.fileSave(target as string, draft, baseDigest),
    onSuccess: (saved) => {
      queryClient.setQueryData(['files', 'content', target], saved);
      setDirty(false); setDraft(saved.content); setBaseDigest(saved.sha256); setDiffText('');
      pushToast({ kind: 'success', title: 'File saved' });
      void queryClient.invalidateQueries({ queryKey: ['files'] });
    },
    onError: (error) => pushError('Save failed', error),
  });
  const previewDiff = useMutation({
    mutationFn: () => api.fileDiff(target as string, draft),
    onSuccess: (result) => setDiffText(String(result.unified_diff || 'No changes')),
    onError: (error) => pushError('Diff failed', error),
  });
  const submitLlm = useMutation({
    mutationFn: () => {
      if (!instruction.trim()) throw new Error('Instruction is required');
      if (dirty) throw new Error('Save or discard manual changes before creating an LLM draft');
      return api.llmSubmit(target as string, instruction.trim());
    },
    onSuccess: (job) => {
      setInstruction(''); setSelectedJobId(job.id); setJobTab('overview');
      pushToast({ kind: 'success', title: `LLM job #${job.id} queued` });
      void queryClient.invalidateQueries({ queryKey: ['llm-jobs'] });
    },
    onError: (error) => pushError('LLM job submission failed', error),
  });
  const jobAction = useMutation({
    mutationFn: ({ job, action, note }: { job: LlmJob; action: 'apply' | 'reject' | 'retry' | 'cancel'; note?: string }) => ({
      apply: api.llmApply,
      reject: (id: number) => api.llmReject(id, note),
      retry: api.llmRetry,
      cancel: api.llmCancel,
    })[action](job.id),
    onSuccess: (updated) => {
      setSelectedJobId(updated.id); setJobTab('overview');
      pushToast({ kind: 'success', title: `LLM job #${updated.id} updated` });
      void queryClient.invalidateQueries({ queryKey: ['llm-jobs'] });
      void queryClient.invalidateQueries({ queryKey: ['files'] });
    },
    onError: (error) => pushError('LLM job action failed', error),
  });

  const selectFile = (next: string) => {
    if (next === target) return;
    if (dirty && !window.confirm('Discard unsaved changes and open another file?')) return;
    setTarget(next); setDirty(false); setDiffText(''); setBaseDigest(''); setCompareGenerated('');
  };
  const selectJob = (job: LlmJob) => { setSelectedJobId(job.id); setJobTab('overview'); };
  const runJobAction = (job: LlmJob, action: 'apply' | 'reject' | 'retry' | 'cancel') => {
    if (action === 'apply' && !window.confirm(`Apply LLM draft #${job.id} to ${job.result?.target ?? 'the target file'}?`)) return;
    const note = action === 'reject' ? window.prompt('Rejection note (optional)', '') : undefined;
    if (action === 'reject' && note === null) return;
    jobAction.mutate({ job, action, note: note ?? undefined });
  };
  const lifecycle = (job: LlmJob) => job.result?.lifecycle ?? {};
  const decision = selectedJob ? lifecycle(selectedJob).decision : null;

  return (
    <div className="page-stack">
      <div className="scripts-layout">
        <PageSection title="Files">
          <QueryState loading={files.isPending} error={!files.data ? files.error : null} staleError={files.data ? files.error : null} empty={!files.data?.items?.length} emptyLabel="No controlled files were found" refreshing={files.isFetching && !files.isPending} onRetry={() => void files.refetch()}>
            <div className="file-tree">
              {(files.data?.categories ?? []).map((category) => grouped.get(category.kind)?.length ? <div key={category.kind}><h3>{category.label}</h3>{grouped.get(category.kind)?.map((item) => <button type="button" className={target === item.target ? 'selected' : ''} key={item.target} onClick={() => selectFile(item.target)}><FileCode2 size={15} /><span>{item.path}</span>{item.editable ? null : <small>read-only</small>}</button>)}</div> : null)}
            </div>
          </QueryState>
        </PageSection>

        <PageSection title={file.data?.path ?? 'Editor'} actions={file.data ? <StatusBadge tone={dirty ? 'warn' : 'ok'}>{dirty ? 'Modified' : 'Saved'}</StatusBadge> : undefined}>
          {!target ? <div className="state">Select a file</div> : <QueryState loading={file.isPending} error={!file.data ? file.error : null} staleError={file.data ? file.error : null} refreshing={file.isFetching && !file.isPending} onRetry={() => void file.refetch()}>
            {file.data?.legacy_not_agent_knowledge ? <div className="notice">Legacy review asset · excluded from agent knowledge</div> : null}
            {file.data ? <div className="file-digest"><span>SHA-256</span><code>{baseDigest || file.data.sha256}</code></div> : null}
            <textarea className="code-editor" aria-label="File content" value={draft} readOnly={!file.data?.editable} spellCheck={false} onChange={(event) => { setDraft(event.target.value); setDirty(true); }} />
            <div className="editor-actions">
              <button type="button" disabled={!dirty || save.isPending || !file.data?.editable || !baseDigest} onClick={() => save.mutate()}><Save size={17} />{save.isPending ? 'Saving' : 'Save'}</button>
              <button className="secondary" type="button" disabled={!dirty || save.isPending} onClick={() => { setDraft(file.data?.content ?? ''); setDirty(false); setDiffText(''); setBaseDigest(file.data?.sha256 ?? ''); }}><RotateCcw size={17} />Discard</button>
              <button className="secondary" type="button" disabled={!dirty || previewDiff.isPending} onClick={() => previewDiff.mutate()}><GitCompare size={17} />{previewDiff.isPending ? 'Comparing' : 'Diff'}</button>
            </div>
            {diffText ? <pre className="diff-block">{diffText}</pre> : null}
            {selectedGeneratedName ? <div className="generated-review">
              <div className="notice"><span>Server preview</span><strong>{generatedPreview.data?.review_summary?.read_only === false ? 'Editable' : 'Read-only'} · SHA-256 {generatedPreview.data?.sha256?.slice(0, 12) ?? 'loading'}</strong></div>
              {generatedFiles.length > 1 ? <label className="field"><span>Compare against generated version</span><select value={compareGenerated} onChange={(event) => setCompareGenerated(event.target.value)}>{generatedFiles.filter((item) => item.path !== selectedGeneratedName).map((item) => <option key={item.target} value={item.path}>{item.path}</option>)}</select></label> : <div className="state compact-state">No other generated script is available for comparison</div>}
              {compareGenerated ? <QueryState loading={generatedDiff.isPending} error={!generatedDiff.data ? generatedDiff.error : null} staleError={generatedDiff.data ? generatedDiff.error : null} empty={Boolean(generatedDiff.data?.same_source)} emptyLabel="Generated scripts have identical source" refreshing={generatedDiff.isFetching && !generatedDiff.isPending} onRetry={() => void generatedDiff.refetch()}><pre className="diff-block">{generatedDiff.data?.unified_diff ?? ''}</pre></QueryState> : null}
            </div> : null}
            {file.data?.llm_editable ? <div className="llm-compose"><label className="field"><span>LLM instruction</span><textarea rows={3} value={instruction} onChange={(event) => setInstruction(event.target.value)} /></label><button type="button" disabled={submitLlm.isPending || dirty || !instruction.trim()} onClick={() => submitLlm.mutate()}><Bot size={17} />{submitLlm.isPending ? 'Queueing' : 'Create draft'}</button></div> : null}
          </QueryState>}
        </PageSection>
      </div>

      <div className="two-column">
        <PageSection title="LLM Jobs">
          <QueryState loading={jobs.isPending} error={!jobItems.length ? jobs.error : null} staleError={jobItems.length && !jobs.isFetchNextPageError ? jobs.error : null} empty={!jobItems.length} emptyLabel="No LLM drafts have been requested" refreshing={jobs.isFetching && !jobs.isPending && !jobs.isFetchingNextPage} onRetry={() => void jobs.refetch()}>
            <div className="data-list dense">{jobItems.map((job) => {
              const jobDecision = lifecycle(job).decision;
              const busy = jobAction.isPending && jobAction.variables?.job.id === job.id;
              return <div className={`data-row clickable ${selectedJobId === job.id ? 'selected' : ''}`} key={job.id} onClick={() => selectJob(job)}><div><strong>#{job.id} · {String(job.result?.target ?? job.kind)}</strong><small>{formatUnix(job.created_at)} · {job.instruction || 'No instruction'}{job.error ? ` · ${job.error}` : ''}</small></div><div className="row-tools"><StatusBadge tone={toneFor(jobDecision ?? job.status)}>{String(jobDecision ?? job.status)}</StatusBadge>{job.status === 'queued' ? <button className="icon-button secondary" disabled={busy} type="button" title="Cancel job" aria-label={`Cancel job ${job.id}`} onClick={(event) => { event.stopPropagation(); runJobAction(job, 'cancel'); }}><X size={16} /></button> : null}{job.status === 'failed' ? <button className="icon-button secondary" disabled={busy} type="button" title="Retry job" aria-label={`Retry job ${job.id}`} onClick={(event) => { event.stopPropagation(); runJobAction(job, 'retry'); }}><RotateCcw size={16} /></button> : null}{job.status === 'completed' && !jobDecision ? <><button className="icon-button secondary" disabled={busy} type="button" title="Apply draft" aria-label={`Apply job ${job.id}`} onClick={(event) => { event.stopPropagation(); runJobAction(job, 'apply'); }}><Check size={16} /></button><button className="icon-button secondary" disabled={busy} type="button" title="Reject draft" aria-label={`Reject job ${job.id}`} onClick={(event) => { event.stopPropagation(); runJobAction(job, 'reject'); }}><X size={16} /></button></> : null}</div></div>;
            })}</div>
            <CursorLoadMore hasMore={jobs.hasNextPage} loading={jobs.isFetchingNextPage} error={cursorLoadError(jobs)} onLoad={() => void jobs.fetchNextPage()} onRetry={() => void jobs.fetchNextPage()} label="Older jobs" />
          </QueryState>
        </PageSection>

        <PageSection title={selectedJob ? `Draft #${selectedJob.id}` : 'Draft Review'} actions={selectedJob ? <StatusBadge tone={toneFor(decision ?? selectedJob.status)}>{String(decision ?? selectedJob.status)}</StatusBadge> : undefined}>
          {!selectedJob ? <div className="state">Select an LLM job</div> : <>
            <div className="tabs" role="tablist">{(['overview', 'diff', 'candidate'] as JobTab[]).map((tab) => <button type="button" role="tab" aria-selected={jobTab === tab} className={jobTab === tab ? 'active' : ''} key={tab} disabled={tab !== 'overview' && selectedJob.status !== 'completed'} onClick={() => setJobTab(tab)}>{tab[0].toUpperCase() + tab.slice(1)}</button>)}</div>
            {jobTab === 'overview' ? <div className="job-evidence"><dl className="kv-grid"><dt>Target</dt><dd>{String(selectedJob.result?.target ?? 'Unknown')}</dd><dt>Base digest</dt><dd><code>{String(selectedJob.result?.base_digest ?? 'Not recorded')}</code></dd><dt>Candidate digest</dt><dd><code>{String(selectedJob.result?.candidate_digest ?? 'Not available')}</code></dd><dt>Started</dt><dd>{formatUnix(selectedJob.started_at)}</dd><dt>Finished</dt><dd>{formatUnix(selectedJob.finished_at)}</dd></dl><details className="detail-section" open><summary>Validation</summary><JsonBlock value={selectedJob.result?.validation ?? { status: selectedJob.status === 'completed' ? 'not-recorded' : 'pending' }} /></details><details className="detail-section" open><summary>Trial</summary><JsonBlock value={selectedJob.result?.trial ?? { status: selectedJob.status === 'completed' ? 'not-recorded' : 'pending' }} /></details><details className="detail-section"><summary>Lifecycle</summary><JsonBlock value={lifecycle(selectedJob)} /></details><details className="detail-section"><summary>Diff summary</summary><JsonBlock value={selectedJob.result?.diff_summary ?? {}} /></details></div> : <QueryState loading={jobArtifact.isPending} error={!jobArtifact.data ? jobArtifact.error : null} staleError={jobArtifact.data ? jobArtifact.error : null} empty={!jobArtifact.data?.content} emptyLabel={`No ${jobTab} artifact is available`} refreshing={jobArtifact.isFetching && !jobArtifact.isPending} onRetry={() => void jobArtifact.refetch()}><pre className={`diff-block tall ${jobTab === 'candidate' ? 'candidate-block' : ''}`}>{jobArtifact.data?.content ?? ''}</pre></QueryState>}
          </>}
        </PageSection>
      </div>

      <PageSection title="Site-AI Governance"><SiteAiWorkspace /></PageSection>
    </div>
  );
};
