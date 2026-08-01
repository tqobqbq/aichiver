import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FileCode2 } from 'lucide-react';
import { api } from '../api/client';
import type { SiteAiPackageSummary } from '../api/types';
import { CursorLoadMore, QueryState, formatBytes } from '../components/Console';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '../lib/pagination';
import { List, Panel } from '../components/Panel';
import { humanizeStatus, statusTone } from '../lib/status';
import { useToast } from '../lib/toast';

const COMMANDS = [
  { value: 'instruction', label: 'Freeze with instruction' },
  { value: 'rewrite', label: 'Rewrite frozen package' },
  { value: 'approve', label: 'Approve candidate' },
  { value: 'reject', label: 'Reject candidate' },
  { value: 'production_continue', label: 'Production continue' },
  { value: 'production_freeze', label: 'Production freeze' },
] as const;

type CommandValue = (typeof COMMANDS)[number]['value'];

const DetailSection = ({ title, value }: { title: string; value: unknown }) => {
  if (value === null || value === undefined) return null;
  if (typeof value === 'object' && Object.keys(value as object).length === 0) return null;
  return <details className="detail-section"><summary>{title}</summary><pre>{JSON.stringify(value, null, 2)}</pre></details>;
};

export const SiteAiWorkspace = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const packages = useInfiniteQuery({
    queryKey: ['site-ai', 'packages'],
    queryFn: ({ pageParam }) => api.siteAiPackages(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
  });
  const packageItems = useMemo(
    () => flattenCursorPages(packages.data, (item: SiteAiPackageSummary) => String(item.id)),
    [packages.data],
  );
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const [apexInput, setApexInput] = useState('');
  const [command, setCommand] = useState<CommandValue>('instruction');
  const [commandText, setCommandText] = useState('');

  useEffect(() => {
    if (packageItems.length && (selectedId === null || !packageItems.some((row) => row.id === selectedId))) setSelectedId(packageItems[0].id);
  }, [packageItems, selectedId]);
  useEffect(() => setSelectedFile(null), [selectedId]);

  const review = useQuery({
    queryKey: ['site-ai', 'review', selectedId],
    queryFn: () => api.siteAiReview(selectedId as number),
    enabled: selectedId !== null,
  });
  const packageFiles = useQuery({
    queryKey: ['site-ai', 'files', selectedId],
    queryFn: () => api.siteAiPackageFiles(selectedId as number),
    enabled: selectedId !== null,
  });
  useEffect(() => {
    const items = packageFiles.data?.items ?? [];
    if (items.length && (selectedFile === null || !items.some((item) => item.path === selectedFile))) setSelectedFile(items[0].path);
  }, [packageFiles.data, selectedFile]);
  const packageFile = useQuery({
    queryKey: ['site-ai', 'files', selectedId, selectedFile],
    queryFn: () => api.siteAiPackageFile(selectedId as number, selectedFile as string),
    enabled: selectedId !== null && selectedFile !== null,
  });

  const refresh = async (nextId?: number | null) => {
    if (nextId !== undefined && nextId !== null) setSelectedId(nextId);
    await queryClient.invalidateQueries({ queryKey: ['site-ai'] });
  };
  const generate = useMutation({
    mutationFn: async () => {
      const apex = apexInput.trim();
      if (!apex) throw new Error('Enter an apex hostname');
      return api.siteAiGenerate(apex);
    },
    onSuccess: (result) => {
      pushToast({ kind: 'success', title: `Generation requested${result.site_package_id ? ` (#${result.site_package_id})` : ''}` });
      void refresh(result.site_package_id ?? null);
    },
    onError: (error) => pushError('Site AI generation failed', error),
  });
  const runCommand = useMutation({
    mutationFn: async (targetId: number) => {
      const note = commandText;
      if (command === 'instruction') return api.siteAiInstruction(targetId, note || 'rewrite script');
      if (command === 'rewrite') {
        const result = await api.siteAiRewrite(targetId, note);
        return { site_package_id: result.site_package_id ?? targetId };
      }
      if (command === 'approve') return api.siteAiApprove(targetId, note);
      if (command === 'reject') return api.siteAiReject(targetId, note);
      return api.siteAiProductionReview(targetId, command === 'production_continue' ? 'continue' : 'freeze_and_rewrite', note);
    },
    onSuccess: (result, targetId) => {
      const nextId = result && typeof result === 'object' && 'site_package_id' in result
        ? ((result as { site_package_id?: number }).site_package_id ?? null)
        : null;
      setCommandText('');
      pushToast({ kind: 'success', title: `Command applied: ${command.replaceAll('_', ' ')} (#${nextId ?? targetId})` });
      void refresh(nextId ?? targetId);
    },
    onError: (error) => pushError('Site AI command failed', error),
  });

  const submitGenerate = (event: FormEvent) => { event.preventDefault(); if (!generate.isPending) generate.mutate(); };
  const submitCommand = (event: FormEvent) => {
    event.preventDefault();
    const targetId = review.data?.package?.id ?? null;
    if (targetId === null || targetId !== selectedId) {
      pushError('Site AI command not sent', new Error('Wait for the selected package dossier to load'));
      return;
    }
    runCommand.mutate(targetId);
  };

  const reviewData = review.data;
  const pkg = reviewData?.package;
  const refusal = reviewData?.refusal;
  const statusPill = selectedId === null
    ? 'No package'
    : review.isPending
      ? 'Loading'
      : runCommand.isPending
        ? 'Working'
        : `${humanizeStatus(pkg?.status)} #${pkg?.id ?? selectedId}`;

  return (
    <section className="workspace site-ai-workspace" aria-label="Site AI">
      <Panel title="Site AI Review" pill={generate.isPending ? 'Generating' : `${packageItems.length} packages`} pillTone={packages.isError ? 'bad' : null}>
        <form className="inline-form compact-form" onSubmit={submitGenerate}>
          <label className="field"><span>Apex</span><input type="text" placeholder="example.com" value={apexInput} onChange={(event) => setApexInput(event.target.value)} /></label>
          <button type="submit" disabled={generate.isPending}>{generate.isPending ? 'Generating' : 'Generate'}</button>
        </form>
        <QueryState loading={packages.isPending} error={!packageItems.length ? packages.error : null} staleError={packageItems.length && !packages.isFetchNextPageError ? packages.error : null} empty={!packageItems.length} emptyLabel="No Site AI packages" refreshing={packages.isFetching && !packages.isPending && !packages.isFetchingNextPage} onRetry={() => void packages.refetch()}>
          <List items={packageItems} emptyLabel="No Site AI packages" className="rich-list" renderItem={(row) => (
            <li key={row.id}>
              <span className="primary">{row.apex_hostname ?? 'apex'} #{row.id}</span>
              <span className="row-actions"><span className={`pill ${statusTone(row.status)}`}>{humanizeStatus(row.status)}</span><button type="button" className="small secondary" aria-pressed={row.id === selectedId} onClick={() => setSelectedId(row.id)}>Review</button></span>
              <small className="snippet">{row.consecutive_successes ?? 0}/10 trial / {row.production_success_count ?? 0} production</small>
            </li>
          )} />
          <CursorLoadMore hasMore={packages.hasNextPage} loading={packages.isFetchingNextPage} error={cursorLoadError(packages)} onLoad={() => void packages.fetchNextPage()} onRetry={() => void packages.fetchNextPage()} label="Older packages" />
        </QueryState>
      </Panel>

      <Panel title="Package Controls" pill={statusPill} pillTone={statusTone(pkg?.status)}>
        {selectedId === null ? <p className="detail">Select a package.</p> : <QueryState loading={review.isPending} error={!review.data ? review.error : null} staleError={review.data ? review.error : null} refreshing={review.isFetching && !review.isPending} onRetry={() => void review.refetch()}>
          <div className="site-ai-detail">
            {refusal ? <div className="refusal" role="alert">REFUSED / {refusal.reason ?? 'no reason'} / {refusal.recommended_action ?? 'keep_default_capture'}</div> : null}
            {reviewData ? <>
              <dl className="kv-grid"><dt>Apex</dt><dd>{pkg?.apex_hostname ?? 'unknown'}</dd><dt>Status</dt><dd>{humanizeStatus(pkg?.status)}</dd><dt>Trial successes</dt><dd>{pkg?.consecutive_successes ?? 0}/10</dd><dt>Production successes</dt><dd>{pkg?.production_success_count ?? 0}</dd></dl>
              <iframe title="Site AI render preview" sandbox="" srcDoc={reviewData.render_preview?.html ?? '<main><p>No preview</p></main>'} />
              <DetailSection title="Package record" value={pkg} />
              <DetailSection title="Trial" value={reviewData.trial} />
              <DetailSection title="Script behavior" value={reviewData.script_behavior_summary} />
              <DetailSection title="Git" value={reviewData.git} />
              <DetailSection title="Change plan" value={reviewData.change_plan} />
              <DetailSection title="Failure summary" value={reviewData.failure_summary} />
              <DetailSection title="Records" value={reviewData.records} />
            </> : null}
          </div>
          <form className="inline-form site-ai-command-form" onSubmit={submitCommand}>
            <label className="field"><span>Command</span><select value={command} onChange={(event) => setCommand(event.target.value as CommandValue)}>{COMMANDS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select></label>
            <label className="field"><span>Text</span><input type="text" placeholder="Review note or rewrite instruction" value={commandText} onChange={(event) => setCommandText(event.target.value)} /></label>
            <button type="submit" disabled={runCommand.isPending || selectedId === null}>{runCommand.isPending ? 'Submitting' : 'Submit'}</button>
          </form>
        </QueryState>}

        <div className="package-file-heading"><h3>Package Files</h3><span>Read-only</span></div>
        <QueryState loading={packageFiles.isPending && selectedId !== null} error={!packageFiles.data ? packageFiles.error : null} staleError={packageFiles.data ? packageFiles.error : null} empty={selectedId !== null && !packageFiles.data?.items?.length} emptyLabel="No files in this package" refreshing={packageFiles.isFetching && !packageFiles.isPending} onRetry={() => void packageFiles.refetch()}>
          {selectedId === null ? <div className="state compact-state">Select a package</div> : <div className="package-file-browser">
            <div className="file-tree compact-file-tree">{(packageFiles.data?.items ?? []).map((item) => <button type="button" className={selectedFile === item.path ? 'selected' : ''} key={item.path} onClick={() => setSelectedFile(item.path)}><FileCode2 size={15} /><span>{item.path}</span><small>{formatBytes(item.size)}</small></button>)}</div>
            <QueryState loading={packageFile.isPending} error={!packageFile.data ? packageFile.error : null} staleError={packageFile.data ? packageFile.error : null} empty={!selectedFile} emptyLabel="Select a package file" refreshing={packageFile.isFetching && !packageFile.isPending} onRetry={() => void packageFile.refetch()}><div className="package-file-content"><div><strong>{packageFile.data?.path ?? selectedFile}</strong><small>{formatBytes(packageFile.data?.size)}{packageFile.data?.truncated ? ' · truncated' : ''}</small></div><pre className="code-block">{packageFile.data?.content ?? ''}</pre></div></QueryState>
          </div>}
        </QueryState>
      </Panel>
    </section>
  );
};
