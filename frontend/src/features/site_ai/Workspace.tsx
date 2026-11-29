import { useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from './api';
import type { SiteAiJobState } from './types';
import { ApexWorkflow } from './components/ApexWorkflow';
import { AuthoringPolicy } from './components/AuthoringPolicy';
import { GlobalNotesReview } from './components/GlobalNotesReview';
import { JobList } from './components/JobList';
import { JobReview } from './components/JobReview';
import { PackageRegistry } from './components/PackageRegistry';
import { domainKeys } from '@/shared/api/domains';
import { PageSection } from '@/shared/components/Console';
import { useRecordList } from '@/shared/lib/recordList';

const ACTIVE_JOB_STATES = new Set<SiteAiJobState>([
  'queued', 'waiting_dependency', 'draining', 'cancelling', 'generating', 'validating', 'publishing',
]);

const AuthoringJobs = ({ selectedJobId, onSelect }: {
  selectedJobId: number | null; onSelect: (id: number) => void;
}) => {
  const [state, setState] = useState('');
  const [searchBy, setSearchBy] = useState('job');
  const queryClient = useQueryClient();
  const list = useRecordList({
    queryKey: [...siteAiKeys.jobLists, { state, searchBy }],
    fetchPage: (params, signal) => siteAiApi.jobs({ ...params, state, search_by: searchBy }, signal),
    refetchInterval: (query) => query.state.data?.items.some((job) => !job.execution_paused && (ACTIVE_JOB_STATES.has(job.state) || job.review_owner === 'automatic')) ? 2500 : false,
  });
  const selected = list.items.find((job) => job.job_id === selectedJobId) ?? list.items[0] ?? null;
  const previousJobs = useRef(list.query.data);
  useEffect(() => {
    if (!list.query.data || list.query.data === previousJobs.current) return;
    const initial = previousJobs.current === undefined;
    previousJobs.current = list.query.data;
    if (initial) return;
    void Promise.all([
      queryClient.invalidateQueries({ queryKey: domainKeys.all }),
      queryClient.invalidateQueries({ queryKey: siteAiKeys.packages }),
      queryClient.invalidateQueries({ queryKey: siteAiKeys.globalNotesReviews }),
    ]);
  }, [list.query.data, queryClient]);
  const toolbar = <div className="row-tools">
    <select aria-label="Job search field" value={searchBy} onChange={(event) => { setSearchBy(event.target.value); list.setSearch({ ...list.search, match: 'exact' }); }}>
      <option value="job">Job ID / hostname</option><option value="apex">Apex ID / hostname</option><option value="package">Package ID</option><option value="conversation">Conversation ID</option>
    </select>
    <select aria-label="Job state" value={state} onChange={(event) => { setState(event.target.value); list.setPage(1); }}>
      <option value="">All jobs</option>{['awaiting_review', 'awaiting_human', 'queued', 'waiting_dependency', 'draining', 'cancelling', 'generating', 'validating', 'publishing', 'succeeded', 'failed', 'cancelled', 'rejected'].map((value) => <option key={value} value={value}>{value.replaceAll('_', ' ')}</option>)}
    </select>
  </div>;
  return <>
    {list.items.some((job) => job.execution_paused) && <p className="notice" role="status">执行已暂停：可以查看候选与证据；发布、返修和恢复执行暂不可用。</p>}
    <JobList list={list} selectedJobId={selected?.job_id ?? null} onSelect={onSelect} toolbar={toolbar} searchBy={searchBy} />
    {selected ? <JobReview key={selected.job_id} job={selected} /> : <PageSection title="Human review"><div className="state">Select an authoring job</div></PageSection>}
  </>;
};

export const SiteAiWorkspace = () => {
  const [selectedJobId, setSelectedJobId] = useState<number | null>(null);
  const [started, setStarted] = useState(0);

  return <div className="page-stack" aria-label="Site AI">
    <AuthoringJobs key={started} selectedJobId={selectedJobId} onSelect={setSelectedJobId} />
    <PackageRegistry />
    <details className="detail-section" open><summary>创建任务与自动生成策略</summary><div className="two-column">
      <ApexWorkflow onJobStarted={(id) => { setSelectedJobId(id); setStarted((value) => value + 1); }} />
      <AuthoringPolicy />
    </div></details>
    <GlobalNotesReview />
  </div>;
};
