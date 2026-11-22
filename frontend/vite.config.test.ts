import { EventEmitter } from 'node:events';
import type { ClientRequest, IncomingMessage } from 'node:http';
import { describe, expect, it, vi } from 'vitest';
import type { ProxyOptions } from 'vite';
import { developerProxy } from './vite.config';

function proxyRequest(origin: string | undefined, host = 'localhost:5173') {
  const proxy = new EventEmitter();
  const options = developerProxy('http://127.0.0.1:8000', 'http://localhost:5173', 'https://console.example');
  type ProxyServer = Parameters<NonNullable<ProxyOptions['configure']>>[0];
  options.configure!(proxy as ProxyServer, options);
  const setHeader = vi.fn();
  proxy.emit('proxyReq', { setHeader } as unknown as ClientRequest, {
    headers: { origin, host },
  } as IncomingMessage);
  return setHeader;
}

describe('development proxy Origin boundary', () => {
  it('rewrites only the explicitly configured developer origin', () => {
    expect(proxyRequest('http://localhost:5173')).toHaveBeenCalledWith('Origin', 'https://console.example');
  });

  it.each([undefined, 'null', 'https://elsewhere.example', 'http://localhost:5173/', 'http://127.0.0.1:5173'])(
    'leaves a missing or foreign Origin untouched: %s', (origin) => {
      expect(proxyRequest(origin)).not.toHaveBeenCalled();
    },
  );

  it('does not trust a forged Host matching the incoming foreign Origin', () => {
    expect(proxyRequest('https://elsewhere.example', 'elsewhere.example')).not.toHaveBeenCalled();
  });
});
