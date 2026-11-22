import { useEffect, useState, type FormEvent } from 'react';
import { Copy, ExternalLink, Search } from 'lucide-react';
import { archiveApi, archiveKeys } from './api';
import type { ArchiveCaptureItem, ArchiveUrlItem } from './types';
import { CaptureLink } from '@/shared/components/CaptureLink';
import { replayRenderHref } from '@/shared/api/wire';
import { JsonBlock, PageSection, StatusBadge } from '@/shared/components/Console';
import { formatBytes, formatTimestamp } from '@/shared/lib/format';
import { useRecordList, type RecordList } from '@/shared/lib/recordList';
import { RecordIdentity, RecordTable } from '@/shared/components/RecordTable';
import { CaptureRecords, captureTone } from './CaptureRecords';
import { useToast } from '@/shared/lib/toast';

const urlIdentityKey = (item: ArchiveUrlItem) => `${item.kind}:${item.id}`;

const optionalSecond = (value: string, label: string): number | undefined => {
  const text = value.trim();
  if (!text) return undefined;
  if (!/^\d+$/.test(text)) throw new Error(`${label} must be a non-negative Unix second`);
  const parsed = Number(text);
  if (!Number.isSafeInteger(parsed)) throw new Error(`${label} is outside the supported range`);
  return parsed;
};

const CaptureReplay = ({ url, capture }: { url: string; capture: ArchiveCaptureItem }) => {
  const { pushError, pushToast } = useToast();
  const [draft, setDraft] = useState(String(capture.finished_at));
  const [second, setSecond] = useState<number | null>(capture.error_kind ? null : capture.finished_at);
  const href = capture.kind === 'get' && second !== null ? replayRenderHref(second, url) : null;

  const commitSecond = () => {
    try {
      const parsed = optionalSecond(draft, 'Target');
      if (parsed !== undefined) setSecond(parsed);
    } catch (error) {
      pushError('Invalid replay time', error);
    }
  };

  const copyReplay = async () => {
    if (!href) return;
    try {
      await navigator.clipboard.writeText(new URL(href, window.location.origin).href);
      pushToast({ kind: 'success', title: 'Replay URL copied' });
    } catch (error) {
      pushError('Copy failed', error);
    }
  };

  return (
    <PageSection title="Archived Replay" actions={href ? <><button className="icon-button secondary" type="button" onClick={() => void copyReplay()} title="Copy replay URL" aria-label="Copy replay URL"><Copy size={17} /></button><a className="icon-link" href={href} target="_blank" rel="noreferrer" title="Open full replay" aria-label="Open full replay"><ExternalLink size={17} /></a></> : undefined}>
      <form className="replay-toolbar" onSubmit={(event) => { event.preventDefault(); commitSecond(); }}>
        {capture.kind === 'get' ? <>
          <label className="field"><span>Target Unix second</span><input type="number" min="0" step="1" value={draft} onChange={(event) => setDraft(event.target.value)} onBlur={commitSecond} /></label>
          <button type="submit" className="secondary">Load replay</button>
        </> : null}
        <dl><div><dt>Capture</dt><dd><CaptureLink kind={capture.kind} id={capture.id} url={url} /></dd></div><div><dt>Request</dt><dd>{capture.kind === 'post' ? `${capture.request_content_type} · ${formatBytes(capture.request_body_size)}` : 'GET'}</dd></div></dl>
      </form>
      {capture.error_kind ? <div className="state error"><strong>Failed: {capture.error_kind}</strong>{capture.error_message ? <span>{capture.error_message}</span> : null}</div> : null}
      {href ? <iframe key={href} className="replay-frame" title="Archived page replay" src={href} sandbox="allow-scripts allow-forms allow-same-origin allow-modals allow-popups allow-downloads" /> : <div className="state">{capture.kind === 'post' ? 'POST responses replay only when an archived page issues the matching POST request.' : 'Enter a target Unix second to load an archived replay.'}</div>}
    </PageSection>
  );
};

const UrlRecords = ({ list, selected, onSelect }: {
  list: RecordList<ArchiveUrlItem>;
  selected: ArchiveUrlItem | null;
  onSelect: (row: ArchiveUrlItem) => void;
}) => {
  return <RecordTable title="URL Identities" description="Archived GET and POST identities. Open an identity to see its complete capture history."
    list={list} rowKey={urlIdentityKey} rowTone={captureTone} selectedKey={selected ? urlIdentityKey(selected) : null}
    searchLabel="URL, hostname or path" searchPlaceholder="URL ID, full URL or exact hostname"
    columns={[
      { key: 'id', label: 'ID', className: 'record-mono', render: (row) => `#${row.id}` },
      { key: 'url', label: 'URL', className: 'record-url', render: (row) => <RecordIdentity primary={row.url} secondary={row.request_content_type} /> },
      { key: 'kind', label: 'Method', render: (row) => <StatusBadge tone={row.kind === 'get' ? 'info' : 'warn'}>{row.kind.toUpperCase()}</StatusBadge> },
      { key: 'capture', label: 'Latest matching capture', render: (row) => <RecordIdentity primary={row.capture_id} secondary={formatTimestamp(row.finished_at)} /> },
      { key: 'status', label: 'Result', render: (row) => <StatusBadge tone={captureTone(row)}>{row.error_kind ?? `HTTP ${row.http_status ?? 'n/a'}`}</StatusBadge> },
    ]}
    actions={(row) => <button type="button" className="secondary small" aria-label={`View ${row.kind.toUpperCase()} identity #${row.id}${row.request_content_type ? ` · ${row.request_content_type}` : ''}`} aria-current={selected?.kind === row.kind && selected.id === row.id} onClick={() => onSelect(row)}>View captures</button>}
  />;
};

export const ArchivePage = () => {
  const { pushError } = useToast();
  const [kindInput, setKindInput] = useState('all');
  const [statusInput, setStatusInput] = useState('');
  const [fromInput, setFromInput] = useState('');
  const [toInput, setToInput] = useState('');
  const [filters, setFilters] = useState<Record<string, string | number>>({});
  const [selected, setSelected] = useState<ArchiveUrlItem | null>(null);
  const [selectedCapture, setSelectedCapture] = useState<ArchiveCaptureItem | null>(null);
  const urls = useRecordList({
    queryKey: archiveKeys.urls(filters),
    fetchPage: (params, signal) => archiveApi.urls({ ...params, ...filters }, signal),
  });
  useEffect(() => { setSelected(null); setSelectedCapture(null); }, [urls.search]);
  const submitSearch = (event: FormEvent) => {
    event.preventDefault();
    try {
      const status = statusInput.trim() ? Number(statusInput) : undefined;
      if (status !== undefined && (!Number.isInteger(status) || status < 100 || status > 599)) throw new Error('HTTP status must be between 100 and 599');
      const from = optionalSecond(fromInput, 'From');
      const to = optionalSecond(toInput, 'To');
      if (from !== undefined && to !== undefined && from > to) throw new Error('From must not be later than To');
      urls.setPage(1);
      setFilters({ capture_kind: kindInput, ...(status !== undefined ? { http_status: status } : {}), ...(from !== undefined ? { from_second: from } : {}), ...(to !== undefined ? { to_second: to } : {}) });
      setSelected(null);
      setSelectedCapture(null);
    } catch (error) { pushError('Invalid archive search', error); }
  };
  const captureFilters = selected ? { capture_kind: selected.kind, url_id: selected.id } : filters;
  return <div className="page-stack">
    <PageSection title="Archive filters">
      <form className="filter-bar" onSubmit={submitSearch}>
        <label className="field"><span>Capture kind</span><select value={kindInput} onChange={(event) => setKindInput(event.target.value)}><option value="all">GET + POST</option><option value="get">GET</option><option value="post">POST</option></select></label>
        <label className="field small-field"><span>HTTP status</span><input type="number" min="100" max="599" value={statusInput} onChange={(event) => setStatusInput(event.target.value)} placeholder="Any" /></label>
        <label className="field time-field"><span>From (Unix second)</span><input type="number" min="0" step="1" value={fromInput} onChange={(event) => setFromInput(event.target.value)} placeholder="Any" /></label>
        <label className="field time-field"><span>To (Unix second)</span><input type="number" min="0" step="1" value={toInput} onChange={(event) => setToInput(event.target.value)} placeholder="Any" /></label>
        <button type="submit"><Search size={16} />Apply filters</button>
        <button type="button" className="secondary" onClick={() => { setKindInput('all'); setStatusInput(''); setFromInput(''); setToInput(''); setFilters({}); urls.setSearch({ q: '', match: 'exact' }); setSelected(null); setSelectedCapture(null); }}>Reset</button>
      </form>
    </PageSection>
    <UrlRecords list={urls} selected={selected} onSelect={(row) => { setSelected(row); setSelectedCapture(null); }} />
    <CaptureRecords key={`captures:${JSON.stringify(captureFilters)}`} filters={captureFilters} selected={selectedCapture} onSelect={setSelectedCapture}
      toolbar={selected && <><span className="muted">{selected.kind.toUpperCase()} URL #{selected.id} · complete history</span><button type="button" className="secondary small" onClick={() => { setSelected(null); setSelectedCapture(null); }}>All captures</button></>} />
    {selectedCapture && <div className="archive-detail-layout">
      <CaptureReplay key={`${selectedCapture.kind}:${selectedCapture.id}`} url={selectedCapture.url} capture={selectedCapture} />
      <PageSection title="Capture Detail"><dl><div><dt>Started (approx.)</dt><dd>{formatTimestamp(selectedCapture.started_at)}</dd></div><div><dt>Duration (approx.)</dt><dd>{selectedCapture.duration_seconds.toFixed(2)} s</dd></div></dl><JsonBlock value={selectedCapture} /></PageSection>
    </div>}
  </div>;
};
