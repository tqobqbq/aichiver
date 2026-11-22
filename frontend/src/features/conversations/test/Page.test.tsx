import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ConversationsPage } from '../Page';
import { conversationApi, conversationKeys } from '../api';
import type { AuditEvent, AuditSession, ConversationDetail, ConversationSummary } from '../types';
import { displayBlocks } from '../SessionTimeline';
import { siteAiApi } from '@/features/site_ai/api';
import type { SiteAiJobDetail } from '@/features/site_ai/types';
import { ToastProvider } from '@/shared/lib/toast';
import { navigate } from '@/shared/lib/navigation';

const summary = (overrides: Partial<ConversationSummary> = {}): ConversationSummary => ({
  conversation_id: 3, title: '修复分页', package_id: 12, apex_hostname: 'forum.example',
  source: 'manual', state: 'succeeded', scene: 'manual_repair', updated_at: '2026-11-06T10:00:00Z',
  provider: 'codex', model: 'gpt-test', preview: '已修复分页遗漏。', ...overrides,
});
const job = (overrides: Partial<SiteAiJobDetail> = {}): SiteAiJobDetail => ({
  llm_job_id: null,
  job_id: 7, conversation_id: 3, apex_domain_id: null, target_package_id: 12, wait_for_apex_id: null,
  operation: 'repair', state: 'succeeded', review_instruction: null, candidate_commit_oid: null,
  claim_epoch: 2, generation_scene: 'manual_repair', review_rounds: 0, manual_review_required: false,
  review_owner: null, resumable: false, apex_bindings: [], resolution: null, allowed_actions: [], runtime_error: null,
  ...overrides,
});
const session = (overrides: Partial<AuditSession> = {}): AuditSession => ({
  llm_job_id: 11,
  session_id: 'job-7-authoring-abc', job_id: 7, phase: 'authoring', scene: 'manual_repair', state: 'completed',
  provider: 'codex', model: 'gpt-test', started_at: '2026-11-06T10:00:01Z', updated_at: '2026-11-06T10:00:05Z',
  event_bytes: 100, files: [{ name: 'request-1-1.json', size: 20 }], usage: { input_tokens: 10 }, ...overrides,
});
const detail = (overrides: Partial<ConversationDetail> = {}): ConversationDetail => ({
  ...summary(), jobs: [job()], messages: [{ id: 1, job_id: 7, content: '请修复分页遗漏。', created_at: '2026-11-06T10:00:00Z' }],
  messages_has_more: false, messages_next_cursor: null, sessions: [], can_send: true, busy_reason: null, waiting_calls: [], ...overrides,
});
const event = (overrides: Partial<AuditEvent> = {}): AuditEvent => ({
  id: 'event-1', offset: 0, next_offset: 100, created_at: '2026-11-06T10:00:02Z', turn: 1,
  phase: 'authoring', scene: 'manual_repair', type: 'item.completed',
  blocks: [{ kind: 'message', role: 'assistant', text: '已修复 **分页遗漏**。' }], raw: { type: 'item.completed' }, ...overrides,
});
const clients: QueryClient[] = [];
const setup = (path = '/conversations/3') => {
  window.history.replaceState(null, '', path);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
  clients.push(client);
  const result = render(<QueryClientProvider client={client}><ToastProvider><ConversationsPage /></ToastProvider></QueryClientProvider>);
  return { client, ...result };
};

beforeEach(() => {
  sessionStorage.clear();
  vi.stubGlobal('scrollTo', vi.fn());
  vi.spyOn(conversationApi, 'detail').mockResolvedValue(detail());
  vi.spyOn(conversationApi, 'list').mockResolvedValue({ items: [summary()], has_more: false, next_cursor: null });
  vi.spyOn(conversationApi, 'events').mockResolvedValue({ items: [event()], offset: 0, next_offset: 100, has_more: false, active: false });
  vi.spyOn(siteAiApi, 'packages').mockResolvedValue({ items: [{ id: 12, frontend_name: null, status: 'ready', has_writer: false, runtime_paused: false, current_commit_oid: 'abc', current_binding_count: 1, pending_binding_count: 0 }], has_more: false, next_cursor: null });
});
afterEach(() => { cleanup(); clients.splice(0).forEach(client => client.clear()); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe('conversation console', () => {
  it('shows actual automatic input in chat and keeps the command visible when output is collapsed', async () => {
    vi.mocked(conversationApi.detail).mockResolvedValue(detail({ source: 'automatic', messages: [], sessions: [session()] }));
    vi.mocked(conversationApi.events).mockResolvedValue({ items: [
      event({ id: 'prompt', type: 'llm_request_prepared', blocks: [{ kind: 'prompt', role: 'user', text: '保留完整原文\n只修复分页', prompt_kind: 'delta', attempt: 2, resumed: true }] }),
      event({ id: 'tool', blocks: [{ kind: 'tool', name: 'command_execution', input: 'python check.py', output: 'checked', status: 'completed' }] }),
    ], offset: 0, next_offset: 100, has_more: false, active: false });
    setup();
    expect(await screen.findByText('输入 Prompt')).toBeVisible();
    expect(screen.getByText(/续接输入.*第 2 次尝试/)).toBeVisible();
    expect(screen.getByText(/保留完整原文/)).toBeVisible();
    expect(screen.getByText('终端')).toBeVisible();
    expect(screen.getAllByText('python check.py').some(node => node.closest('summary'))).toBe(true);
  });

  it('filters the global list by package and retains the filter when entering a conversation', async () => {
    setup('/conversations');
    const user = userEvent.setup();
    expect(await screen.findByText('修复分页')).toBeVisible();
    await user.selectOptions(screen.getByLabelText('Package'), '12');
    await waitFor(() => expect(conversationApi.list).toHaveBeenCalledWith({ package_id: 12, state: undefined, scene: undefined }, null));
    expect(window.location.search).toBe('?package_id=12');
    await user.click(screen.getByRole('link', { name: /修复分页/ }));
    expect(await screen.findByLabelText('继续对话')).toBeVisible();
    expect(window.location.pathname).toBe('/conversations/3');
    expect(screen.getByRole('link', { name: '返回对话列表' })).toHaveAttribute('href', '/conversations?package_id=12');
  });

  it('keeps drafts while the host drains and enables sending only after the task finishes', async () => {
    vi.mocked(conversationApi.detail).mockResolvedValue(detail({ state: 'draining', can_send: false, busy_reason: '等待 package 运行结束', jobs: [job({ state: 'draining', allowed_actions: ['cancel'] })] }));
    const send = vi.spyOn(conversationApi, 'send').mockResolvedValue({ conversation_id: 3, job_id: 8, state: 'queued' });
    const { client } = setup();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText('继续对话'), '解释一下刚才的改动');
    expect(screen.getByRole('button', { name: '发送' })).toBeDisabled();
    expect(screen.getByText('宿主正在等待 package 当前调用完成，模型尚未开始本轮工作。')).toBeVisible();
    expect(send).not.toHaveBeenCalled();
    vi.mocked(conversationApi.detail).mockResolvedValue(detail());
    await act(() => client.invalidateQueries({ queryKey: conversationKeys.detail(3), exact: true }));
    expect(screen.getByLabelText('继续对话')).toHaveValue('解释一下刚才的改动');
    await user.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledWith(3, { instruction: '解释一下刚才的改动', expected_job_id: 7 }));
  });

  it('uses the candidate identity when continuing a human review without publishing', async () => {
    vi.mocked(conversationApi.detail).mockResolvedValue(detail({ state: 'awaiting_review', jobs: [job({ state: 'awaiting_review', review_owner: 'human', candidate_commit_oid: 'candidate-7', allowed_actions: ['modify', 'accept', 'reject'] })] }));
    const send = vi.spyOn(conversationApi, 'send').mockResolvedValue({ conversation_id: 3, job_id: 7, state: 'queued' });
    const publish = vi.spyOn(siteAiApi, 'reviewJob');
    setup();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText('继续对话'), '再处理空列表');
    await user.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledWith(3, { instruction: '再处理空列表', expected_job_id: 7, expected_candidate_commit_oid: 'candidate-7', expected_review_epoch: 2 }));
    expect(publish).not.toHaveBeenCalled();
  });

  it('retains text entered during submission and prevents accidental loss of the next draft', async () => {
    let finish!: (value: { conversation_id: number; job_id: number; state: 'queued' }) => void;
    vi.spyOn(conversationApi, 'send').mockReturnValue(new Promise(resolve => { finish = resolve; }));
    setup();
    const user = userEvent.setup();
    const input = await screen.findByLabelText('继续对话');
    await user.type(input, '第一条');
    await user.click(screen.getByRole('button', { name: '发送' }));
    await user.clear(input);
    await user.type(input, '稍后再发的草稿');
    await act(async () => finish({ conversation_id: 3, job_id: 8, state: 'queued' }));
    expect(input).toHaveValue('稍后再发的草稿');
  });

  it('reads only new event bytes and merges tool start/result updates', async () => {
    vi.mocked(conversationApi.detail).mockResolvedValue(detail({ sessions: [session()] }));
    const started = event({ blocks: [{ kind: 'tool', tool_id: 'call-1', name: 'shell', input: 'pytest -q', status: 'running' }] });
    const finished = event({ id: 'event-2', offset: 100, next_offset: 200, blocks: [{ kind: 'tool', tool_id: 'call-1', name: 'shell', output: '4 passed', status: 'completed' }] });
    vi.mocked(conversationApi.events).mockResolvedValueOnce({ items: [started], offset: 0, next_offset: 100, has_more: false, active: false }).mockResolvedValue({ items: [finished], offset: 100, next_offset: 200, has_more: false, active: false });
    const { client } = setup();
    expect(await screen.findByText('shell')).toBeVisible();
    await act(() => client.invalidateQueries({ queryKey: conversationKeys.events(3, 'job-7-authoring-abc'), exact: true }));
    expect(conversationApi.events).toHaveBeenLastCalledWith(3, 'job-7-authoring-abc', 100);
    expect(screen.getAllByText('shell')).toHaveLength(1);
    await userEvent.setup().click(screen.getByText('shell'));
    expect(screen.getByText('pytest -q', { selector: 'pre' })).toBeVisible();
    expect(screen.getByText('4 passed')).toBeVisible();
  });

  it('automatically loads the later page before presenting a completed session as current', async () => {
    vi.mocked(conversationApi.detail).mockResolvedValue(detail({ sessions: [session({ event_bytes: 200 })] }));
    vi.mocked(conversationApi.events)
      .mockResolvedValueOnce({ items: [event({ blocks: [{ kind: 'tool', tool_id: 'call-1', name: 'shell', input: 'check', status: 'running' }] })], offset: 0, next_offset: 100, has_more: true, active: false })
      .mockResolvedValue({ items: [event({ id: 'result', offset: 100, next_offset: 200, blocks: [{ kind: 'tool', tool_id: 'call-1', output: 'done', status: 'completed' }] })], offset: 100, next_offset: 200, has_more: false, active: false });
    setup();
    expect(await screen.findByText('已显示全部记录')).toBeVisible();
    expect(conversationApi.events).toHaveBeenLastCalledWith(3, 'job-7-authoring-abc', 100);
    expect(screen.queryByText('执行中')).not.toBeInTheDocument();
    expect(screen.getByText('完成')).toBeVisible();
  });

  it('loads earlier user messages and retains them when the latest window refreshes', async () => {
    const recent = { id: 60, job_id: 7, content: '最近的消息', created_at: '2026-11-06T10:00:00Z' };
    vi.mocked(conversationApi.detail).mockResolvedValue(detail({ messages: [recent], messages_has_more: true, messages_next_cursor: 'older-60' }));
    const older = vi.spyOn(conversationApi, 'messages').mockResolvedValue({ items: [{ id: 1, job_id: 1, content: '更早的用户消息', created_at: '2026-11-06T09:00:00Z' }], has_more: false, next_cursor: null });
    const { client } = setup();
    await userEvent.setup().click(await screen.findByRole('button', { name: '加载更早消息' }));
    expect(await screen.findByText('更早的用户消息')).toBeVisible();
    expect(older).toHaveBeenCalledWith(3, 'older-60');
    vi.mocked(conversationApi.detail).mockResolvedValue(detail({ messages: [{ ...recent, id: 61, content: '新的消息' }], messages_has_more: true, messages_next_cursor: 'older-61' }));
    await act(() => client.invalidateQueries({ queryKey: conversationKeys.detail(3), exact: true }));
    expect(screen.getByText('更早的用户消息')).toBeVisible();
    expect(screen.getByText('最近的消息')).toBeVisible();
    expect(await screen.findByText('新的消息')).toBeVisible();
  });

  it('creates an independent conversation for the selected package', async () => {
    const create = vi.spyOn(conversationApi, 'create').mockResolvedValue({ conversation_id: 3, job_id: 8, state: 'queued' });
    setup('/conversations/new?package_id=12');
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText('新对话内容'), '解释站点结构');
    await user.click(screen.getByRole('button', { name: '创建并发送' }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(12, '解释站点结构'));
    expect(await screen.findByLabelText('继续对话')).toBeVisible();
    expect(window.location.pathname).toBe('/conversations/3');
  });

  it('reopens pagination when a later message window no longer overlaps after a long absence', async () => {
    const { client } = setup();
    await screen.findByText('请修复分页遗漏。');
    const messages = vi.spyOn(conversationApi, 'messages').mockResolvedValue({ items: [{ id: 40, job_id: 7, content: '离线期间的中间消息', created_at: '2026-11-06T10:10:00Z' }], has_more: false, next_cursor: null });
    vi.mocked(conversationApi.detail).mockResolvedValue(detail({ messages: [{ id: 100, job_id: 7, content: '离线后的最新消息', created_at: '2026-11-06T11:00:00Z' }], messages_has_more: true, messages_next_cursor: 'before-100' }));
    await act(() => client.invalidateQueries({ queryKey: conversationKeys.detail(3), exact: true }));
    await userEvent.setup().click(await screen.findByRole('button', { name: '加载更早消息' }));
    expect(messages).toHaveBeenCalledWith(3, 'before-100');
    expect(await screen.findByText('离线期间的中间消息')).toBeVisible();
    expect(screen.getByText('请修复分页遗漏。')).toBeVisible();
  });

  it('does not start a new conversation when the package already has a writer', async () => {
    vi.mocked(siteAiApi.packages).mockResolvedValue({ items: [{ id: 12, frontend_name: null, status: 'modifying', has_writer: true, runtime_paused: false, current_commit_oid: 'abc', current_binding_count: 1, pending_binding_count: 0 }], has_more: false, next_cursor: null });
    const create = vi.spyOn(conversationApi, 'create');
    setup('/conversations/new?package_id=12');
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText('新对话内容'), '修改脚本');
    expect(await screen.findByText(/此 package 有未结束任务/)).toBeVisible();
    expect(screen.getByRole('button', { name: '创建并发送' })).toBeDisabled();
    expect(create).not.toHaveBeenCalled();
  });

  it('does not execute Markdown HTML or create unsafe links', async () => {
    vi.mocked(conversationApi.detail).mockResolvedValue(detail({ sessions: [session()] }));
    vi.mocked(conversationApi.events).mockResolvedValue({ items: [event({ blocks: [{ kind: 'message', text: '<script>alert(1)</script>\n\n[unsafe](javascript:alert(1))\n\n**安全正文**' }] })], offset: 0, next_offset: 100, has_more: false, active: false });
    const { container } = setup();
    expect(await screen.findByText('安全正文')).toBeVisible();
    expect(container.querySelector('script')).toBeNull();
    expect(screen.getByText('unsafe').getAttribute('href')).not.toMatch(/^javascript:/);
  });

  it('keeps protocol noise in execution details while explaining lost provider context in chat', async () => {
    vi.mocked(conversationApi.detail).mockResolvedValue(detail({ sessions: [session()] }));
    vi.mocked(conversationApi.events).mockResolvedValue({ items: [
      event({ blocks: [{ kind: 'status', name: 'thread.started', text: 'thread.started' }] }),
      event({ id: 'usage', blocks: [{ kind: 'status', name: 'llm_usage', text: 'llm_usage' }] }),
      event({ id: 'reset', blocks: [{ kind: 'status', name: 'conversation_context_reset', text: 'conversation_context_reset' }] }),
    ], offset: 0, next_offset: 100, has_more: false, active: false });
    setup();
    expect(await screen.findByText(/未继承原 provider 会话历史/)).toBeVisible();
    expect(screen.queryByText('thread.started')).not.toBeInTheDocument();
    expect(screen.queryByText('llm_usage')).not.toBeInTheDocument();
    expect(screen.getByText('已显示全部记录')).toBeVisible();
    expect(screen.queryByText(/字节/)).not.toBeInTheDocument();
  });

  it('restores drafts when navigating away and back to a conversation', async () => {
    setup();
    fireEvent.change(await screen.findByLabelText('继续对话'), { target: { value: '保留这条草稿' } });
    act(() => navigate('/conversations'));
    await screen.findByText('修复分页');
    act(() => navigate('/conversations/3'));
    expect(await screen.findByLabelText('继续对话')).toHaveValue('保留这条草稿');
  });
});

it('keeps same-named tool identifiers separate between turns', () => {
  const items = displayBlocks([event({ blocks: [{ kind: 'tool', tool_id: 'item_0', name: 'shell', input: 'first' }] }), event({ id: 'second', turn: 2, blocks: [{ kind: 'tool', tool_id: 'item_0', name: 'shell', input: 'second' }] })]);
  expect(items.map(item => item.input)).toEqual(['first', 'second']);
});

it('updates a provider message in place instead of duplicating each item event', () => {
  const items = displayBlocks([
    event({ blocks: [{ kind: 'message', message_id: 'msg_1', text: '正在检查' }] }),
    event({ id: 'next', blocks: [{ kind: 'message', message_id: 'msg_1', text: '检查完成，已修复分页。' }] }),
  ]);
  expect(items).toHaveLength(1);
  expect(items[0].text).toBe('检查完成，已修复分页。');
});

it('deduplicates exact Claude blocks while keeping distinct role, position and source content', () => {
  const base = { kind: 'message', role: 'assistant', message_id: 'm', block_index: 0, text: 'one' } as const;
  const blocks = [base, { ...base }, { ...base, text: 'two' }, { ...base, role: 'user' as const },
    { ...base, block_index: 1 }, { ...base, source_text: '{"reason":"one"}' }];
  const items = displayBlocks(blocks.map((block, i) => event({ id: String(i), blocks: [block] })));
  expect(items.map(item => item.text)).toEqual(['one', 'two', 'one', 'one', 'one']);
});
