import { afterEach, expect, it, vi } from 'vitest';
import { conversationApi } from '../api';

afterEach(() => vi.unstubAllGlobals());

it('preserves signed identities, event offsets, and exact review identity on the wire', async () => {
  const fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) });
  vi.stubGlobal('fetch', fetch);
  await conversationApi.list({ package_id: -12, state: 'awaiting_review' }, 'page+2');
  await conversationApi.events(-3, 'authoring one', 128);
  await conversationApi.file(-3, 'authoring one', 'request-1.json', 64);
  await conversationApi.send(-3, { instruction: '继续修改', expected_job_id: -7, expected_candidate_commit_oid: 'abc', expected_review_epoch: 2 });
  expect(fetch.mock.calls[0][0]).toBe('/api/site-ai/conversations?package_id=-12&state=awaiting_review&cursor=page%2B2');
  expect(fetch.mock.calls[1][0]).toBe('/api/site-ai/conversations/-3/sessions/authoring%20one/events?offset=128&limit=100');
  expect(fetch.mock.calls[2][0]).toBe('/api/site-ai/conversations/-3/sessions/authoring%20one/files/request-1.json?offset=64&limit=65536');
  expect(JSON.parse(fetch.mock.calls[3][1].body)).toEqual({ instruction: '继续修改', expected_job_id: -7, expected_candidate_commit_oid: 'abc', expected_review_epoch: 2 });
});
