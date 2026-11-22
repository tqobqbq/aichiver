import { defineConfig } from 'vitest/config';
import type { ProxyOptions } from 'vite';
import react from '@vitejs/plugin-react';
import path from 'node:path';

export function developerProxy(target: string, developerOrigin: string, appOrigin: string): ProxyOptions {
  return {
    target,
    configure(proxy) {
      proxy.on('proxyReq', (proxyRequest, request) => {
        if (request.headers.origin === developerOrigin) {
          proxyRequest.setHeader('Origin', appOrigin);
        }
      });
    },
  };
}

const target = 'http://127.0.0.1:8000';
const developerOrigin = new URL(process.env.AICHIVER_DEV_ORIGIN ?? 'http://localhost:5173').origin;
const appOrigin = new URL(process.env.AICHIVER_APP_ORIGIN ?? 'http://localhost:8000').origin;

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
  },
  build: {
    outDir: path.resolve(__dirname, '../src/aichiver/web/dist'),
    emptyOutDir: true,
  },
  server: {
    host: '::',
    port: 5173,
    proxy: {
      '/api': developerProxy(target, developerOrigin, appOrigin),
      '/health': developerProxy(target, developerOrigin, appOrigin),
      '/render': developerProxy(target, developerOrigin, appOrigin),
    },
  },
  preview: {
    host: '::',
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/shared/test/setup.ts'],
  },
});
