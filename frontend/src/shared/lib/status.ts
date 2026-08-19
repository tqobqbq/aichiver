export type StatusTone = 'ok' | 'warn' | 'bad' | 'info';

const OK_STATUSES = new Set(['ready', 'configured', 'healthy', 'ok', 'active', 'approved', 'production']);
const WARN_STATUSES = new Set([
  'needs_review',
  'not_ready',
  'warning',
  'degraded',
  'needs_attention',
  'candidate',
  'frozen',
]);
const BAD_STATUSES = new Set(['error', 'not_configured', 'unsupported', 'failed', 'rejected']);

export const statusTone = (status: string | undefined | null): StatusTone => {
  if (!status) {
    return 'info';
  }
  if (OK_STATUSES.has(status)) {
    return 'ok';
  }
  if (WARN_STATUSES.has(status)) {
    return 'warn';
  }
  if (BAD_STATUSES.has(status)) {
    return 'bad';
  }
  return 'info';
};

export const humanizeStatus = (status: string | undefined | null, fallback = 'unknown'): string =>
  (status ?? fallback).replaceAll('_', ' ');
