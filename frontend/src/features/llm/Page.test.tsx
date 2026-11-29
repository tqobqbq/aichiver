import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { conversationHref, LLMPage, type MigagentPanelModule } from './Page';
import { navigate } from '@/shared/lib/navigation';
import { ToastProvider } from '@/shared/lib/toast';

const loadRealWorkbench = async (): Promise<MigagentPanelModule> =>
  // @ts-expect-error sibling migagent ES module has no TypeScript declarations
  (await import('../../../../../migagent/src/migagent/static/panel.js')) as MigagentPanelModule;

const loadRealConversations = async (): Promise<MigagentPanelModule> =>
  // @ts-expect-error sibling migagent ES module has no TypeScript declarations
  (await import('../../../../../migagent/src/migagent/static/conversations.js')) as MigagentPanelModule;

const reviewSchema = {
  type: 'object',
  properties: {
    action: {
      type: 'string',
      enum: ['accept', 'modify', 'reject'],
      title: '审核结论',
      'x-enum-labels': {
        accept: '接受并发布 (accept)',
        modify: '要求修改 (modify)',
        reject: '拒绝候选 (reject)',
      },
    },
    reason: { type: 'string', minLength: 1, title: '说明' },
  },
  required: ['action', 'reason'],
};

const configPayload = () => ({
  configuration: {
    profiles: [
      { id: 'default', name: '默认 Codex', adapter: 'codex', transport: 'cli', command: null, model: 'gpt-test', effort: null, extra_args: [], timeout_seconds: 600, upstream_key: null },
      { id: 'fast', name: '轻量模型', adapter: 'openai_responses', transport: 'cli', command: null, model: 'gpt-mini', effort: null, extra_args: [], timeout_seconds: 60, upstream_key: null, base_url: null, api_key_env: null },
      { id: 'human', name: '人工处理', adapter: 'human', transport: 'cli', command: null, model: null, effort: null, extra_args: [], timeout_seconds: 5400, upstream_key: null },
      { id: 'skip', name: '跳过（默认输出）', adapter: 'skip', transport: 'cli', command: null, model: null, effort: null, extra_args: [], timeout_seconds: 5400, upstream_key: null },
    ],
    scenes: {
      review: { profiles: ['skip'], retry_selection: 'same_profile', on_upstream_cooling: 'fallback', session_mode: 'new', retry: { max_retries: 2, initial_delay: 5, multiplier: 1.5, max_delay: 60, jitter_ratio: 0.1 }, skip_output: { action: 'accept', reason: 'Skipped by policy.' } },
      manual_labels: { profiles: ['default'], retry_selection: 'same_profile', on_upstream_cooling: 'fallback', session_mode: 'new', retry: { max_retries: 2, initial_delay: 5, multiplier: 1.5, max_delay: 60, jitter_ratio: 0.1 } },
      auto_labels: { profiles: ['fast'], retry_selection: 'same_profile', on_upstream_cooling: 'fallback', session_mode: 'new', retry: { max_retries: 2, initial_delay: 5, multiplier: 1.5, max_delay: 60, jitter_ratio: 0.1 } },
    },
    scopes: {},
    calls: {},
    concurrency: { total: null, providers: {}, upstreams: {}, scopes: { authoring: 5, labeling: 5 } },
    upstream: { enabled: true, initial_delay: 15, multiplier: 2, max_delay: 300, jitter_ratio: 0.1, honor_retry_after: true, max_retry_after: 600, max_retries: 10, max_consecutive_failures: 10, max_wait_seconds: 1800, timeout_escalation_threshold: 3, timeout_escalation_window_seconds: 300, ramp_up_enabled: true, ramp_up_initial: 2, ramp_up_step: 1 },
    upstream_overrides: {},
  },
  providers: [
    { id: 'codex', label: 'Codex', http: false, builtin: false, transports: ['cli', 'tui'], default_command: 'codex', default_model: 'gpt-test', efforts: ['low', 'high'], supports_approval_policy: true },
    { id: 'openai_responses', label: 'OpenAI Responses', http: true, builtin: false, transports: ['cli'], default_model: 'gpt-mini', efforts: ['low', 'high'], supports_approval_policy: false },
    { id: 'human', label: '人工处理', http: false, builtin: true, transports: ['human'], efforts: [] },
    { id: 'skip', label: '跳过（默认输出）', http: false, builtin: true, transports: ['skip'], efforts: [] },
  ],
  scenes: {
    review: '审核（人工 / LLM / 跳过）',
    manual_labels: '手动批量页面标注',
    auto_labels: '自动抽样页面标注',
  },
  scopes: { authoring: '脚本任务', labeling: '页面标注' },
  scene_meta: {
    review: {
      allows_http: false,
      allows_human: true,
      allows_skip: true,
      session_mode_locked: true,
      extra_title: '自动审核返修上限',
      extra_schema: {
        type: 'object',
        properties: {
          max_revision_rounds: { type: 'integer', title: '最多自动返修轮数' },
          on_limit: { type: 'string', enum: ['human', 'stop'], title: '达到上限后' },
        },
      },
    },
    manual_labels: { allows_http: true, allows_human: false, allows_skip: true, session_mode_locked: true },
    auto_labels: { allows_http: true, allows_human: false, allows_skip: true, session_mode_locked: true },
  },
  scene_extras: { review: { max_revision_rounds: 3, on_limit: 'human' } },
  features: { jobs: false, runs: false, records: false, conversations: true, upstreams: true, total_concurrency: false, call_scene_overrides: true },
});

const callsPayload = (sharedInstructions = 'Label this page.') => ({
  calls: [
    {
      name: 'review',
      label: '审核（人工 / LLM / 跳过）',
      description: '对精确候选 commit 执行审核',
      group: '站点包 · 选包与审核',
      source: 'prompts.py:1',
      has_prompt: true,
      output_mode: 'json',
      execution_mode: 'default',
      has_schema: true,
      output_schema: reviewSchema,
      default_skip_output: { action: 'accept', reason: 'Skipped by policy.' },
      schema_name: null,
      prompt: {
        template: '{instructions}\n\n{facts}',
        fixed: {},
        editable: { instructions: 'Review carefully.' },
        runtime_keys: ['facts'],
        parts: [
          { key: 'instructions', kind: 'editable', default: 'Review carefully.' },
          { key: 'facts', kind: 'runtime', default: null },
        ],
        collapse_blank_lines: true,
      },
      resume: null,
      default_tui_commands: [],
      override: { editable: {}, resume_editable: {}, tui_commands: null },
      has_override: false,
      scene_configured: true,
      effective_scene: 'review',
    },
    {
      name: 'manual_labels',
      label: '手动批量页面标注',
      description: '手动页面标注',
      group: '页面标注',
      source: 'llm_labels.py:1',
      has_prompt: true,
      output_mode: 'json',
      execution_mode: 'default',
      has_schema: true,
      schema_name: null,
      prompt: {
        template: '{instructions}\n{payload}',
        fixed: {},
        editable: { instructions: 'Label this page.' },
        runtime_keys: ['payload'],
        parts: [
          {
            key: 'instructions',
            kind: 'editable',
            default: 'Label this page.',
            shared_owner: 'aichiver.page_label',
            shared_key: 'instructions',
            shared_with: [{ name: 'auto_labels', label: '自动抽样页面标注' }],
          },
          { key: 'payload', kind: 'runtime', default: null },
        ],
        collapse_blank_lines: false,
      },
      resume: null,
      default_tui_commands: [],
      override: {
        editable: sharedInstructions !== 'Label this page.' ? { instructions: sharedInstructions } : {},
        resume_editable: {},
        tui_commands: null,
      },
      has_override: sharedInstructions !== 'Label this page.',
      scene_configured: true,
      effective_scene: 'manual_labels',
    },
    {
      name: 'auto_labels',
      label: '自动抽样页面标注',
      description: '自动页面标注',
      group: '页面标注',
      source: 'llm_labels.py:2',
      has_prompt: true,
      output_mode: 'json',
      execution_mode: 'default',
      has_schema: true,
      schema_name: null,
      prompt: {
        template: '{instructions}\n{payload}',
        fixed: {},
        editable: { instructions: 'Label this page.' },
        runtime_keys: ['payload'],
        parts: [
          {
            key: 'instructions',
            kind: 'editable',
            default: 'Label this page.',
            shared_owner: 'aichiver.page_label',
            shared_key: 'instructions',
            shared_with: [{ name: 'manual_labels', label: '手动批量页面标注' }],
          },
          { key: 'payload', kind: 'runtime', default: null },
        ],
        collapse_blank_lines: false,
      },
      resume: null,
      default_tui_commands: [],
      override: {
        editable: sharedInstructions !== 'Label this page.' ? { instructions: sharedInstructions } : {},
        resume_editable: {},
        tui_commands: null,
      },
      has_override: sharedInstructions !== 'Label this page.',
      scene_configured: true,
      effective_scene: 'auto_labels',
    },
  ],
  stale_overrides: [],
  hooks: [],
});

const metaPayload = () => ({
  title: '全部对话',
  subtitle: '选包、生成、修复和审核的完整记录',
  new_button_label: '新开对话',
  back_label: '返回对话列表',
  empty_label: '暂无符合条件的对话',
  filters: [
    { key: 'package_id', label: 'Package', all_label: '全部 package', options: [], dynamic: true, load_more_label: '加载更多 package' },
    { key: 'state', label: '状态', all_label: '全部状态', options: [{ value: 'succeeded', label: '已完成' }], dynamic: false },
  ],
  create: {
    enabled: true,
    title: '新开对话',
    target_filter_key: 'package_id',
    target_label: 'Package',
    target_placeholder: '选择 package',
    target_busy_notice: '此 package 有未结束任务，输入已保留。',
    instruction_label: '你的要求',
    instruction_placeholder: '描述需求…',
    submit_label: '创建并发送',
    footer_link: { label: '新站点：前往选包 / 生成', href: '/site-ai' },
  },
  tabs: [
    { id: 'chat', label: '对话' },
    { id: 'changes', label: '改动' },
    { id: 'execution', label: '执行详情' },
  ],
});

const summaryItem = (overrides: Record<string, unknown> = {}) => ({
  id: '3',
  title: '修复分页',
  preview: '已修复分页遗漏。',
  state: 'succeeded',
  state_label: '已完成',
  state_tone: 'ok',
  active: false,
  updated_at: '2026-11-06T10:00:00Z',
  meta_parts: ['Package #12', 'forum.example', '人工触发', '手动对话', 'codex / gpt-test'],
  target_id: '12',
  ...overrides,
});

const detailPayload = (overrides: Record<string, unknown> = {}) => ({
  ...summaryItem(),
  messages: [{ id: '1', sort_key: 1, role: 'user', author_label: '你', content: '请修复分页遗漏。', created_at: '2026-11-06T10:00:00Z' }],
  messages_has_more: false,
  messages_next_cursor: null,
  sessions: [],
  notices: [],
  composer: {
    visible: true,
    can_send: true,
    label: '继续对话',
    placeholder: '补充要求…',
    helper_text: '沿用当前会话',
    submit_label: '发送',
    payload_context: { expected_job_id: 7, expected_candidate_commit_oid: 'cand-7', expected_review_epoch: 2 },
  },
  actions: [{ id: 'accept', label: '接受并发布', style: 'primary', confirm: '接受此候选？', disabled_if_changes_error: true, payload: { job_id: 7 } }],
  changes: {
    revisions: [{ id: '7:cand-7', label: '#7 · 手动对话 · 待审核', has_changes: true, commit_label: 'commit cand-7' }],
    default_revision_id: '7:cand-7',
  },
  execution_sections: [],
  ...overrides,
});

const jsonResponse = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));

const clients: QueryClient[] = [];
const setup = (
  path = '/llm',
  loadPanel = loadRealWorkbench,
  loadConversationsPanel: ((baseUrl: string) => Promise<MigagentPanelModule>) | undefined = loadRealConversations,
) => {
  window.history.replaceState(null, '', path);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
  clients.push(client);
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <LLMPage loadPanel={loadPanel} loadConversationsPanel={loadConversationsPanel} />
      </ToastProvider>
    </QueryClientProvider>,
  );
};

const outerPanel = () => {
  const host = screen.getByTestId('migagent-panel-host');
  const panel = host.shadowRoot?.querySelector('.panel');
  if (!panel) throw new Error('expected outer migagent panel');
  return panel as HTMLElement;
};

const innerConversationsPanel = () => {
  const convHost = outerPanel().querySelector('[data-migagent-conversations]');
  const panel = convHost?.shadowRoot?.querySelector('.panel');
  if (!panel) throw new Error('expected inner migagent conversations panel');
  return panel as HTMLElement;
};

beforeEach(() => {
  sessionStorage.clear();
  delete document.documentElement.dataset.theme;
  vi.stubGlobal('scrollTo', vi.fn());
});

afterEach(() => {
  cleanup();
  clients.splice(0).forEach((client) => client.clear());
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete document.documentElement.dataset.theme;
});

describe('unified LLMPage + migagent workbench', () => {
  it('builds deep links under /llm/conversations and syncs route, theme, and unmount', async () => {
    expect(conversationHref()).toBe('/llm/conversations');
    expect(conversationHref(42, 7)).toBe('/llm/conversations/42?package_id=7');

    const destroy = vi.fn();
    const setRoute = vi.fn();
    const setTheme = vi.fn();
    const mount = vi.fn().mockResolvedValue({ destroy, setRoute, setTheme });
    const loadPanel = vi.fn().mockResolvedValue({ mount } satisfies MigagentPanelModule);

    const { unmount } = setup('/llm/conversations/42?package_id=7', loadPanel, undefined);
    await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));
    expect(mount.mock.calls[0][1]).toMatchObject({
      baseUrl: '/api/site-ai/llm-config',
      embedded: true,
      initialTab: 'conversations',
      routeBase: '/llm',
      route: '/llm/conversations/42?package_id=7',
      theme: 'light',
    });

    act(() => navigate('/llm/conversations/new?package_id=7'));
    await waitFor(() => expect(setRoute).toHaveBeenCalledWith('/llm/conversations/new?package_id=7'));

    await act(async () => {
      document.documentElement.dataset.theme = 'dark';
    });
    await waitFor(() => expect(setTheme).toHaveBeenCalledWith('dark'));

    unmount();
    expect(destroy).toHaveBeenCalledTimes(1);
  });

  it('shows an error alert when the unified panel module fails to load', async () => {
    const loadPanel = vi.fn().mockRejectedValue(new Error('network down'));
    setup('/llm', loadPanel, undefined);
    expect(await screen.findByRole('alert')).toHaveTextContent('network down');
  });

  it('defaults to the conversations tab, unifies call policies with prompts, and syncs dark theme across both', async () => {
    let currentConfig = configPayload();
    let sharedInstructions = 'Label this page.';
    const savedConfigCalls: unknown[] = [];
    const savedPromptCalls: unknown[] = [];
    const fetchMock = vi.fn((rawUrl: string, init?: RequestInit) => {
      const url = String(rawUrl);
      if (url.endsWith('/llm-config/api/config') && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body));
        savedConfigCalls.push(body);
        currentConfig = {
          ...currentConfig,
          configuration: body.configuration ?? body,
          scene_extras: body.scene_extras ?? currentConfig.scene_extras,
        };
        return jsonResponse(currentConfig);
      }
      if (url.endsWith('/llm-config/api/config')) return jsonResponse(currentConfig);
      if (url.endsWith('/llm-config/api/calls/manual_labels') && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body));
        savedPromptCalls.push(body);
        if (typeof body.editable?.instructions === 'string') {
          sharedInstructions = body.editable.instructions;
        }
        return jsonResponse(callsPayload(sharedInstructions).calls[1]);
      }
      if (url.endsWith('/llm-config/api/calls')) return jsonResponse(callsPayload(sharedInstructions));
      if (url.endsWith('/llm-config/api/upstreams')) return jsonResponse([]);
      if (url.endsWith('/conversations/api/meta')) return jsonResponse(metaPayload());
      if (url.includes('/conversations/api/filter-options/package_id')) {
        return jsonResponse({ items: [{ value: '12', label: 'Package #12', disabled: false }], has_more: false, next_cursor: null });
      }
      if (url.includes('/conversations/api/conversations?')) return jsonResponse({ items: [summaryItem()], has_more: false, next_cursor: null });
      if (url.endsWith('/conversations/api/conversations')) return jsonResponse({ items: [summaryItem()], has_more: false, next_cursor: null });
      if (url.endsWith('/conversations/api/conversations/3') && (!init?.method || init.method === 'GET')) {
        return jsonResponse(detailPayload({
          sessions: [{
            session_id: 's1', title: '手动对话', subtitle: 'codex · gpt-test', state: 'completed',
            active: false, started_at: '2026-11-06T10:00:01Z', updated_at: '2026-11-06T10:00:05Z',
            event_bytes: 100, files: [], usage: {}, initially_open: true,
          }],
        }));
      }
      if (url.includes('/sessions/s1/events')) {
        return jsonResponse({
          items: [
            { id: 'e1', offset: 0, next_offset: 100, created_at: '2026-11-06T10:00:02Z', turn: 1, attempt: 1, type: 'message', blocks: [{ kind: 'message', role: 'assistant', text: '<script>alert(1)</script>\n\n[unsafe](javascript:alert(1))\n\n**安全正文**' }], raw: {} },
          ],
          offset: 0, next_offset: 100, has_more: false, active: false,
        });
      }
      if (url.includes('/changes/7%3Acand-7/diff')) {
        return jsonResponse({ content: '@@ -1 +1 @@\n-a\n+b\n', offset: 0, content_bytes: 17, total_bytes: 17, base_label: 'base 111' });
      }
      if (url.includes('/changes/7%3Acand-7/files?')) {
        return jsonResponse({ items: [{ path: 'site.py', size: 6 }], offset: 0, total: 1, has_more: false });
      }
      if (url.includes('/changes/7%3Acand-7/files/site.py')) {
        return jsonResponse({ path: 'site.py', content: 'x = 1\n', offset: 0, content_bytes: 6, total_bytes: 6 });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal('fetch', fetchMock);

    setup('/llm');
    await waitFor(() => expect(within(innerConversationsPanel()).getByText('修复分页')).toBeVisible());
    const navUi = within(outerPanel());
    expect(navUi.getByRole('button', { name: '对话' })).toHaveAttribute('aria-pressed', 'true');

    // Open conversation #3 inside the unified LLM tab
    fireEvent.click(within(innerConversationsPanel()).getByText('修复分页'));
    await waitFor(() => expect(window.location.pathname).toBe('/llm/conversations/3'));
    await waitFor(() => expect(within(innerConversationsPanel()).getByText('安全正文')).toBeVisible());
    expect(innerConversationsPanel().querySelector('script')).toBeNull();
    expect(within(innerConversationsPanel()).getByText('unsafe').getAttribute('href')).toBeNull();

    // Open Changes tab
    fireEvent.click(within(innerConversationsPanel()).getByRole('tab', { name: '改动' }));
    await waitFor(() => expect(within(innerConversationsPanel()).getByText('x = 1')).toBeVisible());

    // Switch to unified Calls tab: review call site shows skip default action buttons & review loop extras
    fireEvent.click(navUi.getByRole('button', { name: '调用点 (3)' }));
    await waitFor(() => expect(navUi.getByText('自动审核返修上限')).toBeVisible());
    expect(navUi.getByText('跳过（skip）时的默认行为')).toBeVisible();
    const rejectChoice = navUi.getByRole('button', { name: '拒绝候选 (reject)' });
    fireEvent.click(rejectChoice);
    expect(rejectChoice).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(navUi.getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(savedConfigCalls).toHaveLength(1));
    expect((savedConfigCalls[0] as { configuration: { scenes: { review: { skip_output: { action: string } } } } }).configuration.scenes.review.skip_output.action).toBe('reject');

    // Switch to manual_labels, edit BOTH execution policy and shared prompt, save once
    fireEvent.click(navUi.getByRole('button', { name: /手动批量页面标注/ }));
    await waitFor(() => expect(navUi.getByText('与 自动抽样页面标注 共享')).toBeVisible());
    const promptTextarea = outerPanel().querySelector('textarea[data-shared-ref="aichiver.page_label:instructions"]') as HTMLTextAreaElement;
    expect(promptTextarea).not.toBeNull();
    fireEvent.input(promptTextarea, { target: { value: 'Updated shared labeling rule.' } });
    const candidateSelect = outerPanel().querySelector('.candidate select') as HTMLSelectElement;
    fireEvent.change(candidateSelect, { target: { value: 'fast' } });
    fireEvent.click(navUi.getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(savedConfigCalls).toHaveLength(2));
    await waitFor(() => expect(savedPromptCalls).toHaveLength(1));

    // Sibling call site auto_labels immediately sees the updated shared prompt
    fireEvent.click(navUi.getByRole('button', { name: /自动抽样页面标注/ }));
    await waitFor(() => {
      const siblingTextarea = outerPanel().querySelector('textarea[data-shared-ref="aichiver.page_label:instructions"]') as HTMLTextAreaElement;
      expect(siblingTextarea.value).toBe('Updated shared labeling rule.');
    });

    // Global settings tab no longer duplicates the per-scene strategy list
    fireEvent.click(navUi.getByRole('button', { name: '模型与全局配置' }));
    await waitFor(() => expect(navUi.getByText('可复用配置')).toBeVisible());
    expect(navUi.queryByText('场景执行策略')).toBeNull();
    expect(window.location.pathname).toBe('/llm');

    fireEvent.click(navUi.getByRole('button', { name: '对话' }));
    await waitFor(() => expect(within(innerConversationsPanel()).getByText('修复分页')).toBeVisible());

    // Theme toggles propagate to BOTH outer workbench and nested conversations panel
    await act(async () => {
      document.documentElement.dataset.theme = 'dark';
    });
    await waitFor(() => {
      expect(outerPanel().getAttribute('data-theme')).toBe('dark');
      expect(innerConversationsPanel().getAttribute('data-theme')).toBe('dark');
    });
  });

  it('renders and submits schema-driven human_input cards in conversations', async () => {
    const submittedActions: unknown[] = [];
    let resolved = false;
    const fetchMock = vi.fn((rawUrl: string, init?: RequestInit) => {
      const url = String(rawUrl);
      if (url.endsWith('/llm-config/api/config')) return jsonResponse(configPayload());
      if (url.endsWith('/llm-config/api/calls')) return jsonResponse(callsPayload());
      if (url.endsWith('/llm-config/api/upstreams')) return jsonResponse([]);
      if (url.endsWith('/conversations/api/meta')) return jsonResponse(metaPayload());
      if (url.includes('/conversations/api/filter-options/package_id')) {
        return jsonResponse({ items: [], has_more: false, next_cursor: null });
      }
      if (url.includes('/conversations/api/conversations?')) {
        return jsonResponse({ items: [summaryItem({ state: 'awaiting_human', state_label: '等待人工处理', state_tone: 'warn' })], has_more: false, next_cursor: null });
      }
      if (url.endsWith('/conversations/api/conversations/3/actions/human_submit') && init?.method === 'POST') {
        submittedActions.push(JSON.parse(String(init.body)));
        resolved = true;
        return jsonResponse({ detail: detailPayload({ state: 'succeeded', state_label: '已完成', state_tone: 'ok', human_input: null }), message: '已提交人工结果' });
      }
      if (url.endsWith('/conversations/api/conversations/3')) {
        return jsonResponse(detailPayload({
          state: resolved ? 'succeeded' : 'awaiting_human',
          state_label: resolved ? '已完成' : '等待人工处理',
          state_tone: resolved ? 'ok' : 'warn',
          human_input: resolved ? null : {
            action_id: 'human_submit',
            revision: 1,
            title: '审核（人工 / LLM / 跳过）',
            description: '请审核当前候选改动',
            output_mode: 'json',
            output_schema: reviewSchema,
            default_value: { action: 'accept', reason: '' },
            submit_label: '提交人工结果',
            payload: { revision: 1 },
          },
        }));
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal('fetch', fetchMock);

    setup('/llm/conversations/3');
    await waitFor(() => expect(within(innerConversationsPanel()).getByText('请审核当前候选改动')).toBeVisible());
    const convUi = within(innerConversationsPanel());
    fireEvent.click(convUi.getByRole('button', { name: '要求修改 (modify)' }));
    const reasonInput = convUi.getByLabelText('说明') as HTMLInputElement;
    fireEvent.input(reasonInput, { target: { value: '请补充分页边界检查' } });
    fireEvent.click(convUi.getByRole('button', { name: '提交人工结果' }));
    await waitFor(() => expect(submittedActions).toHaveLength(1));
    expect(submittedActions[0]).toMatchObject({
      payload: {
        revision: 1,
        structured_output: { action: 'modify', reason: '请补充分页边界检查' },
      },
    });
  });
});
