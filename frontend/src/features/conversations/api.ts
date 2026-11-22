import { getJson, postJson, queryString } from '@/shared/api/client';
import type { AuditFilePage, ConversationDetail, ConversationFilters, ConversationPage, ConversationReceipt, EventPage, MessagePage, SendMessage } from './types';

const root = '/api/site-ai/conversations';
const sessionPath = (id: number, session: string) => `${root}/${id}/sessions/${encodeURIComponent(session)}`;

export const conversationKeys = {
  all: ['conversations'] as const,
  lists: ['conversations', 'list'] as const,
  list: (filters: ConversationFilters) => ['conversations', 'list', filters] as const,
  detail: (id: number) => ['conversations', 'detail', id] as const,
  events: (id: number, session: string) => ['conversations', 'detail', id, 'events', session] as const,
  file: (id: number, session: string, name: string) => ['conversations', 'detail', id, 'file', session, name] as const,
};

export const conversationApi = {
  list: (filters: ConversationFilters, cursor?: string | null) =>
    getJson<ConversationPage>(`${root}${queryString({ ...filters, cursor })}`),
  detail: (id: number) => getJson<ConversationDetail>(`${root}/${id}`),
  messages: (id: number, cursor: string) => getJson<MessagePage>(`${root}/${id}/messages${queryString({ cursor, limit: 50 })}`),
  create: (packageId: number, instruction: string) =>
    postJson<ConversationReceipt>(root, { package_id: packageId, instruction }),
  send: (id: number, message: SendMessage) =>
    postJson<ConversationReceipt>(`${root}/${id}/messages`, message),
  events: (id: number, session: string, offset = 0) =>
    getJson<EventPage>(`${sessionPath(id, session)}/events${queryString({ offset, limit: 100 })}`),
  file: (id: number, session: string, name: string, offset = 0) =>
    getJson<AuditFilePage>(`${sessionPath(id, session)}/files/${encodeURIComponent(name)}${queryString({ offset, limit: 65_536 })}`),
};
