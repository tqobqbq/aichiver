import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiStartOperation } from '../types';
import { domainKeys, domainsApi, type DomainItem } from '@/shared/api/domains';
import { isLiveQuery } from '@/shared/api/refresh';
import { CursorLoadMore, QueryState } from '@/shared/components/Console';
import { Panel } from '@/shared/components/Panel';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '@/shared/lib/pagination';
import { useToast } from '@/shared/lib/toast';

export const ApexWorkflow = ({ onJobStarted }: { onJobStarted: (jobId: number) => void }) => {
  const { pushError, pushToast } = useToast();
  const queryClient = useQueryClient();
  const [apexId, setApexId] = useState<number | null>(null);
  const [operation, setOperation] = useState<SiteAiStartOperation>('select');
  const [instruction, setInstruction] = useState('');
  const domains = useInfiniteQuery({
    queryKey: domainKeys.all,
    queryFn: ({ pageParam }) => domainsApi.list(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
  });
  const domainItems = useMemo(
    () => flattenCursorPages(domains.data, (row: DomainItem) => String(row.id)),
    [domains.data],
  );
  useEffect(() => {
    if (apexId === null && domainItems.length) setApexId(domainItems[0].id);
  }, [apexId, domainItems]);

  const selectedApex = domainItems.find((row) => row.id === apexId) ?? null;
  const currentPackageId = selectedApex?.site_ai_package_id ?? null;
  const currentPackageQuery = useQuery({
    queryKey: siteAiKeys.package(currentPackageId),
    queryFn: () => siteAiApi.package(currentPackageId as number),
    enabled: currentPackageId !== null,
  });
  const currentPackage = currentPackageQuery.data?.id === currentPackageId
    ? currentPackageQuery.data
    : null;
  const routeState = selectedApex?.route_state;
  const routingDeferred = routeState !== undefined && routeState !== 'ready';
  const packageStateUnknown = selectedApex !== null && currentPackage === null;
  const workflowBusy = operation === 'repair' ? currentPackage?.has_writer : selectedApex?.site_ai_package_waiting;
  const routingMessage = packageStateUnknown
    ? 'Checking the current package state before enabling new workflows.'
    : routeState === 'modifying'
      ? 'Collection waits. Admission defaults to allow; render returns a maintenance response until modification finishes.'
      : routeState === 'waiting'
        ? 'Collection waits; already running calls can finish. Admission and render use the current release.'
        : routeState === 'unavailable'
          ? 'The current route is unavailable.'
          : 'The current release handles requests. A pending package runs only after activation.';

  const startJob = useMutation({
    mutationFn: () => {
      if (!selectedApex) throw new Error('Select an apex');
      return siteAiApi.startJob({
        apex_domain_id: selectedApex.id,
        operation,
        ...(operation === 'repair' ? { target_package_id: selectedApex.site_ai_package_id } : {}),
        ...(instruction.trim() ? { instruction: instruction.trim() } : {}),
      });
    },
    onSuccess: (receipt) => {
      setInstruction('');
      onJobStarted(receipt.job_id);
      pushToast({ kind: 'success', title: `Workflow #${receipt.job_id} started` });
      void queryClient.invalidateQueries({ queryKey: siteAiKeys.all, predicate: isLiveQuery });
    },
    onError: (error) => pushError('Unable to start Site-AI workflow', error),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!startJob.isPending) startJob.mutate();
  };

  return (
    <Panel
      title="Apex workflow"
      pill={packageStateUnknown ? 'Checking' : routeState ?? 'Ready'}
      pillTone={routingDeferred || packageStateUnknown ? 'warn' : 'ok'}
    >
      <QueryState
        loading={domains.isPending}
        error={!domainItems.length ? domains.error : null}
        empty={!domainItems.length}
        emptyLabel="No apex domains"
      >
        <form className="inline-form" onSubmit={submit}>
          <label className="field grow"><span>Apex</span><select value={apexId ?? ''} onChange={(event) => setApexId(Number(event.target.value))}>{domainItems.map((row) => <option key={row.id} value={row.id}>{row.apex_hostname}</option>)}</select></label>
          <label className="field"><span>Workflow</span><select value={operation} onChange={(event) => setOperation(event.target.value as SiteAiStartOperation)}><option value="select">LLM decide: keep, reuse, or create</option><option value="repair" disabled={currentPackage?.has_writer}>Repair current package</option></select></label>
          {operation === 'repair' ? <label className="field"><span>Target package</span><output>#{selectedApex?.site_ai_package_id}</output></label> : null}
          <label className="field grow"><span>Instruction</span><input value={instruction} onChange={(event) => setInstruction(event.target.value)} placeholder="Optional generation context" /></label>
          <button type="submit" disabled={startJob.isPending || workflowBusy || packageStateUnknown}>{startJob.isPending ? 'Starting' : 'Start'}</button>
        </form>
        {selectedApex ? <>
          <dl className="kv-grid site-ai-binding">
            <dt>Current</dt><dd>package #{selectedApex.site_ai_package_id}{currentPackage ? ` · ${currentPackage.status}` : ''}</dd>
            <dt>Pending</dt><dd>{selectedApex.pending_site_ai_package_id === null ? 'none' : `package #${selectedApex.pending_site_ai_package_id}`}</dd>
            <dt>Waiting</dt><dd>{selectedApex.site_ai_package_waiting ? 'yes' : 'no'}</dd>
            <dt>Successes</dt><dd>{selectedApex.success_count}</dd>
            <dt>Failures</dt><dd>{selectedApex.failure_count}</dd>
            <dt>Authoring score</dt><dd>{selectedApex.score}</dd>
            <dt>Next threshold</dt><dd>{selectedApex.next_threshold ?? 'No further automatic runs'}</dd>
            <dt>Automatic authoring runs</dt><dd>{selectedApex.automatic_authoring_count}</dd>
          </dl>
          <div className="notice">{routingMessage}</div>
        </> : null}
        <CursorLoadMore hasMore={domains.hasNextPage} loading={domains.isFetchingNextPage} error={cursorLoadError(domains)} onLoad={() => void domains.fetchNextPage()} onRetry={() => void domains.fetchNextPage()} label="More apex domains" />
      </QueryState>
    </Panel>
  );
};
