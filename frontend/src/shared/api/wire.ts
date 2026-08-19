export type CaptureId = string;

const CANONICAL_CAPTURE_ID = /^(?:0|[1-9][0-9]*)$/;

export const captureIdFromWire = (value: unknown): CaptureId => {
  if (typeof value !== 'string' || !CANONICAL_CAPTURE_ID.test(value)) {
    throw new TypeError('Capture ID must be a canonical non-negative decimal string');
  }
  return value;
};

export const replayRenderHref = (timestamp: number, originalUrl: string): string =>
  `/render/${timestamp}/${originalUrl}`;
