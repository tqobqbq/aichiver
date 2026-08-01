import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { Copy, ExternalLink, FileClock, Search } from 'lucide-react';
import { api, replayRenderHref } from '../api/client';
import type { ArchiveCaptureItem, ArchiveUrlItem } from '../api/types';
import { CursorLoadMore, JsonBlock, PageSection, QueryState, StatusBadge, formatBytes, formatUnix, toneFor } from '../components/Console';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '../lib/pagination';
import { useToast } from '../lib/toast';

type DossierTab = 'detail' | 'manifest' | 'dependencies' | 'debug';

const optionalSecond = (value: string, label: string): number | undefined => {
  const text = value.trim();
  if (!text) return undefined;
  if (!/^\d+$/.test(text)) throw new Error(`${label} must be a non-negative Unix second`);
  const parsed = Number(text);
  if (!Number.isSafeInteger(parsed)) throw new Error(`${label} is outside the supported range`);
  return parsed;
};

export const ArchivePage = () => {
  const { pushError, pushToast } = useToast();
  const [queryInput, setQueryInput] = useState('');
  const [kindInput, setKindInput] = useState('all');
  const [statusInput, setStatusInput] = useState('');
  const [fromInput, setFromInput] = useState('');
  const [toInput, setToInput] = useState('');
  const [searchParams, setSearchParams] = useState<Record<string, string | number> | null>(null);
  const [selectedUrl, setSelectedUrl] = useState<string | null>(null);
  const [selectedCapture, setSelectedCapture] = useState<ArchiveCaptureItem | null>(null);
  const [timestamp, setTimestamp] = useState('');
  const [dossierTab, setDossierTab] = useState<DossierTab>('detail');

  const urls = useInfiniteQuery({
    queryKey: ['archive', 'urls', searchParams],
    queryFn: ({ pageParam }) => api.archiveUrls({ ...(searchParams ?? {}), cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
    enabled: searchParams !== null,
  });
  const historyKind = String(searchParams?.capture_kind ?? 'all');
  const history = useInfiniteQuery({
    queryKey: ['archive', 'history', selectedUrl, historyKind],
    queryFn: ({ pageParam }) => api.archiveHistory({ url: selectedUrl, cursor: pageParam, capture_kind: historyKind }),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
    enabled: selectedUrl !== null,
  });
  const dossier = useQuery({
    queryKey: ['archive', 'dossier', selectedCapture?.kind, selectedCapture?.id, dossierTab],
    queryFn: () => {
      const capture = selectedCapture as ArchiveCaptureItem;
      if (dossierTab === 'detail') return api.captureDetail(capture.kind, capture.id);
      if (dossierTab === 'manifest') return api.captureManifest(capture.kind, capture.id);
      if (dossierTab === 'dependencies') return api.captureDependencies(capture.kind, capture.id);
      return api.captureDebug(capture.kind, capture.id);
    },
    enabled: selectedCapture !== null,
  });

  const urlItems = useMemo(
    () => flattenCursorPages(urls.data, (item: ArchiveUrlItem) => `${item.kind}:${item.id}`),
    [urls.data],
  );
  const historyItems = useMemo(
    () => flattenCursorPages(history.data, (item: ArchiveCaptureItem) => `${item.kind}:${item.id}`),
    [history.data],
  );
  const timemapUrl = history.data?.pages[0]?.timemap_url;

  useEffect(() => {
    if (selectedCapture?.finished_at !== null && selectedCapture?.finished_at !== undefined) {
      setTimestamp(String(selectedCapture.finished_at));
    }
  }, [selectedCapture]);

  const replayHref = useMemo(() => {
    if (!selectedUrl || selectedCapture?.kind !== 'get' || !/^\d+$/.test(timestamp)) return null;
    const parsed = Number(timestamp);
    return Number.isSafeInteger(parsed) ? replayRenderHref(parsed, selectedUrl) : null;
  }, [selectedCapture?.kind, selectedUrl, timestamp]);

  const submitSearch = (event: FormEvent) => {
    event.preventDefault();
    try {
      const status = statusInput.trim() ? Number(statusInput) : undefined;
      if (status !== undefined && (!Number.isInteger(status) || status < 100 || status > 599)) throw new Error('HTTP status must be between 100 and 599');
      const from = optionalSecond(fromInput, 'From');
      const to = optionalSecond(toInput, 'To');
      if (from !== undefined && to !== undefined && from > to) throw new Error('From must not be later than To');
      setSearchParams({
        q: queryInput.trim(),
        capture_kind: kindInput,
        ...(status !== undefined ? { http_status: status } : {}),
        ...(from !== undefined ? { from_second: from } : {}),
        ...(to !== undefined ? { to_second: to } : {}),
      });
      setSelectedUrl(null);
      setSelectedCapture(null);
    } catch (error) {
      pushError('Invalid archive search', error);
    }
  };

  const selectUrl = (item: ArchiveUrlItem) => {
    setSelectedUrl(item.url);
    setSelectedCapture(null);
  };

  const copyReplay = async () => {
    if (!replayHref) return;
    try {
      await navigator.clipboard.writeText(new URL(replayHref, window.location.origin).href);
      pushToast({ kind: 'success', title: 'Replay URL copied' });
    } catch (error) {
      pushError('Copy failed', error);
    }
  };

  return (
    <div className="page-stack">
      <PageSection title="URL Search">
        <form className="filter-bar" onSubmit={submitSearch}>
          <label className="field grow"><span>URL or hostname</span><input type="search" value={queryInput} onChange={(event) => setQueryInput(event.target.value)} placeholder="https://example.com/path" /></label>
          <label className="field"><span>Capture kind</span><select value={kindInput} onChange={(event) => setKindInput(event.target.value)}><option value="all">GET + POST</option><option value="get">GET</option><option value="post">POST</option></select></label>
          <label className="field small-field"><span>HTTP status</span><input type="number" min="100" max="599" value={statusInput} onChange={(event) => setStatusInput(event.target.value)} placeholder="Any" /></label>
          <label className="field time-field"><span>From (Unix second)</span><input type="number" min="0" step="1" value={fromInput} onChange={(event) => setFromInput(event.target.value)} placeholder="Any" /></label>
          <label className="field time-field"><span>To (Unix second)</span><input type="number" min="0" step="1" value={toInput} onChange={(event) => setToInput(event.target.value)} placeholder="Any" /></label>
          <button type="submit" disabled={urls.isFetching}><Search size={17} />Search</button>
        </form>
      </PageSection>

      <div className="archive-layout">
        <PageSection title="URL Identities">
          {searchParams === null ? <div className="state">Search for an archived URL</div> : (
            <QueryState
              loading={urls.isPending}
              error={!urlItems.length ? urls.error : null}
              staleError={urlItems.length && !urls.isFetchNextPageError ? urls.error : null}
              empty={!urlItems.length}
              emptyLabel="No archived URLs match this search"
              refreshing={urls.isFetching && !urls.isPending && !urls.isFetchingNextPage}
              onRetry={() => void urls.refetch()}
            >
              <div className="select-list">
                {urlItems.map((item) => (
                  <button type="button" className={selectedUrl === item.url ? 'selected' : ''} key={`${item.kind}-${item.id}`} onClick={() => selectUrl(item)}>
                    <span>{item.url}</span><small>{item.kind.toUpperCase()} identity #{item.id}{item.request_content_type_code ? ` · Content-Type #${item.request_content_type_code}` : ''}</small>
                  </button>
                ))}
              </div>
              <CursorLoadMore hasMore={urls.hasNextPage} loading={urls.isFetchingNextPage} error={cursorLoadError(urls)} onLoad={() => void urls.fetchNextPage()} onRetry={() => void urls.fetchNextPage()} />
            </QueryState>
          )}
        </PageSection>

        <PageSection title="Capture Timeline" actions={timemapUrl ? <a className="icon-link" href={timemapUrl} target="_blank" rel="noreferrer" title="Open Timemap"><FileClock size={17} /></a> : undefined}>
          {!selectedUrl ? <div className="state">Select a URL identity</div> : (
            <QueryState
              loading={history.isPending}
              error={!historyItems.length ? history.error : null}
              staleError={historyItems.length && !history.isFetchNextPageError ? history.error : null}
              empty={!historyItems.length}
              emptyLabel="No captures exist for this URL"
              refreshing={history.isFetching && !history.isPending && !history.isFetchingNextPage}
              onRetry={() => void history.refetch()}
            >
              <div className="timeline">
                {historyItems.map((capture) => (
                  <button type="button" key={`${capture.kind}-${capture.id}`} className={selectedCapture?.kind === capture.kind && selectedCapture.id === capture.id ? 'selected' : ''} onClick={() => setSelectedCapture(capture)}>
                    <span className="timeline-dot" />
                    <span className="timeline-main"><strong>{formatUnix(capture.finished_at)}</strong><small>{capture.final_url ?? selectedUrl}</small>{capture.kind === 'post' ? <small>{capture.request_content_type ?? 'Unknown Content-Type'} · {capture.request_body_digest ?? 'No request digest'}</small> : null}</span>
                    <span className="timeline-meta"><StatusBadge tone={toneFor(capture.status)}>{capture.status}</StatusBadge><span>{capture.kind.toUpperCase()} #{capture.id}</span><span>HTTP {capture.http_status ?? 'n/a'}</span><span>{capture.artifact_available ? 'Artifact ready' : 'Artifact missing'}</span></span>
                  </button>
                ))}
              </div>
              <CursorLoadMore hasMore={history.hasNextPage} loading={history.isFetchingNextPage} error={cursorLoadError(history)} onLoad={() => void history.fetchNextPage()} onRetry={() => void history.fetchNextPage()} label="Older captures" />
            </QueryState>
          )}
        </PageSection>
      </div>

      {selectedCapture ? (
        <div className="archive-detail-layout">
          <PageSection title="Archived Replay" actions={replayHref ? <><button className="icon-button secondary" type="button" onClick={() => void copyReplay()} title="Copy replay URL" aria-label="Copy replay URL"><Copy size={17} /></button><a className="icon-link" href={replayHref} target="_blank" rel="noreferrer" title="Open full replay"><ExternalLink size={17} /></a></> : undefined}>
            <div className="replay-toolbar">
              <label className="field"><span>Target Unix second</span><input type="number" min="0" step="1" value={timestamp} onChange={(event) => setTimestamp(event.target.value)} /></label>
              <dl><div><dt>Script</dt><dd>{selectedCapture.script_path ?? selectedCapture.script_id ?? 'Unknown'}</dd></div><div><dt>Request</dt><dd>{selectedCapture.kind === 'post' ? `${selectedCapture.request_content_type ?? 'unknown'} · ${formatBytes(selectedCapture.request_body_size)}` : 'GET'}</dd></div></dl>
            </div>
            {replayHref ? <iframe key={replayHref} className="replay-frame" title="Archived page replay" src={replayHref} sandbox="allow-scripts allow-forms allow-same-origin allow-modals allow-popups allow-downloads" /> : <div className="state">POST responses replay only when an archived page issues the matching POST request.</div>}
          </PageSection>

          <PageSection title="Capture Dossier">
            <div className="tabs" role="tablist">
              {(['detail', 'manifest', 'dependencies', 'debug'] as DossierTab[]).map((tab) => <button type="button" role="tab" aria-selected={dossierTab === tab} className={dossierTab === tab ? 'active' : ''} key={tab} onClick={() => setDossierTab(tab)}>{tab === 'dependencies' ? 'Dependencies' : tab[0].toUpperCase() + tab.slice(1)}</button>)}
            </div>
            <QueryState loading={dossier.isPending} error={!dossier.data ? dossier.error : null} staleError={dossier.data ? dossier.error : null} refreshing={dossier.isFetching && !dossier.isPending} onRetry={() => void dossier.refetch()}><JsonBlock value={dossier.data ?? {}} /></QueryState>
          </PageSection>
        </div>
      ) : null}
    </div>
  );
};
