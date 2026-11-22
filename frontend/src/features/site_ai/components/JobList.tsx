import type { ReactNode } from 'react';
import type { SiteAiJob } from '../types';
import { StatusBadge } from '@/shared/components/Console';
import { RecordIdentity, RecordTable } from '@/shared/components/RecordTable';
import type { RecordList } from '@/shared/lib/recordList';
import { statusTone } from '@/shared/lib/status';
import { SpaLink } from '@/shared/lib/navigation';
import { conversationHref } from '@/features/conversations/format';

export const JobList = ({ list, selectedJobId, onSelect, toolbar, searchBy }: {
  list: RecordList<SiteAiJob>;
  selectedJobId: number | null;
  onSelect: (jobId: number) => void;
  toolbar?: ReactNode;
  searchBy: string;
}) => <RecordTable title="Authoring workflows" description="Generation, review and publishing workflows. Open a workflow to review its candidate."
  list={list} rowKey={(row) => String(row.job_id)} selectedKey={selectedJobId == null ? null : String(selectedJobId)}
  rowTone={(row) => statusTone(row.state)} toolbar={toolbar} searchLabel="查找候选"
  searchPlaceholder={searchBy === 'package' ? 'Package ID' : searchBy === 'conversation' ? 'Conversation ID' : searchBy === 'apex' ? 'Apex ID or exact hostname' : 'Workflow ID or exact apex hostname'}
  columns={[
    { key: 'id', label: 'Workflow', className: 'record-mono', render: (row) => <button type="button" className="record-link" aria-current={row.job_id === selectedJobId} onClick={() => onSelect(row.job_id)}>#{row.job_id} · {row.operation}</button> },
    { key: 'apex', label: 'Apex / package', render: (row) => <RecordIdentity primary={row.apex_hostname ?? 'Package scope'} secondary={`apex ${row.apex_domain_id ?? '—'} · package ${row.target_package_id ?? 'undecided'}`} /> },
    { key: 'state', label: 'State / review', render: (row) => <RecordIdentity primary={<StatusBadge status={row.state} />} secondary={row.review_owner ? `${row.review_owner} review · round ${row.review_rounds}` : row.generation_scene} /> },
    { key: 'candidate', label: 'Candidate / bindings', render: (row) => <RecordIdentity primary={row.candidate_commit_oid?.slice(0, 12) ?? 'No candidate'} secondary={row.apex_bindings.map((binding) => binding.apex_hostname).join(', ') || 'No additional bindings'} /> },
    { key: 'context', label: 'Progress', render: (row) => <RecordIdentity primary={row.wait_for_apex_id != null ? `Waiting for apex ${row.wait_for_apex_id}` : row.execution_paused ? 'Execution paused' : row.llm_job_id != null ? `LLM job #${row.llm_job_id}` : `Claim ${row.claim_epoch}`} secondary={row.resolution ?? row.review_instruction} /> },
  ]}
  actions={(row) => <><button type="button" className="secondary small" onClick={() => onSelect(row.job_id)}>{row.state === 'awaiting_review' ? 'Review' : 'View job'}</button><SpaLink href={conversationHref(row.conversation_id)} aria-label={`查看任务 #${row.job_id} 的对话`}>对话</SpaLink></>}
/>;
