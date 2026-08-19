import { deleteJson, getJson, putJson } from '@/shared/api/client';
import type { SettingsPayload } from './types';

export const settingsKeys = { all: ['settings'] as const };

export const settingsApi = {
  get: () => getJson<SettingsPayload>('/api/settings'),
  save: (key: string, value: unknown) =>
    putJson(`/api/settings/${encodeURIComponent(key)}`, { value, updated_by: 'operator' }),
  reset: (key: string) => deleteJson(`/api/settings/${encodeURIComponent(key)}`),
};
