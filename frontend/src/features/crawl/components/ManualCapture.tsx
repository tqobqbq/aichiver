import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ExternalLink } from 'lucide-react';
import { crawlApi, crawlKeys } from '../api';
import type { CaptureExecuteResult } from '../types';
import { ApiError } from '@/shared/api/client';
import { replayRenderHref } from '@/shared/api/wire';
import { JsonBlock, PageSection, QueryState } from '@/shared/components/Console';
import { CaptureLink } from '@/shared/components/CaptureLink';
import { useToast } from '@/shared/lib/toast';

const activeRequest = (result: CaptureExecuteResult | undefined) =>
  result?.status === 'pending' || result?.status === 'running';

export const ManualCapture = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [method, setMethod] = useState<'get' | 'post'>('get');
  const [url, setUrl] = useState('');
  const [contentType, setContentType] = useState('application/json');
  const [body, setBody] = useState('');
  const [proxy, setProxy] = useState('');
  const [requestId, setRequestId] = useState<number | null>(null);
  const lastReceipt = useRef<string | null>(null);
  const requestStatus = useQuery({
    queryKey: crawlKeys.captureRequest(requestId),
    queryFn: () => crawlApi.captureRequest(requestId!),
    enabled: (query) => requestId !== null && (!query.state.data || activeRequest(query.state.data)),
    staleTime: Infinity,
    refetchInterval: (query) => activeRequest(query.state.data) ? 2500 : false,
  });
  const result = requestStatus.data;
  const receive = (outcome: CaptureExecuteResult) => {
    queryClient.setQueryData(crawlKeys.captureRequest(outcome.request_id), outcome);
    setRequestId(outcome.request_id);
  };
  useEffect(() => {
    if (!result) return;
    const key = `${result.request_id}:${result.status}`;
    if (lastReceipt.current === key) return;
    lastReceipt.current = key;
    if (activeRequest(result)) {
      pushToast({ kind: 'success', title: result.status === 'pending' ? 'Capture queued' : 'Capture in progress',
        body: 'Your request is saved. Its status updates automatically without submitting it again.' });
    } else if (['failed', 'indeterminate', 'settlement_failed'].includes(result.status)) {
      pushError('Processing failed', new Error(result.error || result.error_kind || result.reason_code || result.status));
    } else if (result.capture_kind && result.capture_id !== null && result.capture_id !== undefined) {
      pushToast({ kind: 'success', title: 'Capture completed',
        body: `${result.capture_kind.toUpperCase()} capture #${result.capture_id}` });
    } else if (result.status === 'completed' || result.status === 'skipped') {
      pushToast({ kind: 'success', title: result.status === 'completed' ? 'Processing completed' : 'Request skipped',
        body: result.reason_code || 'The site returned without a separate page capture.' });
    } else {
      pushError('No capture was produced', new Error([result.status, result.error].filter(Boolean).join(' · ')));
    }
    void queryClient.invalidateQueries({ queryKey: crawlKeys.frontier });
  }, [result, queryClient, pushError, pushToast]);
  const capture = useMutation({
    mutationFn: async () => {
      if (!url.trim()) throw new Error('URL is required');
      return crawlApi.capture(url.trim(), proxy.trim() || null, { method, body, contentType });
    },
    onSuccess: receive,
    onError: (error) => {
      if (error instanceof ApiError && error.body && typeof (error.body as CaptureExecuteResult).request_id === 'number') {
        receive(error.body as CaptureExecuteResult);
      } else {
        pushError('Capture failed', error);
      }
    },
  });
  const busy = capture.isPending || activeRequest(result);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!busy) capture.mutate();
  };
  const timestamp = result?.finished_at;
  const replayHref = typeof timestamp === 'number' && result?.capture_kind === 'get'
    ? replayRenderHref(timestamp, result.url)
    : null;
  return (
    <PageSection title="Manual Capture">
      <form className="capture-form" onSubmit={submit}>
        <div className="segmented" role="group" aria-label="Request method"><button type="button" aria-pressed={method === 'get'} onClick={() => setMethod('get')}>GET</button><button type="button" aria-pressed={method === 'post'} onClick={() => setMethod('post')}>POST</button></div>
        <label className="field grow"><span>URL</span><input required type="url" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://example.com/" /></label>
        <label className="field"><span>Proxy</span><input type="url" value={proxy} onChange={(event) => setProxy(event.target.value)} placeholder="Direct" /></label>
        {method === 'post' ? <><label className="field"><span>Content-Type</span><input type="text" value={contentType} onChange={(event) => setContentType(event.target.value)} /></label><label className="field body-field"><span>Request body</span><textarea value={body} onChange={(event) => setBody(event.target.value)} rows={5} /></label></> : null}
        <button type="submit" disabled={busy}>{capture.isPending ? 'Capturing' : activeRequest(result) ? 'Request pending' : 'Capture'}</button>
      </form>
      {requestId !== null ? <QueryState query={requestStatus}>
        {result ? <><div className="result-strip"><div><strong>{result.capture_kind && result.capture_id ? <CaptureLink kind={result.capture_kind} id={result.capture_id} url={result.url} /> : result.status}</strong><small>Request #{result.request_id} · {result.url}</small></div><div className="row-tools">{replayHref ? <a className="icon-link" href={replayHref} target="_blank" rel="noreferrer" title="Open archived replay"><ExternalLink size={17} /></a> : null}</div></div><JsonBlock value={result} /></> : null}
      </QueryState> : null}
    </PageSection>
  );
};
