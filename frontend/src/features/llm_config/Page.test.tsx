import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LLMConfigurationPage } from './Page';
import { llmConfigApi } from './api';
import type { LLMConfiguration, CLIProfile } from './types';

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const profile = (adapter: 'codex' | 'claude'): CLIProfile => ({
  id: adapter, name: adapter, adapter, command: adapter === 'codex' ? 'codex' : 'claude1',
  model: adapter === 'codex' ? 'gpt-6-luna' : 'sonnet', effort: 'max', timeout_seconds: 5400, extra_args: [],
});
const configuration = (): LLMConfiguration => ({
  policy: { concurrency: { authoring: 5, labeling: 5 }, profiles: [profile('codex'), profile('claude')], scenes: {
    initial_generation: { profiles: ['codex'], session_mode: 'new', review_mode: 'manual', max_revision_rounds: 3, on_limit: 'manual' },
  } },
  scenes: [{ id: 'initial_generation', label: '初始生成', session_supported: true, review_supported: true }],
  cli_types: ['codex', 'claude'].map((adapter) => ({
    id: adapter as 'codex' | 'claude', label: adapter === 'codex' ? 'Codex CLI' : 'Claude Code CLI',
    defaults: profile(adapter as 'codex' | 'claude'), efforts: ['low', 'medium', 'high', 'max'],
    templates: { new: `${adapter} {model}`, resume: `${adapter} resume {session_id}` },
  })), fallback_categories: [],
});
const setup = () => {
  const data = configuration();
  vi.spyOn(llmConfigApi, 'get').mockResolvedValue(data);
  const save = vi.spyOn(llmConfigApi, 'save').mockImplementation(async (policy) => ({ ...data, policy }));
  vi.spyOn(llmConfigApi, 'preview').mockImplementation(async (value) => ({
    new: `${value.command} --model ${value.model} --effort ${value.effort}`,
    resume: `${value.command} --resume {session_id} --model ${value.model}`,
  }));
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })}>
    <LLMConfigurationPage />
  </QueryClientProvider>);
  return { save, user: userEvent.setup() };
};

describe('LLM configuration page', () => {
  it('saves independent concurrency limits without changing model profiles or scenes', async () => {
    const { save, user } = setup();
    const authoring = await screen.findByRole('spinbutton', { name: '脚本任务并发数' });
    const labeling = screen.getByRole('spinbutton', { name: '页面标注并发数' });
    expect(authoring).toHaveValue(5);
    expect(labeling).toHaveValue(5);
    await user.clear(authoring);
    expect(screen.getByRole('button', { name: '保存全部配置' })).toBeDisabled();
    await user.type(authoring, '3');
    await user.clear(labeling);
    await user.type(labeling, '7');
    await user.click(screen.getByRole('button', { name: '保存全部配置' }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][0]).toEqual({ ...configuration().policy, concurrency: { authoring: 3, labeling: 7 } });
    expect(await screen.findByText('已保存，下一次调用生效')).toBeVisible();
    expect(authoring).toHaveValue(3);
    expect(labeling).toHaveValue(7);
  });

  it('rejects fractional concurrency before sending and restores both values when edits are discarded', async () => {
    const { save, user } = setup();
    const authoring = await screen.findByLabelText('脚本任务并发数');
    await user.clear(authoring);
    await user.type(authoring, '1.5');
    expect(screen.getByRole('button', { name: '保存全部配置' })).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent('并发数必须为正整数');
    await user.click(screen.getByRole('button', { name: '放弃修改' }));
    expect(authoring).toHaveValue(5);
    expect(screen.getByLabelText('页面标注并发数')).toHaveValue(5);
    expect(save).not.toHaveBeenCalled();
  });

  it('persists ordered fallback profiles, session behavior and automatic review limits together', async () => {
    const { save, user } = setup();
    const scene = await screen.findByRole('region', { name: '初始生成' });
    await user.click(within(scene).getByRole('button', { name: '添加候选配置' }));
    await user.click(within(scene).getByRole('button', { name: '初始生成 上移配置 2' }));
    await user.selectOptions(within(scene).getByLabelText('初始生成 会话行为'), 'resume');
    await user.selectOptions(within(scene).getByLabelText('初始生成 审核方式'), 'llm');
    const maximum = within(scene).getByLabelText('初始生成 最多自动返修轮数');
    await user.clear(maximum);
    await user.type(maximum, '2');
    await user.selectOptions(within(scene).getByLabelText('初始生成 达到上限后'), 'stop');
    expect(save).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: '保存全部配置' }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][0].scenes.initial_generation).toEqual({
      profiles: ['claude', 'codex'], session_mode: 'resume', review_mode: 'llm', max_revision_rounds: 2, on_limit: 'stop',
    });
    expect(await screen.findByText('已保存，下一次调用生效')).toBeVisible();
  });

  it('opens CLI-specific defaults without browser crypto APIs and previews an edited profile before saving', async () => {
    vi.stubGlobal('crypto', {});
    const { save, user } = setup();
    await user.click(await screen.findByRole('button', { name: '添加配置' }));
    const dialog = screen.getByRole('dialog', { name: '配置参数' });
    await user.selectOptions(within(dialog).getByLabelText('CLI 类型'), 'claude');
    expect(within(dialog).getByLabelText('CLI 命令 / 可执行文件路径')).toHaveValue('claude1');
    expect(within(dialog).getByLabelText('Model')).toHaveValue('sonnet');
    await user.type(within(dialog).getByLabelText('配置名称'), '审核模型');
    await user.clear(within(dialog).getByLabelText('Model'));
    await user.type(within(dialog).getByLabelText('Model'), 'review-model');
    await user.selectOptions(within(dialog).getByLabelText('Effort'), 'high');
    await waitFor(() => expect(within(dialog).getByRole('button', { name: '应用到草稿' })).toBeEnabled());
    expect(within(dialog).getByText('claude1 --model review-model --effort high')).toBeVisible();
    await user.click(within(dialog).getByRole('button', { name: '应用到草稿' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(save).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: '保存全部配置' }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][0].profiles).toHaveLength(3);
    expect(save.mock.calls[0][0].profiles.at(-1)).toMatchObject({ name: '审核模型', adapter: 'claude', command: 'claude1', model: 'review-model', effort: 'high' });
  });

  it('keeps unsaved changes visible when saving fails', async () => {
    const { save, user } = setup();
    save.mockRejectedValue(new Error('database unavailable'));
    await user.selectOptions(await screen.findByLabelText('初始生成 会话行为'), 'resume');
    await user.click(screen.getByRole('button', { name: '保存全部配置' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('database unavailable');
    expect(screen.getByLabelText('初始生成 会话行为')).toHaveValue('resume');
  });
});
