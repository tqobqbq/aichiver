export type StatusTone = 'ok' | 'warn' | 'bad' | 'info' | 'neutral';

const STATUS_TONES: Record<string, StatusTone> = {
  ready: 'ok',
  succeeded: 'ok',
  committed: 'ok',
  active: 'ok',
  admission: 'ok',
  expansion_active: 'ok',
  strong: 'ok',
  pin: 'ok',
  enabled: 'ok',
  queued: 'info',
  generating: 'info',
  validating: 'info',
  publishing: 'info',
  draining: 'info',
  cancelling: 'info',
  modifying: 'info',
  shadow: 'info',
  training: 'info',
  awaiting_review: 'warn',
  awaiting_human: 'warn',
  waiting_dependency: 'warn',
  waiting: 'warn',
  paused: 'warn',
  not_ready: 'warn',
  candidate: 'warn',
  weak: 'warn',
  failed: 'bad',
  rejected: 'bad',
  invalid: 'bad',
  banned: 'bad',
  cancelled: 'neutral',
  unavailable: 'neutral',
  missing: 'neutral',
  disabled: 'neutral',
  irrelevant: 'neutral',
  veto: 'neutral',
};

export const statusTone = (status: string | undefined | null): StatusTone =>
  status && Object.hasOwn(STATUS_TONES, status) ? STATUS_TONES[status] : 'neutral';

export const humanizeStatus = (status: string | undefined | null, fallback = 'unknown'): string =>
  (status ?? fallback).replaceAll('_', ' ');
