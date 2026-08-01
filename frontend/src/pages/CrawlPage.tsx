import { useMemo, useState, type FormEvent } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CirclePause, ExternalLink, Eye, Play, RefreshCcw, ShieldOff } from 'lucide-react';
import { api, replayRenderHref } from '../api/client';
import type { CaptureDetail, CaptureExecuteResult, CrawlPlanItem, DomainCaptureItem, DomainItem, ExecutionItem, FrontierItem, FrontierRunResult } from '../api/types';
import { CursorLoadMore, JsonBlock, PageSection, QueryState, StatusBadge, formatUnix, toneFor } from '../components/Console';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '../lib/pagination';
import { useToast } from '../lib/toast';

type CaptureOutcome = (CaptureExecuteResult | FrontierRunResult) & { detail?: CaptureDetail };

const hydrateCapture = async (result: CaptureExecuteResult | FrontierRunResult): Promise<CaptureOutcome> => {
  if (result.capture_kind && result.capture_id !== null && result.capture_id !== undefined) {
    return { ...result, detail: await api.captureDetail(result.capture_kind, result.capture_id) };
  }
  return result;
};

const executionStatus = (item: ExecutionItem): string => item.kind === 'trial'
  ? (item.success && item.self_validation_passed ? 'passed' : 'failed')
  : (item.status ?? 'unknown');

const executionTraceTarget = (item: ExecutionItem): { kind: string; id: number } | null => {
  if (item.kind !== 'trial') return { kind: item.kind, id: item.id };
  return item.capture_kind && item.capture_id ? { kind: item.capture_kind, id: item.capture_id } : null;
};

export const CrawlPage = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [method, setMethod] = useState<'get' | 'post'>('get');
  const [url, setUrl] = useState('');
  const [contentType, setContentType] = useState('application/json');
  const [body, setBody] = useState('');
  const [proxy, setProxy] = useState('');
  const [captureResult, setCaptureResult] = useState<CaptureOutcome | null>(null);
  const [domainId, setDomainId] = useState<number | null>(null);
  const [traceTarget, setTraceTarget] = useState<{ kind: string; id: number } | null>(null);

  const frontier = useInfiniteQuery({
    queryKey: ['frontier', 'page'],
    queryFn: ({ pageParam }) => api.frontierPage(pageParam),
    initialPageParam: null as number | null,
    getNextPageParam: cursorFromPage,
  });
  const plans = useInfiniteQuery({
    queryKey: ['crawl-plans'],
    queryFn: ({ pageParam }) => api.crawlPlans(pageParam),
    initialPageParam: null as number | null,
    getNextPageParam: cursorFromPage,
  });
  const frontierSummary = useQuery({ queryKey: ['frontier', 'summary'], queryFn: api.frontierSummary });
  const domains = useInfiniteQuery({
    queryKey: ['domains'],
    queryFn: ({ pageParam }) => api.domains(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
  });
  const domainCaptures = useInfiniteQuery({
    queryKey: ['domains', domainId, 'captures'],
    queryFn: ({ pageParam }) => api.domainCaptures(domainId as number, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
    enabled: domainId !== null,
  });
  const executions = useInfiniteQuery({
    queryKey: ['executions', 'recent', 'pages'],
    queryFn: ({ pageParam }) => api.executions(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
  });
  const trace = useQuery({ queryKey: ['executions', 'trace', traceTarget], queryFn: () => api.executionTrace(traceTarget!.kind, traceTarget!.id), enabled: traceTarget !== null });

  const frontierItems = useMemo(() => flattenCursorPages(frontier.data, (item: FrontierItem) => String(item.id)), [frontier.data]);
  const planItems = useMemo(() => flattenCursorPages(plans.data, (item: CrawlPlanItem) => String(item.id)), [plans.data]);
  const domainItems = useMemo(() => flattenCursorPages(domains.data, (item: DomainItem) => String(item.id)), [domains.data]);
  const domainCaptureItems = useMemo(() => flattenCursorPages(domainCaptures.data, (item: DomainCaptureItem) => `${item.kind}:${item.id}`), [domainCaptures.data]);
  const recent = useMemo(() => flattenCursorPages(executions.data, (item: ExecutionItem) => `${item.kind}:${item.id}`), [executions.data]);

  const showCaptureResult = (result: CaptureOutcome, successTitle: string) => {
    setCaptureResult(result);
    if (result.capture_kind && result.capture_id !== null && result.capture_id !== undefined) {
      pushToast({ kind: 'success', title: successTitle, body: `${result.capture_kind.toUpperCase()} capture #${result.capture_id}` });
    } else {
      pushError('No capture was produced', new Error([result.status, result.reason, result.next_action].filter(Boolean).join(' · ') || 'The operation returned without a capture identity'));
    }
  };

  const capture = useMutation({
    mutationFn: async () => {
      if (!url.trim()) throw new Error('URL is required');
      return hydrateCapture(await api.captureExecute(url.trim(), proxy.trim() || null, { method, body, contentType }));
    },
    onSuccess: (result) => {
      showCaptureResult(result, 'Capture completed');
      void queryClient.invalidateQueries({ queryKey: ['executions'] });
      void queryClient.invalidateQueries({ queryKey: ['frontier'] });
    },
    onError: (error) => pushError('Capture failed', error),
  });
  const runNext = useMutation({
    mutationFn: async () => hydrateCapture(await api.frontierRunNext(proxy.trim() || null)),
    onSuccess: (result) => {
      showCaptureResult(result, 'Frontier item completed');
      void queryClient.invalidateQueries({ queryKey: ['frontier'] });
      void queryClient.invalidateQueries({ queryKey: ['executions'] });
    },
    onError: (error) => pushError('Frontier run failed', error),
  });
  const frontierAction = useMutation({
    mutationFn: ({ id, action, reason }: { id: number; action: 'retry' | 'suppress'; reason?: string }) => action === 'retry' ? api.frontierRetry(id) : api.frontierSuppress(id, reason ?? 'operator-suppressed'),
    onSuccess: (_result, variables) => {
      pushToast({ kind: 'success', title: variables.action === 'retry' ? 'Frontier item queued again' : 'Frontier item suppressed' });
      void queryClient.invalidateQueries({ queryKey: ['frontier'] });
    },
    onError: (error) => pushError('Frontier update failed', error),
  });
  const domainStatus = useMutation({
    mutationFn: ({ id, status }: { id: number; status: string }) => api.domainStatus(id, status),
    onSuccess: () => { pushToast({ kind: 'success', title: 'Domain status updated' }); void queryClient.invalidateQueries({ queryKey: ['domains'] }); },
    onError: (error) => pushError('Domain update failed', error),
  });
  const planStatus = useMutation({
    mutationFn: ({ id, status }: { id: number; status: 'active' | 'paused' }) => api.crawlPlanStatus(id, status),
    onSuccess: () => { pushToast({ kind: 'success', title: 'Crawl plan updated' }); void queryClient.invalidateQueries({ queryKey: ['crawl-plans'] }); },
    onError: (error) => pushError('Plan update failed', error),
  });

  const suppress = (id: number) => {
    const reason = window.prompt('Suppression reason', 'operator-suppressed');
    if (reason !== null && reason.trim()) frontierAction.mutate({ id, action: 'suppress', reason: reason.trim() });
  };
  const submit = (event: FormEvent) => { event.preventDefault(); if (!capture.isPending) capture.mutate(); };
  const resultTimestamp = captureResult?.detail?.captured_at;
  const resultUrl = captureResult?.url ?? captureResult?.detail?.final_url;
  const replayHref = typeof resultTimestamp === 'number' && typeof resultUrl === 'string' && captureResult?.capture_kind === 'get' ? replayRenderHref(resultTimestamp, resultUrl) : null;
  return (
    <div className="page-stack">
      <PageSection title="Manual Capture" actions={<button type="button" disabled={runNext.isPending || capture.isPending} onClick={() => runNext.mutate()}><Play size={17} />{runNext.isPending ? 'Running' : 'Run next'}</button>}>
        <form className="capture-form" onSubmit={submit}>
          <div className="segmented" role="group" aria-label="Request method"><button type="button" className={method === 'get' ? 'active' : ''} onClick={() => setMethod('get')}>GET</button><button type="button" className={method === 'post' ? 'active' : ''} onClick={() => setMethod('post')}>POST</button></div>
          <label className="field grow"><span>URL</span><input required type="url" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://example.com/" /></label>
          <label className="field"><span>Proxy</span><input type="url" value={proxy} onChange={(event) => setProxy(event.target.value)} placeholder="Direct" /></label>
          {method === 'post' ? <><label className="field"><span>Content-Type</span><input type="text" value={contentType} onChange={(event) => setContentType(event.target.value)} /></label><label className="field body-field"><span>Request body</span><textarea value={body} onChange={(event) => setBody(event.target.value)} rows={5} /></label></> : null}
          <button type="submit" disabled={capture.isPending || runNext.isPending}>{capture.isPending ? 'Capturing' : 'Capture'}</button>
        </form>
        {captureResult ? <div className="result-strip"><div><strong>{captureResult.capture_kind && captureResult.capture_id ? `${captureResult.capture_kind.toUpperCase()} capture #${captureResult.capture_id}` : String(captureResult.status ?? 'No capture')}</strong><small>{captureResult.reason ? `${captureResult.reason}${captureResult.next_action ? ` · ${captureResult.next_action}` : ''}` : String(captureResult.url ?? '')}</small></div><div className="row-tools"><button className="icon-button secondary" type="button" title="View result details" aria-label="View result details" onClick={() => setTraceTarget(captureResult.capture_kind && captureResult.capture_id ? { kind: captureResult.capture_kind, id: captureResult.capture_id } : null)} disabled={!captureResult.capture_kind || !captureResult.capture_id}><Eye size={17} /></button>{replayHref ? <a className="icon-link" href={replayHref} target="_blank" rel="noreferrer" title="Open archived replay"><ExternalLink size={17} /></a> : null}</div></div> : null}
      </PageSection>

      <div className="two-column">
        <PageSection title="Frontier" actions={frontierSummary.data ? <StatusBadge tone="info">Round {frontierSummary.data.sweep?.round_number ?? 'n/a'} · {frontierSummary.data.eligible_count ?? 0} eligible</StatusBadge> : frontierSummary.isError ? <StatusBadge tone="bad">Summary unavailable</StatusBadge> : undefined}>
          <QueryState loading={frontier.isPending} error={!frontierItems.length ? frontier.error : null} staleError={frontierItems.length && !frontier.isFetchNextPageError ? frontier.error : null} empty={!frontierItems.length} emptyLabel="The frontier is empty" refreshing={frontier.isFetching && !frontier.isPending && !frontier.isFetchingNextPage} onRetry={() => void frontier.refetch()}>
            <div className="data-list dense">
              {frontierItems.map((item) => <div className="data-row" key={item.id}><div><strong>{item.url}</strong><small>Priority {item.priority_score ?? 0} · topic {item.topic_score ?? 0} · uncertainty {item.uncertainty_score ?? 0} · failures {item.consecutive_failures ?? 0}{item.last_error_kind ? ` · ${item.last_error_kind}` : ''}{item.suppression_reason ? ` · ${item.suppression_reason}` : ''}</small></div><div className="row-tools"><button className="icon-button secondary" type="button" title="Retry" aria-label={`Retry ${item.url}`} disabled={frontierAction.isPending} onClick={() => frontierAction.mutate({ id: item.id, action: 'retry' })}><RefreshCcw size={16} /></button><button className="icon-button secondary" type="button" title="Suppress" aria-label={`Suppress ${item.url}`} disabled={frontierAction.isPending} onClick={() => suppress(item.id)}><ShieldOff size={16} /></button></div></div>)}
            </div>
            <CursorLoadMore hasMore={frontier.hasNextPage} loading={frontier.isFetchingNextPage} error={cursorLoadError(frontier)} onLoad={() => void frontier.fetchNextPage()} onRetry={() => void frontier.fetchNextPage()} />
          </QueryState>
        </PageSection>

        <PageSection title="Domains">
          <QueryState loading={domains.isPending} error={!domainItems.length ? domains.error : null} staleError={domainItems.length && !domains.isFetchNextPageError ? domains.error : null} empty={!domainItems.length} emptyLabel="No domains have been discovered" refreshing={domains.isFetching && !domains.isPending && !domains.isFetchingNextPage} onRetry={() => void domains.refetch()}>
            <div className="data-list dense">
              {domainItems.map((item) => <div className={`data-row ${domainId === item.id ? 'selected' : ''}`} key={item.id}><div><strong>{item.apex_hostname}</strong><small>{item.success_count ?? 0} success · {item.failure_count ?? 0} failed · route {item.route_script_id ?? 'default'}</small></div><div className="row-tools"><StatusBadge tone={toneFor(item.status)}>{item.status ?? 'unknown'}</StatusBadge><select aria-label={`Status for ${item.apex_hostname}`} value={item.status} disabled={domainStatus.isPending} onChange={(event) => domainStatus.mutate({ id: item.id, status: event.target.value })}><option value="active">Active</option><option value="paused">Paused</option><option value="banned">Banned</option></select><button className="icon-button secondary" type="button" title="View domain captures" aria-label={`View captures for ${item.apex_hostname}`} onClick={() => setDomainId(item.id)}><Eye size={16} /></button></div></div>)}
            </div>
            <CursorLoadMore hasMore={domains.hasNextPage} loading={domains.isFetchingNextPage} error={cursorLoadError(domains)} onLoad={() => void domains.fetchNextPage()} onRetry={() => void domains.fetchNextPage()} label="More domains" />
          </QueryState>
          {domainId ? <QueryState loading={domainCaptures.isPending} error={!domainCaptureItems.length ? domainCaptures.error : null} staleError={domainCaptureItems.length && !domainCaptures.isFetchNextPageError ? domainCaptures.error : null} empty={!domainCaptureItems.length} emptyLabel="No captures for this domain" refreshing={domainCaptures.isFetching && !domainCaptures.isPending && !domainCaptures.isFetchingNextPage} onRetry={() => void domainCaptures.refetch()}><div className="data-list dense inset-list">{domainCaptureItems.map((row) => <div className="data-row" key={`${row.kind}:${row.id}`}><div><strong>{row.final_url ?? 'Unknown URL'}</strong><small>{row.kind.toUpperCase()} #{row.id} · {formatUnix(row.captured_at ?? row.occurred_at)} · HTTP {row.http_status ?? 'n/a'} · {row.script_path ?? `script ${row.script_id ?? 'n/a'}`}</small></div><button className="icon-button secondary" type="button" title="View execution trace" aria-label={`View ${row.kind} capture ${row.id}`} onClick={() => setTraceTarget({ kind: row.kind, id: row.id })}><Eye size={16} /></button></div>)}</div><CursorLoadMore hasMore={domainCaptures.hasNextPage} loading={domainCaptures.isFetchingNextPage} error={cursorLoadError(domainCaptures)} onLoad={() => void domainCaptures.fetchNextPage()} onRetry={() => void domainCaptures.fetchNextPage()} label="Older domain captures" /></QueryState> : null}
        </PageSection>
      </div>

      <div className="two-column">
        <PageSection title="Crawl Plans">
          <QueryState loading={plans.isPending} error={!planItems.length ? plans.error : null} staleError={planItems.length && !plans.isFetchNextPageError ? plans.error : null} empty={!planItems.length} emptyLabel="No crawl plans are configured" refreshing={plans.isFetching && !plans.isPending && !plans.isFetchingNextPage} onRetry={() => void plans.refetch()}>
            <div className="data-list dense">{planItems.map((row) => <div className="data-row" key={row.id}><div><strong>{row.entrypoint ?? 'Unknown entrypoint'}</strong><small>Next {formatUnix(row.next_run_at)} · every {row.interval_seconds ?? 'n/a'}s · failures {row.consecutive_failures ?? 0}{row.last_error ? ` · ${row.last_error}` : ''}</small></div><div className="row-tools"><StatusBadge tone={toneFor(row.status)}>{row.status ?? 'unknown'}</StatusBadge><button className="icon-button secondary" type="button" disabled={planStatus.isPending} title={row.status === 'paused' ? 'Resume plan' : 'Pause plan'} aria-label={row.status === 'paused' ? 'Resume plan' : 'Pause plan'} onClick={() => planStatus.mutate({ id: row.id, status: row.status === 'paused' ? 'active' : 'paused' })}>{row.status === 'paused' ? <Play size={16} /> : <CirclePause size={16} />}</button></div></div>)}</div>
            <CursorLoadMore hasMore={plans.hasNextPage} loading={plans.isFetchingNextPage} error={cursorLoadError(plans)} onLoad={() => void plans.fetchNextPage()} onRetry={() => void plans.fetchNextPage()} />
          </QueryState>
        </PageSection>

        <PageSection title="Executions">
          <QueryState loading={executions.isPending} error={!recent.length ? executions.error : null} staleError={recent.length && !executions.isFetchNextPageError ? executions.error : null} empty={!recent.length} emptyLabel="No recent executions" refreshing={executions.isFetching && !executions.isPending && !executions.isFetchingNextPage} onRetry={() => void executions.refetch()}>
            <div className="data-list dense">{recent.map((row) => {
              const target = executionTraceTarget(row);
              const status = executionStatus(row);
              return <button className="data-row button-row-item" type="button" disabled={!target} key={`${row.kind}-${row.id}`} onClick={() => target && setTraceTarget(target)}><div><strong>{row.kind === 'trial' ? `Script trial #${row.id}` : (row.final_url ?? 'Unknown URL')}</strong><small>{formatUnix(row.occurred_at)} · {row.kind.toUpperCase()} #{row.id} · script {row.script_id ?? 'n/a'}</small></div><StatusBadge tone={toneFor(status)}>{status}</StatusBadge></button>;
            })}</div>
            <CursorLoadMore hasMore={executions.hasNextPage} loading={executions.isFetchingNextPage} error={cursorLoadError(executions)} onLoad={() => void executions.fetchNextPage()} onRetry={() => void executions.fetchNextPage()} label="Older executions" />
          </QueryState>
          {traceTarget ? <QueryState loading={trace.isPending} error={!trace.data ? trace.error : null} staleError={trace.data ? trace.error : null} refreshing={trace.isFetching && !trace.isPending} onRetry={() => void trace.refetch()}><JsonBlock value={trace.data ?? {}} /></QueryState> : <div className="state compact-state">Select an execution to inspect its trace</div>}
        </PageSection>
      </div>
    </div>
  );
};
