import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LLMPage, type MigagentPanelModule } from './Page';
import { navigate } from '@/shared/lib/navigation';
import { ToastProvider } from '@/shared/lib/toast';

const loadRealWorkbench = async (): Promise<MigagentPanelModule> =>
  // @ts-expect-error sibling migagent ES module has no TypeScript declarations
  (await import('../../../../../migagent/src/migagent/static/panel.js')) as MigagentPanelModule;

const discoverySchema = {
  type: 'object',
  properties: {
    action: {
      type: 'string',
      enum: ['create', 'skip'],
      title: '选包决定',
      'x-enum-labels': {
        create: '新建包 (create)',
        skip: '跳过主域 (skip)',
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
      { id: 'skip', name: '跳过（默认输出）', adapter: 'skip', transport: 'cli', command: null, model: null, effort: null, extra_args: [], timeout_seconds: 5400, upstream_key: null },
    ],
    scenes: {
      discovery: { profiles: ['skip'], retry_selection: 'same_profile', on_upstream_cooling: 'fallback', session_mode: 'new', retry: { max_retries: 2, initial_delay: 5, multiplier: 1.5, max_delay: 60, jitter_ratio: 0.1 }, skip_output: { action: 'create', reason: 'Skipped by policy.' } },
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
    discovery: '站点选择',
    manual_labels: '手动批量页面标注',
    auto_labels: '自动抽样页面标注',
  },
  scopes: { authoring: '脚本任务', labeling: '页面标注' },
  scene_meta: {
    discovery: {
      allows_http: false,
      allows_human: false,
      allows_skip: true,
      session_mode_locked: true,
    },
    manual_labels: { allows_http: true, allows_human: false, allows_skip: true, session_mode_locked: true },
    auto_labels: { allows_http: true, allows_human: false, allows_skip: true, session_mode_locked: true },
  },
  scene_extras: {},
  features: { jobs: false, runs: false, records: false, conversations: false, upstreams: true, total_concurrency: false, call_scene_overrides: true },
});

const callsPayload = (sharedInstructions = 'Label this page.') => ({
  calls: [
    {
      name: 'discovery',
      label: '站点选择',
      description: '为主域选择站点包',
      group: '站点包 · 选包',
      source: 'prompts.py:1',
      has_prompt: true,
      output_mode: 'json',
      execution_mode: 'default',
      has_schema: true,
      output_schema: discoverySchema,
      default_skip_output: { action: 'create', reason: 'Skipped by policy.' },
      schema_name: null,
      prompt: {
        template: '{instructions}\n\n{facts}',
        fixed: {},
        editable: { instructions: 'Choose a package.' },
        runtime_keys: ['facts'],
        parts: [
          { key: 'instructions', kind: 'editable', default: 'Choose a package.' },
          { key: 'facts', kind: 'runtime', default: null },
        ],
        collapse_blank_lines: true,
      },
      resume: null,
      default_tui_commands: [],
      override: { editable: {}, resume_editable: {}, tui_commands: null },
      has_override: false,
      scene_configured: true,
      effective_scene: 'discovery',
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

const jsonResponse = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));

const clients: QueryClient[] = [];
const setup = (path = '/llm', loadPanel = loadRealWorkbench) => {
  window.history.replaceState(null, '', path);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
  clients.push(client);
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <LLMPage loadPanel={loadPanel} />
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
  it('mounts on the default tab with /llm record deep links and syncs route, theme, and unmount', async () => {
    const destroy = vi.fn();
    const setRoute = vi.fn();
    const setTheme = vi.fn();
    const mount = vi.fn().mockResolvedValue({ destroy, setRoute, setTheme });
    const loadPanel = vi.fn().mockResolvedValue({ mount } satisfies MigagentPanelModule);

    const { unmount } = setup('/llm/tasks/job-7', loadPanel);
    await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));
    const options = mount.mock.calls[0][1];
    expect(options).toMatchObject({
      baseUrl: '/api/site-ai/llm-config',
      embedded: true,
      routeBase: '/llm',
      route: '/llm/tasks/job-7',
      theme: 'light',
    });
    expect(options).not.toHaveProperty('initialTab');
    expect(options).not.toHaveProperty('loadConversationsPanel');

    act(() => navigate('/llm/tasks/job-8'));
    await waitFor(() => expect(setRoute).toHaveBeenCalledWith('/llm/tasks/job-8'));

    await act(async () => {
      document.documentElement.dataset.theme = 'dark';
    });
    await waitFor(() => expect(setTheme).toHaveBeenCalledWith('dark'));

    unmount();
    expect(destroy).toHaveBeenCalledTimes(1);
  });

  it('shows an error alert when the unified panel module fails to load', async () => {
    const loadPanel = vi.fn().mockRejectedValue(new Error('network down'));
    setup('/llm', loadPanel);
    expect(await screen.findByRole('alert')).toHaveTextContent('network down');
  });

  it('defaults to the call-site tab without a conversations tab, unifies call policies with prompts, and syncs dark theme', async () => {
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
      return jsonResponse({}, 404);
    });
    vi.stubGlobal('fetch', fetchMock);

    setup('/llm');
    await waitFor(() => expect(within(outerPanel()).getByRole('button', { name: '调用点 (3)' })).toHaveAttribute('aria-pressed', 'true'));
    const navUi = within(outerPanel());
    expect(navUi.queryByRole('button', { name: '对话' })).toBeNull();
    expect(outerPanel().querySelector('[data-migagent-conversations]')).toBeNull();

    fireEvent.click(navUi.getByRole('button', { name: '调用点 (3)' }));
    expect(navUi.getByText('跳过（skip）时的默认行为')).toBeVisible();
    const skipChoice = navUi.getByRole('button', { name: '跳过主域 (skip)' });
    fireEvent.click(skipChoice);
    expect(skipChoice).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(navUi.getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(savedConfigCalls).toHaveLength(1));
    expect(currentConfig.configuration.scenes.discovery.skip_output.action).toBe('skip');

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

    // Theme toggles propagate to the embedded workbench
    await act(async () => {
      document.documentElement.dataset.theme = 'dark';
    });
    await waitFor(() => expect(outerPanel().getAttribute('data-theme')).toBe('dark'));
  });
});
