import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowDown, ArrowUp, Plus, Settings2 } from 'lucide-react';
import { PageSection, QueryState } from '@/shared/components/Console';
import { llmConfigApi, llmConfigKey } from './api';
import type { CLICommand, CLIProfile, ExecutionPolicy, LLMConfiguration, ScenePolicy } from './types';

const resumeSources: Record<string, string> = {
  initial_generation: '续接站点选择的会话。',
  manual_repair: '续接当前发布版本对应的最近一次生成或修复会话。',
  runtime_diagnosis: '续接当前发布版本对应的最近一次生成或修复会话。',
  validation_repair: '续接上一轮生成或返修的会话。',
  review_revision: '续接被要求修改的候选代码对应的会话。',
  activation_repair: '续接发布准备失败的候选代码对应的会话。',
};

export const LLMConfigurationPage = () => {
  const config = useQuery({ queryKey: llmConfigKey, queryFn: llmConfigApi.get });
  return <QueryState query={config}>
    {config.data ? <ConfigurationEditor configuration={config.data} /> : null}
  </QueryState>;
};

const ConfigurationEditor = ({ configuration }: { configuration: LLMConfiguration }) => {
  const client = useQueryClient();
  const [draft, setDraft] = useState<ExecutionPolicy | null>(null);
  const [editing, setEditing] = useState<CLIProfile | null>(null);
  const policy = draft ?? configuration.policy;
  const dirty = draft !== null && JSON.stringify(draft) !== JSON.stringify(configuration.policy);
  const validConcurrency = Object.values(policy.concurrency).every((value) => Number.isSafeInteger(value) && value >= 1);
  const validRounds = Object.values(policy.scenes).every((scene) => Number.isSafeInteger(scene.max_revision_rounds) && scene.max_revision_rounds >= 0);
  const save = useMutation({
    mutationFn: llmConfigApi.save,
    onSuccess: (value) => {
      client.setQueryData(llmConfigKey, value);
      setDraft(null);
    },
  });
  const change = (value: ExecutionPolicy) => setDraft(value);
  const updateScene = (id: string, value: ScenePolicy) => change({ ...policy, scenes: { ...policy.scenes, [id]: value } });
  const createProfileId = () => {
    let number = 1;
    while (policy.profiles.some((profile) => profile.id === `profile-${number}`)) number += 1;
    return `profile-${number}`;
  };

  return <div className="llm-configuration" lang="zh-CN">
    <p className="muted">保存后立即生效：运行中任务的下一次 LLM 调用会读取最新配置，当前调用继续执行。</p>
    <PageSection title="任务并发">
      <p className="muted">脚本任务与页面标注各自使用独立并发额度，默认各为 5。保存后按新上限启动任务；降低上限时，已运行的任务继续完成。</p>
      <div className="inline-form">
        <label className="field"><span>脚本任务并发数</span><input type="number" min={1} step={1} required
          value={policy.concurrency.authoring || ''} onChange={(event) => change({ ...policy,
            concurrency: { ...policy.concurrency, authoring: Number(event.target.value) },
          })} /></label>
        <label className="field"><span>页面标注并发数</span><input type="number" min={1} step={1} required
          value={policy.concurrency.labeling || ''} onChange={(event) => change({ ...policy,
            concurrency: { ...policy.concurrency, labeling: Number(event.target.value) },
          })} /></label>
      </div>
      <p className="muted">脚本任务包括站点选择、生成、修复及审核，已审核脚本的发布独立进行。手动和自动标注共用页面标注额度。</p>
      {!validConcurrency ? <p role="alert" className="error">并发数必须为正整数。</p> : null}
    </PageSection>
    <PageSection title="CLI 命令模板">
      <p className="muted">命令由表单参数拼接。输出协议由系统补齐，提示词通过标准输入传入。</p>
      <div className="llm-template-grid">{configuration.cli_types.map((type) => <div key={type.id}>
        <h3>{type.label}</h3>
        <span className="muted">新会话</span><pre className="code-block">{type.templates.new}</pre>
        <span className="muted">Resume</span><pre className="code-block">{type.templates.resume}</pre>
      </div>)}</div>
    </PageSection>
    <PageSection title="可复用配置" actions={<button type="button" onClick={() => setEditing({
      ...configuration.cli_types[0].defaults, id: createProfileId(), name: '',
    })}><Plus size={15} />添加配置</button>}>
      <div className="table-scroll"><table><thead><tr>
        <th>名称</th><th>CLI</th><th>模型</th><th>Effort</th><th>超时（秒）</th><th>操作</th>
      </tr></thead><tbody>{policy.profiles.map((profile) => {
        const references = configuration.scenes.filter((scene) => policy.scenes[scene.id].profiles.includes(profile.id));
        return <tr key={profile.id}><td>{profile.name}</td><td>{profile.adapter === 'codex' ? 'Codex CLI' : 'Claude Code CLI'}</td>
          <td><code>{profile.model}</code></td><td>{profile.effort}</td><td>{profile.timeout_seconds}</td>
          <td><div className="section-actions"><button className="secondary small" type="button" onClick={() => setEditing(profile)}>编辑 {profile.name}</button>
            <button className="secondary small" type="button" onClick={() => setEditing({ ...profile, id: createProfileId(), name: `${profile.name} 副本` })}>复制</button>
            <button className="secondary small" type="button" disabled={references.length > 0 || policy.profiles.length === 1}
              title={references.length ? `请先从场景中移除：${references.map((scene) => scene.label).join('、')}` : undefined}
              onClick={() => change({ ...policy, profiles: policy.profiles.filter((item) => item.id !== profile.id) })}>删除</button></div></td>
        </tr>;
      })}</tbody></table></div>
    </PageSection>
    <PageSection title="场景执行策略">
      <p className="muted">按候选顺序执行。限流、容量不足、临时服务故障、调用超时、额度耗尽或模型不可用时，重试当前配置：从 60 秒起、每次 ×1.5，最多重试 10 次（含首次调用共 11 次）。重试耗尽或遇到其他错误时切换下一个候选，次数和等待时间重新计算；没有下一个候选则报错结束。</p>
      <div className="llm-scene-grid">{configuration.scenes.map((scene) => <SceneEditor key={scene.id}
        scene={scene} value={policy.scenes[scene.id]} profiles={policy.profiles}
        onChange={(value) => updateScene(scene.id, value)} />)}</div>
      {!validRounds ? <p role="alert" className="error">自动返修轮数必须为非负整数。</p> : null}
    </PageSection>
    <div className="llm-save-bar">
      <span role="status">{save.isPending ? '正在保存…' : dirty ? '有未保存的修改' : save.isSuccess ? '已保存，下一次调用生效' : '配置已加载'}</span>
      <div className="section-actions"><button className="secondary" type="button" disabled={save.isPending} onClick={() => {
        setDraft(null); save.reset();
      }}>放弃修改</button><button type="button" disabled={!dirty || !validConcurrency || !validRounds || save.isPending} onClick={() => save.mutate(policy)}><Settings2 size={15} />保存全部配置</button></div>
    </div>
    {save.error ? <p role="alert" className="error">保存失败：{save.error.message}</p> : null}
    {editing ? <ProfileDialog profile={editing} configuration={configuration} onCancel={() => setEditing(null)} onSave={(profile) => {
      const exists = policy.profiles.some((item) => item.id === profile.id);
      change({ ...policy, profiles: exists ? policy.profiles.map((item) => item.id === profile.id ? profile : item) : [...policy.profiles, profile] });
      setEditing(null);
    }} /> : null}
  </div>;
};

const SceneEditor = ({ scene, value, profiles, onChange }: {
  scene: LLMConfiguration['scenes'][number]; value: ScenePolicy; profiles: CLIProfile[]; onChange: (value: ScenePolicy) => void;
}) => {
  const available = profiles.filter((profile) => !value.profiles.includes(profile.id));
  const move = (index: number, step: number) => {
    const next = [...value.profiles];
    [next[index], next[index + step]] = [next[index + step], next[index]];
    onChange({ ...value, profiles: next });
  };
  return <section className="llm-scene" aria-label={scene.label}>
    <h3>{scene.label}</h3>
    <ol className="llm-profile-chain">{value.profiles.map((id, index) => <li key={id}>
      <span className="llm-chain-order" aria-hidden="true">{index + 1}</span>
      <select aria-label={`${scene.label} 第 ${index + 1} 个配置`} value={id} onChange={(event) => onChange({
        ...value, profiles: value.profiles.map((item, position) => position === index ? event.target.value : item),
      })}>{profiles.map((profile) => <option key={profile.id} value={profile.id} disabled={profile.id !== id && value.profiles.includes(profile.id)}>{profile.name} · {profile.model}</option>)}</select>
      <button className="secondary icon-button small" type="button" disabled={index === 0} aria-label={`${scene.label} 上移配置 ${index + 1}`} onClick={() => move(index, -1)}><ArrowUp size={14} /></button>
      <button className="secondary icon-button small" type="button" disabled={index === value.profiles.length - 1} aria-label={`${scene.label} 下移配置 ${index + 1}`} onClick={() => move(index, 1)}><ArrowDown size={14} /></button>
      <button className="secondary small" type="button" disabled={value.profiles.length === 1} aria-label={`${scene.label} 移除配置 ${index + 1}`} onClick={() => onChange({ ...value, profiles: value.profiles.filter((item) => item !== id) })}>移除</button>
    </li>)}</ol>
    <button className="secondary small" type="button" disabled={!available.length} onClick={() => onChange({ ...value, profiles: [...value.profiles, available[0].id] })}>添加候选配置</button>
    {scene.generation ? <>
      <label className="field"><span>会话行为</span><select aria-label={`${scene.label} 会话行为`} value={value.session_mode} onChange={(event) => onChange({ ...value, session_mode: event.target.value as ScenePolicy['session_mode'] })}>
        <option value="new">新 session</option><option value="resume">Resume</option>
      </select></label><p className="muted">此选项只决定首次进入本流程时是否承接前一流程。{resumeSources[scene.id]}本流程内重试或切换候选时优先续接当前会话；没有可用会话，或 CLI 类型、命令、附加参数改变时，新建会话并保留代码与任务上下文。</p>
    </> : <p className="muted">独立新会话</p>}
    {scene.generation ? <>
      <label className="field"><span>完成后的审核</span><select aria-label={`${scene.label} 审核方式`} value={value.review_mode} onChange={(event) => onChange({ ...value, review_mode: event.target.value as ScenePolicy['review_mode'] })}>
        <option value="manual">人工审核</option><option value="llm">LLM 审核</option><option value="none">不审核，验证通过后自动发布</option>
      </select></label>
      {value.review_mode === 'llm' ? <div className="inline-form">
        <label className="field"><span>最多自动返修轮数</span><input aria-label={`${scene.label} 最多自动返修轮数`} type="number" min={0} step={1} value={value.max_revision_rounds} onChange={(event) => onChange({ ...value, max_revision_rounds: Number(event.target.value) })} /></label>
        <label className="field"><span>达到上限后</span><select aria-label={`${scene.label} 达到上限后`} value={value.on_limit} onChange={(event) => onChange({ ...value, on_limit: event.target.value as ScenePolicy['on_limit'] })}>
          <option value="manual">转人工审核</option><option value="stop">停止任务</option>
        </select></label>
        <p className="muted">审核使用下方「LLM 审核」的配置顺序。要求修改后自动返修并重审，整个循环沿用本项审核规则。</p>
      </div> : null}
    </> : null}
  </section>;
};

const ProfileDialog = ({ profile, configuration, onSave, onCancel }: {
  profile: CLIProfile; configuration: LLMConfiguration; onSave: (profile: CLIProfile) => void; onCancel: () => void;
}) => {
  const [draft, setDraft] = useState(profile);
  const [args, setArgs] = useState(profile.extra_args.join('\n'));
  const command = useMemo<CLICommand>(() => ({
    adapter: draft.adapter, command: draft.command, model: draft.model, effort: draft.effort,
    extra_args: args.split('\n').filter((value) => value.trim() !== ''),
  }), [draft.adapter, draft.command, draft.model, draft.effort, args]);
  const [previewCommand, setPreviewCommand] = useState(command);
  useEffect(() => {
    const timer = window.setTimeout(() => setPreviewCommand(command), 250);
    return () => window.clearTimeout(timer);
  }, [command]);
  const candidate = { ...draft, extra_args: command.extra_args };
  const type = configuration.cli_types.find((item) => item.id === draft.adapter)!;
  const preview = useQuery({ queryKey: ['llm-command-preview', previewCommand], queryFn: () => llmConfigApi.preview(previewCommand),
    staleTime: 'static', enabled: !!previewCommand.command.trim() && !!previewCommand.model.trim(), retry: false });
  const canApply = !!draft.name.trim() && draft.timeout_seconds > 0
    && command === previewCommand && !!preview.data && !preview.isFetching && !preview.error;
  useEffect(() => {
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') onCancel(); };
    window.addEventListener('keydown', escape);
    return () => window.removeEventListener('keydown', escape);
  }, [onCancel]);
  return <div className="llm-dialog-backdrop"><div role="dialog" aria-modal="true" aria-labelledby="llm-profile-title" className="llm-dialog">
    <h2 id="llm-profile-title">配置参数</h2>
    <form onSubmit={(event) => { event.preventDefault(); if (canApply) onSave(candidate); }}>
      <div className="llm-profile-fields">
        <label className="field"><span>配置名称</span><input autoFocus required value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} /></label>
        <label className="field"><span>CLI 类型</span><select value={draft.adapter} onChange={(event) => {
          const defaults = configuration.cli_types.find((item) => item.id === event.target.value)!.defaults;
          setDraft({ ...defaults, id: draft.id, name: draft.name }); setArgs('');
        }}>{configuration.cli_types.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
        <label className="field"><span>CLI 命令 / 可执行文件路径</span><input required value={draft.command} onChange={(event) => setDraft({ ...draft, command: event.target.value })} /></label>
        <label className="field"><span>Model</span><input required value={draft.model} onChange={(event) => setDraft({ ...draft, model: event.target.value })} /></label>
        <label className="field"><span>Effort</span><select value={draft.effort} onChange={(event) => setDraft({ ...draft, effort: event.target.value })}>{type.efforts.map((effort) => <option key={effort} value={effort}>{effort}</option>)}</select></label>
        <label className="field"><span>超时（秒）</span><input required type="number" min={0.001} step="any" value={draft.timeout_seconds} onChange={(event) => setDraft({ ...draft, timeout_seconds: Number(event.target.value) })} /></label>
      </div>
      <label className="field"><span>额外参数（每行一个参数或参数值）</span><textarea rows={3} value={args} onChange={(event) => setArgs(event.target.value)} placeholder={'--some-option\noption-value'} /></label>
      <p className="muted">认证沿用 CLI 本地登录。输出协议、Model 和 Effort 由表单管理。</p>
      <div aria-live="polite"><h3>最终命令预览</h3>{preview.data ? <>
        <span className="muted">新会话</span><pre className="code-block">{preview.data.new}</pre>
        <span className="muted">Resume</span><pre className="code-block">{preview.data.resume}</pre>
      </> : <p className="muted">填写命令和模型后显示预览。</p>}
      {preview.error ? <p role="alert" className="error">{preview.error.message}</p> : null}</div>
      <div className="section-actions"><button className="secondary" type="button" onClick={onCancel}>取消</button>
        <button type="submit" disabled={!canApply}>应用到草稿</button></div>
    </form>
  </div></div>;
};
