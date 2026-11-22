import { getJson, postJson, putJson } from '@/shared/api/client';
import type { CLICommand, CommandPreview, ExecutionPolicy, LLMConfiguration } from './types';

export const llmConfigKey = ['llm-config'] as const;
export const llmConfigApi = {
  get: () => getJson<LLMConfiguration>('/api/site-ai/llm-config'),
  save: (policy: ExecutionPolicy) => putJson<LLMConfiguration>('/api/site-ai/llm-config', policy),
  preview: (command: CLICommand) => postJson<CommandPreview>('/api/site-ai/llm-config/preview', command),
};
