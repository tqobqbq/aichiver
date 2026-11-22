import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowDown, ArrowLeft, Plus, Send } from 'lucide-react';
import { siteAiApi, siteAiKeys } from '@/features/site_ai/api';
import type { SiteAiJob, SiteAiPackageSummary } from '@/features/site_ai/types';
import { CandidateChanges, useCandidateChanges } from '@/features/site_ai/components/CandidateChanges';
import { CursorLoadMore, JsonBlock, PageSection, QueryState, StatusBadge } from '@/shared/components/Console';
import { navigate, SpaLink, useLocation } from '@/shared/lib/navigation';
import { useCursorList } from '@/shared/lib/pagination';
import { useToast } from '@/shared/lib/toast';
import { conversationApi, conversationKeys } from './api';
import { activeStates, conversationHref, sceneLabel, stateLabel, timestamp } from './format';
import { CopyButton, Markdown } from './Markdown';
import { SessionTimeline } from './SessionTimeline';
import type { ConversationDetail, ConversationFilters, ConversationSummary, UserMessage } from './types';

const conversationKey = (item: ConversationSummary) => String(item.conversation_id);
const packageKey = (item: SiteAiPackageSummary) => String(item.id);
const packageIdFromQuery = (query: URLSearchParams) => {
  const value = query.get('package_id');
  return value !== null && /^-?\d+$/.test(value) ? Number(value) : undefined;
};

const useDraft = (key: string) => {
  const [value, setValue] = useState(() => sessionStorage.getItem(key) ?? '');
  useEffect(() => {
    if (value) sessionStorage.setItem(key, value);
    else sessionStorage.removeItem(key);
  }, [key, value]);
  return [value, setValue] as const;
};

const usePackages = () => useCursorList({ queryKey: siteAiKeys.packages, fetchPage: (cursor: string | null) => siteAiApi.packages({ cursor }), itemKey: packageKey });

const PackageSelect = ({ items, value, onChange, all = false }: {
  items: SiteAiPackageSummary[]; value: number | undefined; onChange: (id: number | undefined) => void; all?: boolean;
}) => <label className="field"><span>Package</span><select value={value ?? ''} onChange={event => onChange(event.target.value === '' ? undefined : Number(event.target.value))}>
  <option value="">{all ? '全部 package' : '选择 package'}</option>
  {value !== undefined && !items.some(item => item.id === value) ? <option value={value}>Package #{value}</option> : null}
  {items.map(item => <option key={item.id} value={item.id}>Package #{item.id}{item.id === 0 ? ' · 默认' : ''}{item.has_writer ? ' · 有未结束任务' : ''}</option>)}
</select></label>;

const ConversationList = ({ filters }: { filters: ConversationFilters }) => {
  const packages = usePackages();
  const { query, items } = useCursorList<ConversationSummary, string>({
    queryKey: conversationKeys.list(filters), fetchPage: cursor => conversationApi.list(filters, cursor), itemKey: conversationKey,
    refetchInterval: query => query.state.data?.pages.some(page => page.items.some(item => item.state && (activeStates.has(item.state) || item.state === 'awaiting_review'))) ? 5000 : false,
  });
  const setFilter = (key: keyof ConversationFilters, value: string | number | undefined) => {
    const params = new URLSearchParams(window.location.search);
    if (value === undefined || value === '') params.delete(key);
    else params.set(key, String(value));
    navigate(`/conversations${params.size ? `?${params}` : ''}`);
  };
  const newHref = `/conversations/new${filters.package_id === undefined ? '' : `?package_id=${filters.package_id}`}`;
  return <div className="page-stack conversation-workspace" lang="zh-CN">
    <div className="conversation-page-heading"><p className="muted">选包、生成、修复和审核的完整记录</p><SpaLink className="conversation-button" href={newHref}><Plus size={16} />新开对话</SpaLink></div>
    <PageSection title={filters.package_id === undefined ? '全部对话' : `Package #${filters.package_id} 的对话`} actions={<StatusBadge>{items.length}{query.hasNextPage ? '+' : ''}</StatusBadge>}>
      <div className="conversation-filters">
        <PackageSelect items={packages.items} value={filters.package_id} onChange={value => setFilter('package_id', value)} all />
        <label className="field"><span>状态</span><select value={filters.state ?? ''} onChange={event => setFilter('state', event.target.value)}><option value="">全部状态</option>{['queued', 'draining', 'generating', 'validating', 'awaiting_review', 'publishing', 'succeeded', 'failed', 'cancelled', 'rejected', 'waiting_dependency', 'cancelling'].map(state => <option key={state} value={state}>{stateLabel(state)}</option>)}</select></label>
        <label className="field"><span>当前阶段</span><select value={filters.scene ?? ''} onChange={event => setFilter('scene', event.target.value)}><option value="">全部阶段</option>{['discovery', 'initial_generation', 'manual_repair', 'runtime_diagnosis', 'validation_repair', 'review_revision', 'activation_repair', 'review'].map(scene => <option key={scene} value={scene}>{sceneLabel(scene)}</option>)}</select></label>
      </div>
      {packages.query.error ? <p className="muted">Package 列表读取失败，仍可查看当前筛选的对话。</p> : null}
      <CursorLoadMore query={packages.query} label="加载更多 package" />
      <QueryState query={query} empty={!items.length} emptyLabel="暂无符合条件的对话">
        <div className="conversation-list">{items.map(item => <SpaLink key={item.conversation_id} className="conversation-list-row" href={conversationHref(item.conversation_id, filters.package_id)}>
          <div className="conversation-list-main"><strong>{item.title}</strong><p>{item.preview || '尚无模型回复'}</p><small>{item.package_id === null ? '待选包' : `Package #${item.package_id}`}{item.apex_hostname ? ` · ${item.apex_hostname}` : ''} · {item.source === 'automatic' ? '自动触发' : '人工触发'} · {sceneLabel(item.scene)}{item.provider ? ` · ${item.provider}` : ''}{item.model ? ` / ${item.model}` : ''}</small></div>
          <div className="conversation-list-meta"><StatusBadge status={item.state}>{stateLabel(item.state)}</StatusBadge><time>{timestamp(item.updated_at)}</time></div>
        </SpaLink>)}</div><CursorLoadMore query={query} label="加载更多对话" />
      </QueryState>
    </PageSection>
  </div>;
};

const NewConversation = ({ initialPackageId }: { initialPackageId: number | undefined }) => {
  const packages = usePackages();
  const [packageId, setPackageId] = useState(initialPackageId);
  const [instruction, setInstruction] = useDraft(`conversation:new:${initialPackageId ?? 'all'}`);
  const { pushError } = useToast();
  const queryClient = useQueryClient();
  const selected = packages.items.find(item => item.id === packageId);
  const mutation = useMutation({
    mutationFn: (text: string) => conversationApi.create(packageId!, text),
    onSuccess: (receipt, text) => {
      setInstruction(current => current.trim() === text ? '' : current);
      void queryClient.invalidateQueries({ queryKey: conversationKeys.lists });
      void queryClient.invalidateQueries({ queryKey: siteAiKeys.packages });
      navigate(conversationHref(receipt.conversation_id, initialPackageId));
    },
    onError: error => { pushError('无法新开对话', error); void packages.query.refetch(); },
  });
  return <div className="page-stack conversation-workspace" lang="zh-CN">
    <SpaLink className="conversation-back" href={conversationHref(null, initialPackageId)}><ArrowLeft size={15} />返回对话列表</SpaLink>
    <PageSection title="新开对话"><form className="conversation-new-form" onSubmit={event => {
      event.preventDefault();
      if (packageId !== undefined && instruction.trim() && !mutation.isPending && !selected?.has_writer) mutation.mutate(instruction.trim());
    }}>
      <QueryState query={packages.query} empty={!packages.items.length && packageId === undefined} emptyLabel="暂无 package">
        <PackageSelect items={packages.items} value={packageId} onChange={setPackageId} /><CursorLoadMore query={packages.query} label="加载更多 package" />
      </QueryState>
      <label className="field"><span>你的要求</span><textarea autoFocus aria-label="新对话内容" value={instruction} onChange={event => setInstruction(event.target.value)} placeholder="描述需求，或询问这个 package 的行为…" /></label>
      <p className="muted">使用当前 package 的代码和知识，不带入旧会话消息。宿主等待当前运行调用结束后，才启动模型。</p>
      {selected?.has_writer ? <p role="status" className="notice">此 package 有未结束任务，请回到原对话完成任务后再发送。输入已保留。</p> : null}
      <div className="conversation-new-footer"><SpaLink href="/site-ai">新站点：前往选包 / 生成</SpaLink><button type="submit" disabled={packageId === undefined || !instruction.trim() || mutation.isPending || selected?.has_writer}><Send size={16} />{mutation.isPending ? '正在提交' : '创建并发送'}</button></div>
    </form></PageSection>
  </div>;
};

const Transcript = ({ children }: { children: ReactNode }) => {
  const viewport = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const [unread, setUnread] = useState(false);
  useEffect(() => {
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      if (!viewport.current) return;
      if (following.current) viewport.current.scrollTop = viewport.current.scrollHeight;
      else setUnread(true);
    });
    if (content.current) observer.observe(content.current);
    return () => observer.disconnect();
  }, []);
  return <div className="conversation-transcript-shell">
    <div className="conversation-transcript" ref={viewport} onScroll={() => {
      const element = viewport.current!;
      following.current = element.scrollHeight - element.scrollTop - element.clientHeight < 60;
      if (following.current) setUnread(false);
    }}><div ref={content}>{children}</div></div>
    <button type="button" className="secondary small conversation-latest" onClick={() => {
      following.current = true;
      if (viewport.current) viewport.current.scrollTop = viewport.current.scrollHeight;
      setUnread(false);
    }}><ArrowDown size={14} />{unread ? '有新内容 · 跳到最新' : '跳到最新'}</button>
  </div>;
};

const latestJob = (detail: ConversationDetail) => detail.jobs.reduce<SiteAiJob | null>((latest, job) => latest === null || job.job_id > latest.job_id ? job : latest, null);

const mergeMessages = (previous: UserMessage[], incoming: UserMessage[]) =>
  [...new Map([...previous, ...incoming].map(message => [message.id, message])).values()].sort((left, right) => left.id - right.id);

const useMessages = (detail: ConversationDetail) => {
  const [history, setHistory] = useState(() => ({ items: detail.messages, cursor: detail.messages_next_cursor, hasMore: detail.messages_has_more }));
  useEffect(() => {
    // Keep earlier pages and messages that have moved out of the latest window.
    setHistory(previous => {
      const known = new Set(previous.items.map(message => message.id));
      const gap = detail.messages_has_more && detail.messages.length > 0 && !detail.messages.some(message => known.has(message.id));
      return {
        items: mergeMessages(previous.items, detail.messages),
        cursor: gap ? detail.messages_next_cursor : previous.cursor,
        hasMore: gap || previous.hasMore,
      };
    });
  }, [detail.messages, detail.messages_has_more, detail.messages_next_cursor]);
  const load = useMutation({
    mutationFn: (cursor: string) => conversationApi.messages(detail.conversation_id, cursor),
    onSuccess: (page, cursor) => setHistory(previous => ({
      items: mergeMessages(previous.items, page.items),
      cursor: previous.cursor === cursor ? page.next_cursor : previous.cursor,
      hasMore: previous.cursor === cursor ? page.has_more : previous.hasMore,
    })),
  });
  return { ...history, load };
};

const ConversationBody = ({ detail, reload, packageFilter }: { detail: ConversationDetail; reload: () => Promise<unknown>; packageFilter: number | undefined }) => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [tab, setTab] = useState<'chat' | 'changes' | 'execution'>('chat');
  const [instruction, setInstruction] = useDraft(`conversation:${detail.conversation_id}`);
  const [selectedJobId, setSelectedJobId] = useState<number | null>(null);
  const messages = useMessages(detail);
  const job = latestJob(detail);
  const selectedJob = detail.jobs.find(item => item.job_id === selectedJobId) ?? job;
  const changes = useCandidateChanges(tab === 'changes' ? selectedJob : null);
  const refresh = () => Promise.all([
    reload(), queryClient.invalidateQueries({ queryKey: conversationKeys.lists }),
    queryClient.invalidateQueries({ queryKey: siteAiKeys.jobs }),
    queryClient.invalidateQueries({ queryKey: siteAiKeys.packages }),
  ]);
  const send = useMutation({
    mutationFn: (text: string) => conversationApi.send(detail.conversation_id, {
      instruction: text, expected_job_id: job!.job_id,
      ...(job?.allowed_actions.includes('modify') ? { expected_candidate_commit_oid: job.candidate_commit_oid!, expected_review_epoch: job.claim_epoch } : {}),
    }),
    onSuccess: async (_receipt, text) => { setInstruction(current => current.trim() === text ? '' : current); await refresh(); },
    onError: error => { pushError('消息未发送，输入已保留', error); void reload(); },
  });
  const action = useMutation({
    mutationFn: (name: 'accept' | 'reject' | 'cancel' | 'resume') => name === 'cancel' ? siteAiApi.cancelJob(job!.job_id)
      : name === 'resume' ? siteAiApi.resumeJob(job!.job_id)
        : siteAiApi.reviewJob(job!.job_id, name, job!.candidate_commit_oid!, job!.claim_epoch),
    onSuccess: async () => { pushToast({ kind: 'success', title: '操作已提交' }); await refresh(); },
    onError: error => { pushError('操作未完成', error); void reload(); },
  });
  const busy = send.isPending || action.isPending;
  const canSend = detail.can_send && job !== null && !busy;
  const timeline = [
    ...messages.items.map(message => ({ kind: 'user' as const, id: `user:${message.id}`, at: message.created_at, message })),
    ...detail.sessions.map(session => ({ kind: 'session' as const, id: `session:${session.session_id}`, at: session.started_at ?? '', session })),
  ].sort((left, right) => left.at.localeCompare(right.at));
  const requestAction = (name: 'accept' | 'reject' | 'cancel' | 'resume') => {
    if (name === 'accept' && !window.confirm('接受此候选并开始发布？')) return;
    if (name === 'reject' && !window.confirm('拒绝此候选？')) return;
    action.mutate(name);
  };
  return <div className="page-stack conversation-workspace" lang="zh-CN">
    <div className="conversation-page-heading"><SpaLink className="conversation-back" href={conversationHref(null, packageFilter)}><ArrowLeft size={15} />返回对话列表</SpaLink><SpaLink className="conversation-button secondary" href={`/conversations/new${detail.package_id === null ? '' : `?package_id=${detail.package_id}`}`}><Plus size={16} />新开对话</SpaLink></div>
    <section className="page-section conversation-detail">
      <header className="conversation-detail-heading"><div><h2>{detail.title}</h2><p className="muted">{detail.package_id === null ? '待选包' : `Package #${detail.package_id}`}{detail.apex_hostname ? ` · ${detail.apex_hostname}` : ''} · {detail.source === 'automatic' ? '自动触发' : '人工触发'}{detail.provider ? ` · ${detail.provider}` : ''}{detail.model ? ` / ${detail.model}` : ''}</p></div><StatusBadge status={detail.state}>{stateLabel(detail.state)}</StatusBadge></header>
      <div className="review-tabs" role="tablist" aria-label="对话详情">{([{ id: 'chat', label: '对话' }, { id: 'changes', label: '改动' }, { id: 'execution', label: '执行详情' }] as const).map(item => <button key={item.id} type="button" role="tab" id={`conversation-tab-${item.id}`} aria-selected={tab === item.id} aria-controls={`conversation-panel-${item.id}`} onClick={() => setTab(item.id)}>{item.label}</button>)}</div>
      <div role="tabpanel" id={`conversation-panel-${tab}`} aria-labelledby={`conversation-tab-${tab}`} className="conversation-tab-content">
        {tab === 'chat' ? <>
          {messages.hasMore ? <button className="secondary load-more" type="button" disabled={messages.load.isPending} onClick={() => messages.load.mutate(messages.cursor!)}>加载更早消息</button> : null}
          {messages.load.error ? <p role="alert" className="error">加载历史消息失败：{messages.load.error.message}</p> : null}
          <Transcript>{timeline.length ? timeline.map(entry => entry.kind === 'user' ? <article key={entry.id} className="conversation-message user-message"><header><strong>你</strong><time>{timestamp(entry.message.created_at)}</time><CopyButton text={entry.message.content} /></header><Markdown>{entry.message.content}</Markdown></article> : <SessionTimeline key={entry.id} conversationId={detail.conversation_id} session={entry.session} initiallyOpen={entry.session.phase !== 'review'} />) : <p className="state">等待开始对话</p>}</Transcript>
          {detail.state === 'draining' ? <p className="notice" role="status">宿主正在等待 package 当前调用完成，模型尚未开始本轮工作。</p> : null}
          {job?.review_owner === 'human' ? <p className="notice">本轮已完成，候选等待审核。你可以接受、拒绝，或继续提出修改。</p> : null}
          {job?.review_owner === 'automatic' ? <p className="notice" role="status">自动审核正在执行，结束后可以继续发送。</p> : null}
          {job?.resolution && ['failed', 'cancelled', 'rejected'].includes(job.state) ? <p className="notice" role="status">{job.resolution}</p> : null}
          <form className="conversation-composer" onSubmit={event => { event.preventDefault(); if (canSend && instruction.trim()) send.mutate(instruction.trim()); }}>
            <label htmlFor="conversation-reply">继续对话</label><textarea id="conversation-reply" value={instruction} onChange={event => setInstruction(event.target.value)} placeholder="补充要求，或询问这个 package…" onKeyDown={event => { if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') { event.preventDefault(); if (canSend && instruction.trim()) send.mutate(instruction.trim()); } }} />
            <div className="conversation-composer-footer"><span role="status">{detail.can_send ? '沿用当前会话 · Ctrl / ⌘ + Enter 发送' : detail.busy_reason || '当前任务未结束，输入保留为草稿。'}</span><button type="submit" disabled={!canSend || !instruction.trim()}><Send size={15} />{send.isPending ? '正在提交' : '发送'}</button></div>
          </form>
        </> : tab === 'changes' ? <>
          {detail.jobs.length > 1 ? <label className="field conversation-job-select"><span>工作流记录</span><select value={selectedJob?.job_id ?? ''} onChange={event => setSelectedJobId(Number(event.target.value))}>{detail.jobs.map(item => <option key={item.job_id} value={item.job_id}>#{item.job_id} · {sceneLabel(item.generation_scene)} · {stateLabel(item.state)}</option>)}</select></label> : null}
          <CandidateChanges changes={changes} />
        </> : <div className="conversation-executions">
          {detail.waiting_calls.length ? <details open className="detail-section"><summary>等待中的 package 调用</summary><JsonBlock value={detail.waiting_calls} /></details> : null}
          {detail.jobs.map(item => <details key={item.job_id} className="detail-section"><summary>任务 #{item.job_id} · {sceneLabel(item.generation_scene)} · {stateLabel(item.state)}</summary>{item.resolution ? <Markdown>{item.resolution}</Markdown> : null}<JsonBlock value={item} /></details>)}
          {detail.sessions.map(session => <SessionTimeline key={session.session_id} conversationId={detail.conversation_id} session={session} raw initiallyOpen={false} />)}
        </div>}
      </div>
      {job?.allowed_actions.some(name => name !== 'modify') ? <div className="conversation-actions">
        {job.allowed_actions.includes('accept') ? <button type="button" disabled={busy || Boolean(changes.readError)} onClick={() => requestAction('accept')}>接受并发布</button> : null}
        {job.allowed_actions.includes('reject') ? <button type="button" className="secondary" disabled={busy} onClick={() => requestAction('reject')}>拒绝候选</button> : null}
        {job.allowed_actions.includes('cancel') ? <button type="button" className="secondary" disabled={busy} onClick={() => requestAction('cancel')}>取消执行</button> : null}
        {job.allowed_actions.includes('resume') ? <button type="button" className="secondary" disabled={busy} onClick={() => requestAction('resume')}>{job.operation === 'select' ? '重新执行选包' : '恢复失败任务'}</button> : null}
      </div> : null}
    </section>
  </div>;
};

const Conversation = ({ id, packageFilter }: { id: number; packageFilter: number | undefined }) => {
  const detail = useQuery({
    queryKey: conversationKeys.detail(id), queryFn: () => conversationApi.detail(id),
    refetchInterval: query => {
      const state = query.state.data?.state;
      return state && (activeStates.has(state) || state === 'awaiting_review') ? 2500 : false;
    },
    refetchOnWindowFocus: 'always',
  });
  return <QueryState query={detail} refreshing={false}>{detail.data ? <ConversationBody key={id} detail={detail.data} reload={detail.refetch} packageFilter={packageFilter} /> : null}</QueryState>;
};

export const ConversationsPage = () => {
  const location = useLocation();
  const packageId = packageIdFromQuery(location.searchParams);
  if (location.pathname === '/conversations/new') return <NewConversation key={packageId ?? 'all'} initialPackageId={packageId} />;
  const match = location.pathname.match(/^\/conversations\/(-?\d+)$/);
  if (match) return <Conversation key={match[1]} id={Number(match[1])} packageFilter={packageId} />;
  if (location.pathname !== '/conversations') return <PageSection title="对话地址无效"><SpaLink href="/conversations">返回全部对话</SpaLink></PageSection>;
  return <ConversationList filters={{ package_id: packageId, state: location.searchParams.get('state') || undefined, scene: location.searchParams.get('scene') || undefined }} />;
};
