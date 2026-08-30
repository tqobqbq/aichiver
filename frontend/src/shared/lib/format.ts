export const formatTimestamp = (value: unknown): string => {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return new Date(value * 1000).toLocaleString();
  }
  if (typeof value === 'string') {
    const parsed = Date.parse(value);
    if (Number.isFinite(parsed)) return new Date(parsed).toLocaleString();
  }
  return 'Not recorded';
};

export const formatPercent = (value: unknown): string => {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'Unknown';
  const percent = Math.abs(value) <= 1 ? value * 100 : value;
  return `${Number(percent.toFixed(1))}%`;
};
