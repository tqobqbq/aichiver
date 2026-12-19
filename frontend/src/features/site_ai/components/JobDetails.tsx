import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiApexBinding, SiteAiJob } from '../types';
import { CandidateChanges, useCandidateChanges } from './CandidateChanges';
import { JsonBlock, PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { useToast } from '@/shared/lib/toast';

const bindingSource = ({ from_package_id: from }: SiteAiApexBinding) =>
  from === 0 ? '当前使用 package 0' : `从 package ${from} 迁移`;

/** The additional apexes this candidate routes to its package; activation rechecks each one. */
const ApexBindings = ({ bindings }: { bindings: SiteAiApexBinding[] }) => (
  <section className="detail-section" aria-label="Additional apex bindings" lang="zh-CN">
    <h3>附加主域绑定</h3>
    <ul>
      {bindings.map((binding) => (
        <li key={binding.apex_domain_id}><code>{binding.apex_hostname}</code>：{bindingSource(binding)}</li>
      ))}
    </ul>
    <p className="muted">发布时逐项核对归属；提交后归属已变化的项会跳过并写入处置说明。</p>
  </section>
);

export const JobDetails = ({ job }: { job: SiteAiJob }) => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const candidateCommitOid = job.candidate_commit_oid;
  const diagnostics = useQuery({
    queryKey: [...siteAiKeys.job(job.job_id), 'diagnostics', job],
    queryFn: () => siteAiApi.job(job.job_id),
    staleTime: Infinity,
    refetchOnMount: 'always',
    meta: { autoRefresh: false },
  });
  const changes = useCandidateChanges(job);
  const { readError } = changes;
  const refresh = () => queryClient.invalidateQueries({ queryKey: siteAiKeys.jobs });
  const cancelJob = useMutation({
    mutationFn: () => siteAiApi.cancelJob(job.job_id),
    onSuccess: (receipt) => {
      pushToast({ kind: 'success', title: `Workflow #${receipt.job_id} was cancelled` });
      void refresh();
    },
    onError: (error) => pushError('Cancel failed', error),
  });
  const resumeJob = useMutation({
    mutationFn: () => siteAiApi.resumeJob(job.job_id),
    onSuccess: (receipt) => {
      pushToast({ kind: 'success', title: `Workflow #${receipt.job_id} ${job.operation === 'select' ? 'was requeued' : 'was restarted'}` });
      void refresh();
    },
    onError: (error) => pushError('Resume failed', error),
  });
  const allowed = new Set(job.allowed_actions);
  const paused = job.execution_paused || diagnostics.data?.execution_paused;
  const evidence = diagnostics.data?.candidate_evidence;

  return (
    <PageSection title={`Workflow #${job.job_id}`} actions={<StatusBadge status={job.state} />}>
      <div className="review-summary">
        <strong>{evidence?.submission?.task_context?.apex_domain ?? `Package ${job.target_package_id ?? '待选择'}`}</strong>
        <p>{job.execution_paused && ['generating', 'validating'].includes(job.state) ? '任务已中断；数据库保留上次执行阶段' : job.state}</p>
        <small>候选版本 <code>{candidateCommitOid?.slice(0, 12) ?? '尚未提交'}</code> · {job.apex_bindings.length} 个附加主域绑定</small>
      </div>
      {job.resolution ? <p lang="zh-CN">处置说明：{job.resolution}</p> : null}
      <QueryState query={diagnostics}>
        {diagnostics.data?.runtime_error ? <details className="detail-section"><summary>Runtime error</summary><JsonBlock value={diagnostics.data.runtime_error} /></details> : null}
        {candidateCommitOid && <section className="review-evidence" aria-label="验证证据">
          <h3>提交说明与验证证据</h3>
          <p>{evidence?.submission?.submission_reason ?? '没有该候选版本的提交说明。'}</p>
          {evidence?.validation ? <>
            <StatusBadge tone={evidence.validation.status === 'ok' ? 'ok' : 'bad'}>{evidence.validation.status === 'ok' ? '宿主验证通过' : '宿主验证失败'}</StatusBadge>
            <p>范围：{evidence.validation.validation_scope === 'rollback_lifecycle' ? '回滚事务内的 prepare → trial 生命周期' : evidence.validation.validation_scope === 'snapshot_lifecycle_commit' ? '可写快照内的结构检查、导入、prepare → trial' : evidence.validation.validation_scope ?? '未记录'} · {evidence.validation.seconds ?? '?'} 秒</p>
            <p className="muted">未覆盖：{evidence.validation.not_covered?.map((item) => item === 'committed_call_reentry' ? '提交后的再次调用' : item).join('、') || '报告未列出'}。</p>
            <details><summary>完整验证记录</summary><JsonBlock value={evidence.validation} /></details>
          </> : <p className="muted">未找到绑定到该候选版本的宿主验证报告；请结合候选改动检查证据。</p>}
        </section>}
      </QueryState>
      {job.wait_for_apex_id != null ? <p role="status" lang="zh-CN">等待域名 #{job.wait_for_apex_id} 的任务结束后重新选包；等待期间不占 LLM 名额。</p> : null}
      {job.apex_bindings.length > 0 ? <ApexBindings bindings={job.apex_bindings} /> : null}
      <dl className="kv-grid">
        <dt>Operation</dt><dd>{job.operation}</dd>
        <dt>Scene</dt><dd>{job.generation_scene}</dd>
        <dt>Apex</dt><dd>{job.apex_domain_id ?? 'package scope'}</dd>
        <dt>Target</dt><dd>{job.target_package_id ?? 'not selected'}</dd>
        <dt>Candidate commit</dt><dd><code>{candidateCommitOid ?? 'not validated'}</code></dd>
        <dt>Claim epoch</dt><dd>{job.claim_epoch}</dd>
        <dt>Latest instruction</dt><dd>{job.instruction ?? 'none'}</dd>
      </dl>
      {candidateCommitOid ? <CandidateChanges changes={changes} /> : null}
      {allowed.size > 0 && <fieldset className="site-ai-review-actions" disabled={Boolean(paused) || cancelJob.isPending || resumeJob.isPending}>
        <legend>流程控制</legend>
        {paused && <p className="notice">执行已暂停，控制动作暂不可用。浏览代码与证据不受影响。</p>}
        {job.state === 'failed' && <p lang="zh-CN">取消后将清理本任务的工作区，保留执行记录。已取消的任务无法恢复。</p>}
        {allowed.has('cancel') ? <button className="secondary" type="button" disabled={cancelJob.isPending} onClick={() => cancelJob.mutate()}>Cancel</button> : null}
        {allowed.has('resume') ? <button type="button" lang="zh-CN" disabled={resumeJob.isPending} onClick={() => resumeJob.mutate()}>{job.operation === 'select' ? '重新排队' : '重启任务'}</button> : null}
      </fieldset>}
      {readError ? <p role="status">Candidate source read failed. Retry to view the source.</p> : null}
    </PageSection>
  );
};
