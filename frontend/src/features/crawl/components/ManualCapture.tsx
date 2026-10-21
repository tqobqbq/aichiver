import { useState, type FormEvent } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { ExternalLink } from 'lucide-react';
import { crawlApi } from '../api';
import type { CaptureExecuteResult } from '../types';
import { captureApi, type CaptureDetail } from '@/shared/api/capture';
import { frontierKeys } from '@/shared/api/frontier';
import { replayRenderHref } from '@/shared/api/wire';
import { JsonBlock, PageSection } from '@/shared/components/Console';
import { useToast } from '@/shared/lib/toast';

type CaptureOutcome = CaptureExecuteResult & { detail?: CaptureDetail };
const hydrateCapture = async (result: CaptureExecuteResult): Promise<CaptureOutcome> => {
  if (result.capture_kind && result.capture_id !== null && result.capture_id !== undefined) {
    return {
      ...result,
      detail: await captureApi.detail(result.capture_kind, result.capture_id),
    };
  }
  return result;
};

export const ManualCapture = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [method, setMethod] = useState<'get' | 'post'>('get');
  const [url, setUrl] = useState('');
  const [contentType, setContentType] = useState('application/json');
  const [body, setBody] = useState('');
  const [proxy, setProxy] = useState('');
  const [result, setResult] = useState<CaptureOutcome | null>(null);
  const receive = (outcome: CaptureOutcome) => {
    setResult(outcome);
    if (outcome.status === 'pending' || outcome.status === 'running') {
      pushToast({ kind: 'success', title: outcome.status === 'pending' ? 'Capture queued' : 'Capture in progress',
        body: 'Your request is saved. Check its status without submitting it again.' });
    } else if (outcome.status === 'failed' || outcome.state === 'failed' || outcome.state === 'indeterminate') {
      pushError('Processing failed', new Error(outcome.error || outcome.error_kind || outcome.reason_code || outcome.status));
    } else if (outcome.capture_kind && outcome.capture_id !== null && outcome.capture_id !== undefined) {
      pushToast({ kind: 'success', title: 'Capture completed',
        body: `${outcome.capture_kind.toUpperCase()} capture #${outcome.capture_id}` });
    } else if (outcome.status === 'completed' || outcome.status === 'skipped') {
      pushToast({ kind: 'success', title: outcome.status === 'completed' ? 'Processing completed' : 'Request skipped',
        body: outcome.reason_code || 'The site returned without a separate page capture.' });
    } else {
      pushError('No capture was produced', new Error(
        [outcome.status, outcome.error, outcome.reason, outcome.next_action].filter(Boolean).join(' · ')
        || 'The operation returned without a capture identity',
      ));
    }
    void queryClient.invalidateQueries({ queryKey: frontierKeys.all });
  };
  const capture = useMutation({
    mutationFn: async () => {
      if (!url.trim()) throw new Error('URL is required');
      return hydrateCapture(await crawlApi.capture(
        url.trim(),
        proxy.trim() || null,
        { method, body, contentType },
      ));
    },
    onSuccess: receive,
    onError: (error) => pushError('Capture failed', error),
  });
  const checkRequest = useMutation({
    mutationFn: async (id: number) => hydrateCapture(await crawlApi.captureRequest(id)),
    onSuccess: receive,
    onError: (error) => pushError('Could not read request status', error),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!capture.isPending) capture.mutate();
  };
  const timestamp = result?.detail?.captured_at;
  const resultUrl = result?.url ?? result?.detail?.final_url;
  const replayHref = typeof timestamp === 'number'
    && typeof resultUrl === 'string'
    && result?.capture_kind === 'get'
    ? replayRenderHref(timestamp, resultUrl)
    : null;
  return (
    <PageSection title="Manual Capture">
      <form className="capture-form" onSubmit={submit}>
        <div className="segmented" role="group" aria-label="Request method"><button type="button" className={method === 'get' ? 'active' : ''} onClick={() => setMethod('get')}>GET</button><button type="button" className={method === 'post' ? 'active' : ''} onClick={() => setMethod('post')}>POST</button></div>
        <label className="field grow"><span>URL</span><input required type="url" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://example.com/" /></label>
        <label className="field"><span>Proxy</span><input type="url" value={proxy} onChange={(event) => setProxy(event.target.value)} placeholder="Direct" /></label>
        {method === 'post' ? <><label className="field"><span>Content-Type</span><input type="text" value={contentType} onChange={(event) => setContentType(event.target.value)} /></label><label className="field body-field"><span>Request body</span><textarea value={body} onChange={(event) => setBody(event.target.value)} rows={5} /></label></> : null}
        <button type="submit" disabled={capture.isPending}>{capture.isPending ? 'Capturing' : 'Capture'}</button>
      </form>
      {result?.request_id !== undefined ? <button type="button" disabled={checkRequest.isPending}
        onClick={() => checkRequest.mutate(result.request_id!)}>Check request #{result.request_id}</button> : null}
      {result ? <><div className="result-strip"><div><strong>{result.capture_kind && result.capture_id ? `${result.capture_kind.toUpperCase()} capture #${result.capture_id}` : String(result.status ?? 'No capture')}</strong><small>{result.reason ? `${result.reason}${result.next_action ? ` · ${result.next_action}` : ''}` : String(result.url ?? '')}</small></div><div className="row-tools">{replayHref ? <a className="icon-link" href={replayHref} target="_blank" rel="noreferrer" title="Open archived replay"><ExternalLink size={17} /></a> : null}</div></div><JsonBlock value={result} /></> : null}
    </PageSection>
  );
};
