import { describe, expect, it } from 'vitest';
import { formatBytes, formatPercent, formatTimestamp } from '@/shared/lib/format';

describe('shared display formatting', () => {
  it('formats Unix seconds and ISO timestamps through one path', () => {
    const expected = new Date(0).toLocaleString();
    expect(formatTimestamp(0)).toBe(expected);
    expect(formatTimestamp('1970-01-01T00:00:00.000Z')).toBe(expected);
    expect(formatTimestamp('not-a-date')).toBe('Not recorded');
    expect(formatTimestamp(Number.NaN)).toBe('Not recorded');
  });

  it('formats ratios without guessing whether a value is already scaled', () => {
    expect(formatPercent(0.624)).toBe('62.4%');
    expect(formatPercent(1)).toBe('100%');
    expect(formatPercent(1.2)).toBe('120%');
    expect(formatPercent(null)).toBe('Unknown');
    expect(formatPercent(Number.POSITIVE_INFINITY)).toBe('Unknown');
  });

  it('formats byte counts without depending on a UI component', () => {
    expect(formatBytes(undefined)).toBe('Unknown');
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(1023)).toBe('1023 B');
    expect(formatBytes(1024)).toBe('1.00 KiB');
    expect(formatBytes(10 * 1024)).toBe('10.0 KiB');
    expect(formatBytes(1024 ** 2)).toBe('1.00 MiB');
  });
});
