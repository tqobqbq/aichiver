import { describe, expect, it } from 'vitest';
import { formatPercent, formatTimestamp } from '@/shared/lib/format';

describe('shared display formatting', () => {
  it('formats Unix seconds and ISO timestamps through one path', () => {
    const expected = new Date(0).toLocaleString();
    expect(formatTimestamp(0)).toBe(expected);
    expect(formatTimestamp('1970-01-01T00:00:00.000Z')).toBe(expected);
    expect(formatTimestamp('not-a-date')).toBe('Not recorded');
    expect(formatTimestamp(Number.NaN)).toBe('Not recorded');
  });

  it('formats ratios and already-scaled percentages consistently', () => {
    expect(formatPercent(0.624)).toBe('62.4%');
    expect(formatPercent(62.4)).toBe('62.4%');
    expect(formatPercent(null)).toBe('Unknown');
    expect(formatPercent(Number.POSITIVE_INFINITY)).toBe('Unknown');
  });
});
