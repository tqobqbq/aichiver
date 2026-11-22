import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Eye, RefreshCcw, ShieldOff } from 'lucide-react';
import { crawlApi, crawlKeys, type FrontierSummaryPayload } from '../api';

import { domainKeys, domainsApi } from '@/shared/api/domains';
import { PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { CaptureRecords } from '@/features/archive/CaptureRecords';
import { RecordIdentity, RecordTable } from '@/shared/components/RecordTable';
import { statusTone } from '@/shared/lib/status';
import { CountsStamp, estimatedUrlCount, useDisplayCountsQuery } from '@/shared/components/DisplayCounts';
import { formatTimestamp } from '@/shared/lib/format';
import { useRecordList } from '@/shared/lib/recordList';
import { useToast } from '@/shared/lib/toast';

const frontierTier = (rank: number): string => (rank <= 1000 ? 'T1' : rank === 1001 ? 'T2' : 'T3');
const permille = (value: number | null): string => (value === null ? 'n/a' : (value / 1000).toFixed(3));

const DECISION_LABELS: [string, string][] = [
  ['tier_t1', 'T1'], ['tier_t2', 'T2'], ['tier_t3', 'T3'],
  ['percentile', 'By parent percentile'], ['keyword', 'By keyword'], ['random', 'Random'],
  ['pruned', 'Pruned'], ['cold', 'Cold start'],
];

const FrontierDecisions = ({ summary }: { summary: FrontierSummaryPayload }) => {
  const { decisions, runner } = summary;
  return <dl className="status-detail-grid" aria-label="Frontier decisions">
    {DECISION_LABELS.map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{decisions[key] ?? 0}</dd></div>)}
    {runner ? <>
      <div><dt>New lane queued</dt><dd>{runner.new_lane.queue_size}{runner.new_lane.exhausted ? ' · scanned' : ''}</dd></div>
      <div><dt>Recrawl queued</dt><dd>{runner.recrawl_lane.queue_size}</dd></div>
    </> : null}
  </dl>;
};

export const FrontierState = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [domainId, setDomainId] = useState<number | null>(null);
  const [tab, setTab] = useState('urls');
  const frontier = useRecordList({ queryKey: crawlKeys.frontierPage, fetchPage: crawlApi.frontierPage, enabled: tab === 'urls' });
  const domains = useRecordList({ queryKey: domainKeys.all, fetchPage: domainsApi.list, enabled: tab === 'apex' });
  const full = useRecordList({ queryKey: domainKeys.full, fetchPage: domainsApi.full, enabled: tab === 'full' });
  const { query: frontierSummary, recompute: recomputeCounts } = useDisplayCountsQuery(crawlKeys.frontierSummary, crawlApi.frontierSummary);
  const frontierAction = useMutation({
    mutationFn: async (variables: { id: number; action: 'retry' } | { id: number; action: 'suppress'; reason: string }) => {
      if (variables.action === 'retry') {
        return { action: 'retry' as const, ...await crawlApi.retryFrontier(variables.id) };
      }
      await crawlApi.suppressFrontier(variables.id, variables.reason);
      return { action: 'suppress' as const };
    },
    onSuccess: (result) => {
      pushToast(result.action === 'suppress' ? { kind: 'success', title: 'Frontier item suppressed' } : {
        kind: 'success',
        title: result.queued ? 'Queued for processing' : 'Retry state cleared; not queued now',
        body: result.queued ? undefined : 'The URL may not be admitted, its domain or package may be unavailable, or a manual request, queued run, active run or deferral may already exist.',
      });
      return queryClient.invalidateQueries({ queryKey: crawlKeys.frontier });
    },
    onError: (error) => pushError('Frontier update failed', error),
  });
  const domainStatus = useMutation({
    mutationFn: ({ id, status }: { id: number; status: string }) =>
      crawlApi.updateDomainStatus(id, status),
    onSuccess: () => {
      pushToast({ kind: 'success', title: 'Domain status updated' });
      return queryClient.invalidateQueries({ queryKey: domainKeys.all });
    },
    onError: (error) => pushError('Domain update failed', error),
  });
  const unblacklist = useMutation({
    mutationFn: (id: number) => domainsApi.unblacklist(id),
    onSuccess: () => {
      pushToast({ kind: 'success', title: 'Domain removed from blacklist' });
      return queryClient.invalidateQueries({ queryKey: domainKeys.all });
    },
    onError: (error) => pushError('Could not remove domain from blacklist', error),
  });
  const suppress = (id: number) => {
    const reason = window.prompt('Suppression reason', 'operator-suppressed')?.trim();
    if (!reason) return;
    if ([...reason].length > 120) {
      pushError('Frontier update failed', new Error('Suppression reason must be at most 120 characters'));
      return;
    }
    frontierAction.mutate({ id, action: 'suppress', reason });
  };

  return <div className="page-stack">
    <PageSection title="Crawl records" actions={frontierSummary.data ? <><StatusBadge tone="info">{frontierSummary.data.sweep ? `Cursor ${frontierSummary.data.sweep.persisted_cursor}` : 'No sweep round'}</StatusBadge><StatusBadge tone="info">{estimatedUrlCount(frontierSummary.data.counts.frontier.estimated_total)}</StatusBadge><CountsStamp computedAt={frontierSummary.data.counts.computed_at} busy={frontierSummary.isFetching || recomputeCounts.isPending} onRecompute={() => recomputeCounts.mutate()} /></> : undefined}>
      <QueryState query={frontierSummary}>{null}</QueryState>
      {frontierSummary.data ? <FrontierDecisions summary={frontierSummary.data} /> : null}
      <div className="segmented" aria-label="Record types">{[['urls', 'URLs'], ['apex', 'Apex domains'], ['full', 'Full domains']].map(([value, label]) => <button key={value} type="button" aria-pressed={tab === value} onClick={() => setTab(value)}>{label}</button>)}</div>
    </PageSection>
    {tab === 'urls' && <RecordTable title="URLs · Frontier" description="GET identities, collection state and learning signals." list={frontier} rowKey={(row) => String(row.id)}
      searchPlaceholder="URL ID, full URL or hostname" rowTone={(row) => row.suppression_reason || row.processing_consecutive_failures ? 'bad' : row.admitted ? 'ok' : 'warn'}
      columns={[
        { key: 'id', label: 'ID', className: 'record-mono', render: (row) => `#${row.id}` },
        { key: 'url', label: 'URL / domain', className: 'record-url', render: (row) => <RecordIdentity primary={row.url} secondary={`${row.apex_hostname} · full domain #${row.full_domain_id} · package #${row.site_ai_package_id}`} /> },
        { key: 'state', label: 'State / type', render: (row) => <RecordIdentity primary={<StatusBadge tone={row.suppression_reason ? 'bad' : row.admitted ? 'ok' : 'warn'}>{row.suppression_reason ? 'Suppressed' : row.admitted ? 'Admitted' : 'Not admitted'}</StatusBadge>} secondary={row.response_kind ?? row.discovered_kind} /> },
        { key: 'score', label: 'Value / epistemic', className: 'record-number', render: (row) => `${row.score} / ${row.epistemic ?? 'n/a'}` },
        { key: 'tier', label: 'Tier / parent', render: (row) => <RecordIdentity primary={frontierTier(row.frontier_rank)} secondary={`parent ${permille(row.best_parent_percentile)} · admitted p=${permille(row.admission_propensity)}`} /> },
        { key: 'fetch', label: 'Last fetch', render: (row) => <RecordIdentity primary={`HTTP ${row.last_http_status ?? 'n/a'}`} secondary={formatTimestamp(row.last_fetch_success_at)} /> },
        { key: 'processing', label: 'Processing', render: (row) => <RecordIdentity primary={`${row.processing_completed_count} completed · ${row.processing_consecutive_failures} failures`} secondary={row.suppression_reason ?? row.last_processing_error_kind ?? row.last_fetch_error_kind} /> },
      ]}
      actions={(item) => <><button className="icon-button secondary" type="button" title="Retry" aria-label={`Retry ${item.url}`} disabled={frontierAction.isPending} onClick={() => frontierAction.mutate({ id: item.id, action: 'retry' })}><RefreshCcw size={16} /></button><button className="icon-button secondary" type="button" title="Suppress" aria-label={`Suppress ${item.url}`} disabled={frontierAction.isPending} onClick={() => suppress(item.id)}><ShieldOff size={16} /></button></>}
    />}
    {tab === 'apex' && <RecordTable title="Apex domains" description="Routing, authoring progress and collection controls." list={domains} rowKey={(row) => String(row.id)} rowTone={(row) => row.blacklisted ? 'bad' : statusTone(row.route_state)} searchPlaceholder="Apex ID or full apex hostname"
      columns={[
        { key: 'id', label: 'ID', className: 'record-mono', render: (row) => `#${row.id}` },
        { key: 'host', label: 'Apex / status', render: (row) => <RecordIdentity primary={row.apex_hostname} secondary={<StatusBadge status={row.status} />} /> },
        { key: 'route', label: 'Route', render: (row) => <StatusBadge status={row.blacklisted ? 'banned' : row.route_state}>{row.blacklisted ? 'Blacklisted' : row.route_state}</StatusBadge> },
        { key: 'package', label: 'Package binding', render: (row) => <RecordIdentity primary={`Current #${row.site_ai_package_id}`} secondary={row.pending_site_ai_package_id != null ? `Pending #${row.pending_site_ai_package_id}` : 'No pending binding'} /> },
        { key: 'counts', label: 'Success / failure', className: 'record-number', render: (row) => `${row.success_count} / ${row.failure_count}` },
        { key: 'authoring', label: 'Authoring', render: (row) => <RecordIdentity primary={`Score ${row.score} · next ${row.next_threshold ?? 'off'}`} secondary={`${row.automatic_authoring_count} automatic runs${row.site_ai_package_has_writer ? ' · writer active' : ''}`} /> },
      ]}
      actions={(item) => <>{item.blacklisted && <button type="button" className="secondary small" disabled={unblacklist.isPending} onClick={() => unblacklist.mutate(item.id)}>Remove from blacklist</button>}<select aria-label={`Status for ${item.apex_hostname}`} value={domainStatus.isPending && domainStatus.variables.id === item.id ? domainStatus.variables.status : item.status} disabled={domainStatus.isPending || unblacklist.isPending} onChange={(event) => domainStatus.mutate({ id: item.id, status: event.target.value })}><option value="active">Active</option><option value="paused">Paused</option><option value="banned">Banned</option></select><button className="icon-button secondary" type="button" title="View domain captures" aria-label={`View captures for ${item.apex_hostname}`} aria-expanded={domainId === item.id} onClick={() => setDomainId(domainId === item.id ? null : item.id)}><Eye size={16} /></button></>}
    />}
    {tab === 'full' && <RecordTable title="Full domains" description="Host identities and their apex and package bindings." list={full} rowKey={(row) => String(row.id)} rowTone={(row) => statusTone(row.status)} searchPlaceholder="Full domain ID or exact hostname"
      columns={[
        { key: 'id', label: 'ID', className: 'record-mono', render: (row) => `#${row.id}` },
        { key: 'host', label: 'Hostname', render: (row) => <RecordIdentity primary={row.hostname} secondary={row.subdomain ?? 'Apex host'} /> },
        { key: 'apex', label: 'Apex', render: (row) => <RecordIdentity primary={row.apex_hostname} secondary={`#${row.apex_domain_id}`} /> },
        { key: 'package', label: 'Package', className: 'record-mono', render: (row) => `#${row.site_ai_package_id}` },
        { key: 'status', label: 'Status', render: (row) => <StatusBadge status={row.status} /> },
      ]}
      actions={(row) => <button type="button" className="secondary small" onClick={() => { frontier.setSearch({ q: row.hostname, match: 'exact' }); setTab('urls'); }}>View URLs</button>}
    />}
    {tab === 'apex' && domainId !== null && <CaptureRecords key={domainId} filters={{ apex_domain_id: domainId }} toolbar={<button className="secondary small" type="button" onClick={() => setDomainId(null)}>Close domain captures</button>} />}
  </div>;
};
