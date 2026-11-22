import { useState, type FormEvent } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiStartOperation } from '../types';
import { domainKeys, domainsApi, useDomainList } from '@/shared/api/domains';
import { CursorLoadMore, PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { useToast } from '@/shared/lib/toast';

export const ApexWorkflow = ({ onJobStarted }: { onJobStarted: (jobId: number) => void }) => {
  const { pushError, pushToast } = useToast();
  const queryClient = useQueryClient();
  const [apexId, setApexId] = useState<number | null>(null);
  const [operation, setOperation] = useState<SiteAiStartOperation>('select');
  const [instruction, setInstruction] = useState('');
  const { query: domains, items: domainItems } = useDomainList();
  const selectedApex = domainItems.find((row) => row.id === apexId) ?? domainItems[0] ?? null;
  const routeState = selectedApex?.route_state;
  const workflowBusy = operation === 'repair'
    ? selectedApex?.site_ai_package_has_writer
    : selectedApex?.site_ai_package_waiting;
  const routingMessage = selectedApex?.blacklisted
    ? 'Blacklisted: generation is blocked until removed.'
    : operation === 'repair' && workflowBusy
      ? 'The current package already has an unfinished writer.'
      : routeState === 'modifying'
        ? 'Collection waits. Admission defaults to allow; render returns a maintenance response until modification finishes.'
        : routeState === 'waiting'
          ? 'Collection waits; already running calls can finish. Admission and render use the current release.'
          : routeState === 'unavailable'
            ? 'The current route is unavailable.'
            : 'The current release handles requests. A pending package runs only after activation.';
  const unblacklist = useMutation({
    mutationFn: (id: number) => domainsApi.unblacklist(id),
    onSuccess: async (_receipt, id) => {
      pushToast({ kind: 'success', title: `Apex #${id} removed from blacklist` });
      await queryClient.invalidateQueries({ queryKey: domainKeys.all });
    },
    onError: (error) => pushError('Unable to remove apex from blacklist', error),
  });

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
    onSuccess: async (receipt) => {
      setInstruction('');
      pushToast({ kind: 'success', title: `Workflow #${receipt.job_id} started` });
      await queryClient.invalidateQueries({ queryKey: siteAiKeys.jobs });
      onJobStarted(receipt.job_id);
    },
    onError: (error) => pushError('Unable to start Site-AI workflow', error),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!startJob.isPending && !workflowBusy && !selectedApex?.blacklisted) startJob.mutate();
  };

  return (
    <PageSection
      title="Apex workflow"
      actions={selectedApex ? <StatusBadge status={selectedApex.blacklisted ? 'blacklisted' : routeState} tone={selectedApex.blacklisted ? 'bad' : undefined} /> : undefined}
    >
      <QueryState
        query={domains}
        empty={!domainItems.length}
        emptyLabel="No apex domains"
      >
        <form className="inline-form" onSubmit={submit}>
          <label className="field grow"><span>Apex</span><select value={selectedApex?.id ?? ''} onChange={(event) => setApexId(Number(event.target.value))}>{domainItems.map((row) => <option key={row.id} value={row.id}>{row.apex_hostname}</option>)}</select></label>
          <label className="field"><span>Workflow</span><select value={operation} onChange={(event) => setOperation(event.target.value as SiteAiStartOperation)}><option value="select">LLM decide: keep, reuse, or create</option><option value="repair" disabled={selectedApex?.blacklisted || selectedApex?.site_ai_package_has_writer}>Repair current package</option></select></label>
          {operation === 'repair' ? <label className="field"><span>Target package</span><output>#{selectedApex?.site_ai_package_id}</output></label> : null}
          <label className="field grow"><span>Instruction</span><input value={instruction} onChange={(event) => setInstruction(event.target.value)} placeholder="Optional generation context" /></label>
          <button type="submit" disabled={startJob.isPending || workflowBusy || selectedApex?.blacklisted}>{startJob.isPending ? 'Starting' : 'Start'}</button>
        </form>
        {selectedApex ? <>
          <dl className="kv-grid site-ai-binding">
            <dt>Current</dt><dd>package #{selectedApex.site_ai_package_id} · {routeState}</dd>
            <dt>Pending</dt><dd>{selectedApex.pending_site_ai_package_id === null ? 'none' : `package #${selectedApex.pending_site_ai_package_id}`}</dd>
            <dt>Waiting</dt><dd>{selectedApex.site_ai_package_waiting ? 'yes' : 'no'}</dd>
            <dt>Successes</dt><dd>{selectedApex.success_count}</dd>
            <dt>Failures</dt><dd>{selectedApex.failure_count}</dd>
            <dt>Authoring score</dt><dd>{selectedApex.score}</dd>
            <dt>Next threshold</dt><dd>{selectedApex.next_threshold ?? 'No further automatic runs'}</dd>
            <dt>Automatic authoring runs</dt><dd>{selectedApex.automatic_authoring_count}</dd>
          </dl>
          <div className="notice">{routingMessage}</div>
          {selectedApex.blacklisted ? <button className="secondary" type="button" disabled={unblacklist.isPending} onClick={() => unblacklist.mutate(selectedApex.id)}>Remove from blacklist</button> : null}
        </> : null}
        <CursorLoadMore query={domains} label="More apex domains" />
      </QueryState>
    </PageSection>
  );
};
