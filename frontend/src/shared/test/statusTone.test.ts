import { describe, expect, it } from 'vitest';
import { humanizeStatus, statusTone } from '@/shared/lib/status';

describe('statusTone', () => {
  it('maps healthy statuses to ok', () => {
    for (const status of ['ready', 'configured', 'healthy', 'ok']) {
      expect(statusTone(status)).toBe('ok');
    }
  });

  it('maps degraded statuses to warn', () => {
    for (const status of ['needs_review', 'not_ready', 'warning', 'degraded', 'needs_attention']) {
      expect(statusTone(status)).toBe('warn');
    }
  });

  it('maps failure statuses to bad', () => {
    for (const status of ['error', 'not_configured', 'unsupported']) {
      expect(statusTone(status)).toBe('bad');
    }
  });

  it('falls back to info for unknown or missing statuses', () => {
    expect(statusTone('something_else')).toBe('info');
    expect(statusTone(undefined)).toBe('info');
    expect(statusTone(null)).toBe('info');
  });
});

describe('humanizeStatus', () => {
  it('replaces underscores and falls back to unknown', () => {
    expect(humanizeStatus('needs_review')).toBe('needs review');
    expect(humanizeStatus(undefined)).toBe('unknown');
  });
});
