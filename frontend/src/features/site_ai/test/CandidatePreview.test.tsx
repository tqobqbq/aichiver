import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { CandidatePreview } from '../components/CandidatePreview';
import { siteAiApi } from '../api';
import type { SiteAiJob } from '../types';
import { ToastProvider } from '@/shared/lib/toast';

const job = { job_id: 7, candidate_commit_oid: 'a'.repeat(40), claim_epoch: 2 } as SiteAiJob;
const idle = { state: 'validated', candidate_commit_oid: job.candidate_commit_oid!, frontend_name: 'example' } as const;
const ready = { ...idle, state: 'ready', frontend_url: '/api/site-ai/jobs/7/candidate/preview/aaa/',
  snapshot: { backend: 'btrfs', captured_at: '2026-11-09T21:00:00Z', creation_seconds: .02,
    referenced_bytes: 1024 ** 3, exclusive_bytes: 1024 ** 2, exclusive_limit_bytes: 8 * 1024 ** 3 },
  trial: { status: 'ok', phase: 'complete', seconds: 1.2, stages: { prepare: { 'db.execute': 1 }, trial: { 'archive.read': 2 } }, error: null } } as const;
const renderPreview = (paused = false) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
  <ToastProvider><CandidatePreview job={job} paused={paused} /></ToastProvider>
</QueryClientProvider>);
afterEach(() => vi.restoreAllMocks());

it('automatically opens the existing validation data without requesting revalidation', async () => {
  const status = vi.spyOn(siteAiApi, 'preview').mockResolvedValue(idle);
  const start = vi.spyOn(siteAiApi, 'startPreview').mockImplementation(async () => { status.mockResolvedValue(ready); return ready; });
  renderPreview();
  expect(screen.queryByTitle('待审核脚本前端')).not.toBeInTheDocument();
  await waitFor(() => expect(start).toHaveBeenCalledWith(7, job.candidate_commit_oid, 2));
  expect(await screen.findByText('自动验证通过，正在使用同一次验证的数据')).toBeVisible();
  expect(screen.getByTitle('待审核脚本前端')).toHaveAttribute('src', ready.frontend_url);
  expect(screen.getByTitle('待审核脚本前端')).toHaveAttribute('sandbox', 'allow-scripts allow-forms allow-downloads allow-popups');
  expect(screen.getByRole('link', { name: /新标签页打开前端/ })).toHaveAttribute('href', ready.frontend_url);
  expect(screen.getByText(/引用数据.*独占数据.*独占上限/)).toBeVisible();
});

it('shows trial failures without exposing a frontend and disables execution while paused', async () => {
  vi.spyOn(siteAiApi, 'preview').mockResolvedValue({ ...idle, state: 'failed', error: 'Missing retained capture',
    trial: { ...ready.trial, status: 'error', phase: 'trial', error: { type: 'AssertionError', message: 'Missing retained capture', traceback: 'lifecycle.py:10' } } });
  renderPreview(true);
  expect(await screen.findByRole('alert')).toHaveTextContent('Missing retained capture');
  expect(screen.getByText('自动验证失败：trial')).toBeVisible();
  expect(screen.getByRole('button', { name: '重新验证并重建数据' })).toBeDisabled();
  expect(screen.queryByTitle('待审核脚本前端')).not.toBeInTheDocument();
});

it('pauses the frontend without automatically reopening or discarding data', async () => {
  const status = vi.spyOn(siteAiApi, 'preview').mockResolvedValue(ready);
  const start = vi.spyOn(siteAiApi, 'startPreview');
  vi.spyOn(siteAiApi, 'stopPreview').mockImplementation(async () => {
    const stopped = { ...idle, state: 'validated' as const }; status.mockResolvedValue(stopped); return stopped;
  });
  renderPreview();
  await screen.findByTitle('待审核脚本前端');
  await userEvent.click(screen.getByRole('button', { name: '暂停前端（保留数据）' }));
  await waitFor(() => expect(screen.queryByTitle('待审核脚本前端')).not.toBeInTheDocument());
  expect(start).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: '打开验证结果' })).toBeEnabled();
});

it('only requests a new lifecycle run through the explicit revalidate action', async () => {
  vi.spyOn(siteAiApi, 'preview').mockResolvedValue(ready);
  const start = vi.spyOn(siteAiApi, 'startPreview').mockResolvedValue(ready);
  renderPreview();
  await userEvent.click(await screen.findByRole('button', { name: '重新验证并重建数据' }));
  expect(start).toHaveBeenCalledWith(7, job.candidate_commit_oid, 2, true);
});

it('waits for explicit revalidation when the retained snapshot is missing', async () => {
  vi.spyOn(siteAiApi, 'preview').mockResolvedValue({ ...idle, state: 'not_started' });
  const start = vi.spyOn(siteAiApi, 'startPreview').mockResolvedValue(ready);
  renderPreview();
  expect(await screen.findByText('缺少验证快照')).toBeVisible();
  expect(start).not.toHaveBeenCalled();
  expect(screen.queryByRole('button', { name: '打开验证结果' })).toBeNull();
  await userEvent.click(screen.getByRole('button', { name: '重新验证并重建数据' }));
  expect(start).toHaveBeenCalledWith(7, job.candidate_commit_oid, 2, true);
});
