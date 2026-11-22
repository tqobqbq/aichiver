import { describe, expect, it } from 'vitest';
import { humanizeStatus, statusTone } from '@/shared/lib/status';
import type { StatusTone } from '@/shared/lib/status';

const groups: Record<StatusTone, string[]> = {
  ok: ['ready', 'succeeded', 'committed', 'active', 'admission', 'expansion_active', 'strong', 'pin', 'enabled'],
  info: ['queued', 'generating', 'validating', 'publishing', 'draining', 'cancelling', 'modifying', 'shadow', 'training'],
  warn: ['awaiting_review', 'waiting_dependency', 'waiting', 'paused', 'not_ready', 'candidate', 'weak'],
  bad: ['failed', 'rejected', 'invalid', 'banned'],
  neutral: ['cancelled', 'unavailable', 'missing', 'disabled', 'irrelevant', 'veto'],
};

describe('statusTone', () => {
  for (const [tone, statuses] of Object.entries(groups)) {
    it(`maps the approved ${tone} statuses consistently`, () => {
      for (const status of statuses) expect(statusTone(status)).toBe(tone);
    });
  }

  it('keeps unknown and missing states neutral rather than implying activity', () => {
    for (const status of ['something_else', 'constructor', '', undefined, null]) {
      expect(statusTone(status)).toBe('neutral');
    }
  });
});

describe('humanizeStatus', () => {
  it('replaces underscores and falls back to unknown', () => {
    expect(humanizeStatus('awaiting_review')).toBe('awaiting review');
    expect(humanizeStatus(undefined)).toBe('unknown');
  });
});
