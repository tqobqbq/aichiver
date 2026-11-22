import { useEffect, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { siteAiApi, siteAiKeys } from '../api';
import type { SiteAiJob } from '../types';
import { JsonBlock, QueryState, StatusBadge } from '@/shared/components/Console';
import { useToast } from '@/shared/lib/toast';
import { formatBytes } from '@/shared/lib/format';
import './CandidatePreview.css';

const TITLES = {
  not_started: '缺少验证快照', validating: '正在自动验证', validated: '验证结果已保留',
  opening: '正在恢复前端', ready: '可交互', failed: '验证或前端启动失败', discarded: '验证数据已清理',
};

export const CandidatePreview = ({ job, paused }: { job: SiteAiJob; paused: boolean }) => {
  const commit = job.candidate_commit_oid!;
  const queryClient = useQueryClient();
  const { pushError } = useToast();
  const opened = useRef(false);
  const key = siteAiKeys.preview(job.job_id, commit, job.claim_epoch);
  const preview = useQuery({
    queryKey: key,
    queryFn: () => siteAiApi.preview(job.job_id, commit),
    retry: false,
    refetchInterval: query => ['validating', 'opening'].includes(query.state.data?.state ?? '') ? 2000
      : query.state.data?.state === 'ready' ? 15_000 : false,
    meta: { autoRefresh: false },
  });
  const change = useMutation({
    mutationFn: async (action: 'start' | 'stop' | 'reset') => {
      opened.current = true;
      if (action === 'stop') return siteAiApi.stopPreview(job.job_id, commit);
      return action === 'reset'
        ? siteAiApi.startPreview(job.job_id, commit, job.claim_epoch, true)
        : siteAiApi.startPreview(job.job_id, commit, job.claim_epoch);
    },
    onSuccess: value => { queryClient.setQueryData(key, value); void preview.refetch(); },
    onError: error => pushError('候选试运行失败', error),
  });
  const data = preview.data;
  const active = data?.state === 'ready' || data?.state === 'opening' || data?.state === 'validating';
  const { mutate } = change;
  useEffect(() => {
    if (!paused && !opened.current && data?.frontend_name && data.state === 'validated') {
      opened.current = true;
      mutate('start');
    }
  }, [data?.state, data?.frontend_name, paused, mutate]);
  return <section className="candidate-preview" aria-label="候选前端与试运行" lang="zh-CN">
    <div className="candidate-preview-heading"><h3>候选前端与试运行</h3>
      {data && <StatusBadge tone={data.state === 'ready' ? 'ok' : data.state === 'failed' ? 'bad' : 'neutral'}>{TITLES[data.state]}</StatusBadge>}
    </div>
    <p className="muted">自动验证已在可写快照中执行 prepare → trial。这里直接使用同一次验证的数据；打开或恢复前端不会再次运行 trial，页面操作只修改该分支。正式环境后续新增的数据不会自动同步进来。</p>
    <p className="muted">连续 30 分钟无访问只暂停进程，验证数据和交互修改继续保留。候选更新或审核结束后才清理快照。</p>
    <p className="muted">这里不会自动运行后台采集或定时任务；页面中加入的采集任务会保留在副本队列中。</p>
    <QueryState query={preview}>
      {data?.frontend_name === null ? <p>这个候选没有注册前端，可以继续检查下方验证报告与代码。</p> : <div className="candidate-preview-actions">
        {(data?.state === 'validated' || (data?.state === 'failed' && data.trial?.status === 'ok')) && <button type="button" disabled={paused || change.isPending} onClick={() => change.mutate('start')}>打开验证结果</button>}
        {active && <button type="button" className="secondary" disabled={change.isPending} onClick={() => change.mutate('stop')}>暂停前端（保留数据）</button>}
        {data && (!active || data.state === 'ready') && <button type="button" className="secondary" disabled={paused || change.isPending} onClick={() => change.mutate('reset')}>重新验证并重建数据</button>}
        {data?.state === 'ready' && data.frontend_url && <a href={data.frontend_url} target="_blank" rel="noopener noreferrer">新标签页打开前端 ↗</a>}
      </div>}
      {data?.state === 'validating' && <p role="status">正在快照中执行结构检查、导入和 prepare → trial。验证完成后保存数据供审核使用。</p>}
      {data?.state === 'opening' && <p role="status">正在打开已保存的验证数据，不会重复执行 prepare 或 trial。</p>}
      {data?.error && <p className="notice" role="alert">{data.error}</p>}
      {data?.trial && <div className="candidate-trial-result">
        <p><strong>{data.trial.status === 'ok' ? '自动验证通过，正在使用同一次验证的数据' : `自动验证失败：${data.trial.phase}`}</strong> · {data.trial.seconds} 秒</p>
        <div className="candidate-trial-stages">{Object.entries(data.trial.stages).map(([phase, calls]) => <details key={phase}>
          <summary>{phase} · {Object.values(calls).reduce((total, count) => total + count, 0)} 次 SDK 调用</summary>
          <dl>{Object.entries(calls).map(([name, count]) => <div key={name}><dt><code>{name}</code></dt><dd>{count}</dd></div>)}</dl>
        </details>)}</div>
        {data.snapshot && <p className="muted">快照创建 {data.snapshot.creation_seconds} 秒；引用数据 {formatBytes(data.snapshot.referenced_bytes)}，独占数据 {formatBytes(data.snapshot.exclusive_bytes)}，独占上限 {formatBytes(data.snapshot.exclusive_limit_bytes)}。空间统计定期更新，不含文件系统元数据。</p>}
        {data.snapshot?.measurement_error && <p className="notice">快照空间统计暂不可用：{data.snapshot.measurement_error}</p>}
        {data.trial.error && <details open><summary>错误位置与调用栈</summary><JsonBlock value={data.trial.error} /></details>}
      </div>}
      {data?.state === 'ready' && data.frontend_url && <iframe
        key={data.snapshot_id} className="candidate-preview-frame" title="待审核脚本前端"
        src={data.frontend_url} sandbox="allow-scripts allow-forms allow-downloads allow-popups"
      />}
    </QueryState>
  </section>;
};
