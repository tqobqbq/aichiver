import { useEffect, useMemo, useState } from 'react';
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, Terminal, Wrench } from 'lucide-react';
import { CursorLoadMore, JsonBlock, QueryState } from '@/shared/components/Console';
import { conversationApi, conversationKeys } from './api';
import { contentText, sceneLabel, timestamp } from './format';
import { CopyButton, Markdown } from './Markdown';
import type { AuditEvent, AuditSession, EventBlock, EventPage } from './types';

interface DisplayBlock extends EventBlock {
  id: string;
  created_at: string | null;
}

const statusDescriptions: Record<string, string> = {
  candidate_submitted: '已提交候选改动，等待验证。',
  validation_completed: '候选验证已完成，可在执行详情查看结果。',
  llm_retry_scheduled: '本轮调用正在等待重试。',
  llm_profile_failed: '当前模型调用失败。',
  turn_interrupted: '本轮执行已中断。',
  conversation_context_reset: '本轮启动了新的模型上下文，未继承原 provider 会话历史；将根据当前代码和已提供的上下文继续工作。',
};

const visibleInChat = (block: DisplayBlock) => block.kind !== 'status'
  || block.status === 'failed' || block.name === 'turn_completed' || Boolean(block.name && statusDescriptions[block.name]);

/** Provider item updates retain their first position while displaying the latest content. */
export const displayBlocks = (events: AuditEvent[]): DisplayBlock[] => {
  const items: DisplayBlock[] = [];
  const updates = new Map<string, number>();
  const completeMessages = new Map<string, Set<string>>();
  for (const event of events) {
    event.blocks.forEach((block, index) => {
      const id = `${event.id}:${index}`;
      if (block.block_index !== undefined && block.message_id) {
        const position = JSON.stringify([event.turn, block.role, block.message_id, block.block_index]);
        const seen = completeMessages.get(position) ?? new Set<string>();
        const text = block.source_text ?? block.text ?? '';
        if (!seen.has(text)) {
          seen.add(text);
          completeMessages.set(position, seen);
          items.push({ ...block, id, created_at: event.created_at });
        }
        return;
      }
      const identity = block.kind === 'tool' ? block.tool_id : block.kind === 'message' || block.kind === 'prompt' ? block.message_id : null;
      const updateKey = identity ? `${block.kind}:${event.turn ?? ''}:${identity}` : null;
      const existing = updateKey ? updates.get(updateKey) : undefined;
      if (existing !== undefined) {
        items[existing] = { ...items[existing], ...Object.fromEntries(Object.entries(block).filter(([, value]) => value !== undefined)) };
      } else {
        if (updateKey) updates.set(updateKey, items.length);
        items.push({ ...block, id, created_at: event.created_at });
      }
    });
  }
  return items;
};

const toolNames: Record<string, string> = {
  command_execution: '终端', commandExecution: '终端', Bash: '终端',
  file_change: '文件改动', fileChange: '文件改动', web_search: '搜索', webSearch: '搜索',
};
const toolStatus: Record<string, string> = { completed: '完成', running: '执行中', in_progress: '执行中', failed: '失败' };
const toolPreview = (input: unknown) => {
  if (typeof input === 'string') return input.split('\n', 1)[0];
  if (input && typeof input === 'object' && 'command' in input) return String(input.command).split('\n', 1)[0];
  if (Array.isArray(input)) return input.map(item => item?.path ?? item?.file_path).filter(Boolean).join(', ');
  return '';
};

const ToolBlock = ({ block }: { block: DisplayBlock }) => <details className="conversation-tool" open={block.status === 'failed' || block.status === 'running' || block.status === 'in_progress'}>
  <summary><Wrench size={14} aria-hidden="true" /><strong>{toolNames[block.name ?? ''] || block.name || '工具调用'}</strong><code className="conversation-command-preview">{toolPreview(block.input)}</code><span>{toolStatus[block.status ?? ''] || block.status || ''}{block.elapsed_seconds != null ? ` · ${block.elapsed_seconds.toFixed(2)}s` : ''}{block.exit_code != null ? ` · 退出码 ${block.exit_code}` : ''}</span><ChevronDown size={14} aria-hidden="true" /></summary>
  {block.text ? <p>{block.text}</p> : null}
  {block.input !== undefined ? <div className="conversation-tool-content"><span className="muted">参数 / 命令</span><pre>{contentText(block.input)}</pre></div> : null}
  {block.output !== undefined ? <div className="conversation-tool-content"><span className="muted">输出</span><pre>{contentText(block.output)}</pre><CopyButton text={contentText(block.output) ?? ''} /></div> : null}
</details>;

const Block = ({ block }: { block: DisplayBlock }) => {
  if (block.kind === 'prompt') return <article className="conversation-message conversation-prompt">
    <header><strong>输入 Prompt</strong><span>{block.prompt_kind === 'delta' ? '续接输入' : '完整输入'}{block.resumed ? ' · 继续已有模型会话' : ''}{(block.attempt ?? 1) > 1 ? ` · 第 ${block.attempt} 次尝试` : ''}</span><time>{timestamp(block.created_at)}</time><CopyButton text={block.text ?? ''} /></header>
    <details open={(block.text?.length ?? 0) < 1200}><summary>查看本次实际发送的完整文本 · {block.text?.length ?? 0} 字符</summary><pre>{block.text}</pre></details>
  </article>;
  if (block.kind === 'tool') return <ToolBlock block={block} />;
  if (block.kind === 'reasoning') return <details className="conversation-reasoning"><summary>思考摘要</summary><Markdown>{block.text ?? ''}</Markdown></details>;
  if (block.kind === 'status') return <p className="conversation-event-status">{block.text && block.text !== block.name ? block.text : statusDescriptions[block.name ?? ''] || block.status}</p>;
  return <article className={`conversation-message ${block.role === 'user' ? 'user-message' : 'assistant-message'}`}>
    <header><strong>{block.role === 'user' ? '输入上下文' : '助手'}</strong><time>{timestamp(block.created_at)}</time><CopyButton text={block.text ?? ''} /></header>
    <Markdown>{block.text ?? ''}</Markdown>
  </article>;
};

const SessionContent = ({ conversationId, session, raw }: { conversationId: number; session: AuditSession; raw: boolean }) => {
  const queryClient = useQueryClient();
  const key = conversationKeys.events(conversationId, session.session_id);
  const events = useQuery({
    queryKey: key,
    queryFn: async (): Promise<EventPage> => {
      const previous = queryClient.getQueryData<EventPage>(key);
      const page = await conversationApi.events(conversationId, session.session_id, previous?.next_offset ?? 0);
      return { ...page, items: [...(previous?.items ?? []), ...page.items] };
    },
    refetchOnMount: 'always',
    refetchInterval: session.state === 'running' ? 2000 : false,
    meta: { autoRefresh: false },
  });
  useEffect(() => {
    // The checkpoint can finish before the last polling tick; always read its final bytes.
    if (session.event_bytes > (queryClient.getQueryData<EventPage>(key)?.next_offset ?? 0)) {
      void queryClient.invalidateQueries({ queryKey: key, exact: true });
    }
  }, [conversationId, session.session_id, session.event_bytes, queryClient]);
  useEffect(() => {
    // Chat must reach the latest tool result; a page boundary is not a live status.
    if (!raw && events.data?.has_more && !events.isFetching && !events.isError) {
      void events.refetch();
    }
  }, [raw, events.data?.next_offset, events.data?.has_more, events.isFetching, events.isError, events.refetch]);
  const blocks = useMemo(() => displayBlocks(events.data?.items ?? []), [events.data]);
  return <QueryState query={events} refreshing={false}>
    {raw ? <div className="conversation-raw-events">{events.data?.items.map(event => <details key={event.id} className="detail-section"><summary>{event.type} · {timestamp(event.created_at)}</summary><JsonBlock value={event.raw} /></details>)}</div>
      : <div className="conversation-session-messages">{blocks.filter(visibleInChat).map(block => <Block key={block.id} block={block} />)}</div>}
    {events.data && !events.data.items.length ? <p className="muted">{session.state === 'running' ? '等待模型返回事件…' : '此调用没有已记录的事件。'}</p> : null}
    {events.data?.has_more ? <button className="secondary load-more" type="button" disabled={events.isFetching} onClick={() => void events.refetch()}>加载后续记录</button> : null}
    <div className="conversation-event-footer"><span>{raw ? `已读取 ${events.data?.next_offset ?? 0} / ${session.event_bytes} 字节`
      : events.data?.has_more ? '还有记录可加载' : session.state === 'running' ? '已显示当前记录' : '已显示全部记录'}</span>{session.state === 'running' ? <span role="status">实时更新中</span> : null}</div>
  </QueryState>;
};

const AuditFiles = ({ conversationId, session }: { conversationId: number; session: AuditSession }) => {
  const [filename, setFilename] = useState('');
  const file = useInfiniteQuery({
    queryKey: conversationKeys.file(conversationId, session.session_id, filename),
    queryFn: ({ pageParam }) => conversationApi.file(conversationId, session.session_id, filename, pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.offset + page.content_bytes < page.total_bytes ? page.offset + page.content_bytes : undefined,
    enabled: Boolean(filename),
  });
  const content = file.data?.pages.map(page => page.content).join('') ?? '';
  return <div className="conversation-audit-files">
    <label className="field"><span>实际输入与执行文件</span><select value={filename} onChange={event => setFilename(event.target.value)}>
      <option value="">选择文件查看完整内容</option>{session.files.map(item => <option key={item.name} value={item.name}>{item.name} · {item.size} B</option>)}
    </select></label>
    {filename ? <QueryState query={file}><CopyButton text={content} /><pre className="code-block">{content}</pre><CursorLoadMore query={file} label="加载后续内容" /></QueryState> : null}
  </div>;
};

export const SessionTimeline = ({ conversationId, session, raw = false, initiallyOpen = true }: {
  conversationId: number; session: AuditSession; raw?: boolean; initiallyOpen?: boolean;
}) => {
  const [open, setOpen] = useState(initiallyOpen);
  return <details className="conversation-session" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><Terminal size={15} aria-hidden="true" /><span>{sceneLabel(session.scene || session.phase)}{session.llm_job_id != null ? ` · LLM #${session.llm_job_id}` : ""}</span><span className="muted">{[session.provider, session.model].filter(Boolean).join(' · ')}</span><time>{timestamp(session.started_at)}</time></summary>
    {open ? <div className="conversation-session-body">
      <SessionContent conversationId={conversationId} session={session} raw={raw} />
      {raw ? <><details className="detail-section"><summary>调用用量与状态 · {session.state}</summary><JsonBlock value={session.usage} /></details><AuditFiles conversationId={conversationId} session={session} /></> : null}
    </div> : null}
  </details>;
};
