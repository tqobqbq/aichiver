import { getNoStoreJson, postJson, putJson } from '@/shared/api/client';
import type { CLIProfile, CommandPreview, ExecutionPolicy, LLMConfiguration } from './types';

export const llmConfigKey = ['llm-config'] as const;
export const llmConfigApi = {
  get: () => getNoStoreJson<LLMConfiguration>('/api/site-ai/llm-config'),
  save: (policy: ExecutionPolicy) => putJson<LLMConfiguration>('/api/site-ai/llm-config', policy),
  preview: (profile: CLIProfile) => postJson<CommandPreview>('/api/site-ai/llm-config/preview', profile),
};
