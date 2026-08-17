import { useMemo, useState, type FormEvent } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CheckSquare, History } from 'lucide-react';
import { api } from '../api/client';
import { captureIdFromWire } from '../api/types';
import type { HumanLabelQueueItem, HumanLabelRecord, HumanSubjectId, TopicReviewItem } from '../api/types';
import { CursorLoadMore, JsonBlock, PageSection, QueryState, StatusBadge, formatUnix, toneFor } from '../components/Console';
import { cursorFromPage, cursorLoadError, flattenCursorPages } from '../lib/pagination';
import { useToast } from '../lib/toast';

const QUEUES = [
  { kind: 'topic_relevance', label: 'Topic Relevance' },
  { kind: 'capture_quality', label: 'Capture Quality' },
  { kind: 'search_relevance', label: 'Search Relevance' },
  { kind: 'link_importance', label: 'Link Importance' },
] as const;

type ReviewItem = HumanLabelQueueItem | TopicReviewItem;
const isCaptureSubject = (subjectKind: string): boolean => subjectKind === 'get_capture' || subjectKind === 'post_capture';
const itemId = (item: ReviewItem, topic: boolean, subjectKind: string): HumanSubjectId => {
  const value = topic ? item.url_id : item.id;
  if (!topic && isCaptureSubject(subjectKind)) return captureIdFromWire(value);
  if (typeof value !== 'number' || !Number.isSafeInteger(value)) {
    throw new TypeError('Subject ID must be a safe integer');
  }
  return value;
};
const selectedItemId = (value: string, topic: boolean, subjectKind: string): HumanSubjectId => {
  if (!topic && isCaptureSubject(subjectKind)) return captureIdFromWire(value);
  const parsed = Number(value);
  if (!Number.isSafeInteger(parsed)) throw new TypeError('Subject ID must be a safe integer');
  return parsed;
};
const itemTitle = (item: ReviewItem, subjectKind: string): string => String(item.url ?? item.source_url ?? `${subjectKind} #${item.id ?? item.url_id}`);
const itemContext = (item: ReviewItem | undefined): string => {
  if (!item) return '';
  const description = item.review_reason ?? item.record_type;
  if (description !== undefined && description !== null) return String(description);
  const details: string[] = [];
  if ('http_status' in item) details.push(`HTTP ${item.http_status ?? 'n/a'}`);
  if ('finished_at' in item) details.push(formatUnix(item.finished_at));
  return details.join(' · ');
};

export const ReviewPage = () => {
  const queryClient = useQueryClient();
  const { pushError, pushToast } = useToast();
  const [kind, setKind] = useState<string>('topic_relevance');
  const [subjectKind, setSubjectKind] = useState('get_capture');
  const [selectedSubject, setSelectedSubject] = useState<HumanSubjectId | null>(null);
  const [note, setNote] = useState('');
  const [historySubject, setHistorySubject] = useState<HumanSubjectId | null>(null);
  const [historySubjectInput, setHistorySubjectInput] = useState('');
  const [correctionNote, setCorrectionNote] = useState('');

  const specs = useQuery({ queryKey: ['review', 'specs'], queryFn: api.humanLabelSpecs });
  const spec = specs.data?.items?.find((item) => item.kind === kind);
  const effectiveSubjectKind = spec?.subjects.includes(subjectKind) ? subjectKind : (spec?.subjects[0] ?? subjectKind);
  const isTopic = kind === 'topic_relevance';
  const topicQueue = useInfiniteQuery({
    queryKey: ['topic-review', 'queue'],
    queryFn: ({ pageParam }) => api.topicReviewQueue(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: cursorFromPage,
    enabled: isTopic,
  });
  const genericQueue = useInfiniteQuery({
    queryKey: ['human-label', 'queue', kind, effectiveSubjectKind],
    queryFn: ({ pageParam }) => api.humanLabelQueue(kind, effectiveSubjectKind, pageParam),
    initialPageParam: null as HumanSubjectId | null,
    getNextPageParam: cursorFromPage,
    enabled: !isTopic && Boolean(spec),
  });
  const topicItems = useMemo(() => flattenCursorPages(topicQueue.data, (item: TopicReviewItem) => String(item.url_id)), [topicQueue.data]);
  const genericItems = useMemo(() => flattenCursorPages(genericQueue.data, (item: ReviewItem) => String(item.id)), [genericQueue.data]);
  const queueItems: ReviewItem[] = isTopic ? topicItems : genericItems;
  const current = queueItems.find((item) => itemId(item, isTopic, effectiveSubjectKind) === selectedSubject) ?? queueItems[0];
  const vocabulary = isTopic ? ['strong', 'weak', 'irrelevant'] : (genericQueue.data?.pages[0]?.vocabulary ?? spec?.vocabulary ?? []);

  const history = useInfiniteQuery({
    queryKey: ['human-label', 'history', kind, effectiveSubjectKind, historySubject],
    queryFn: ({ pageParam }) => isTopic
      ? api.topicLabelHistory(historySubject as number, typeof pageParam === 'string' ? pageParam : null)
      : api.humanLabelHistory(kind, effectiveSubjectKind, historySubject as HumanSubjectId, typeof pageParam === 'number' ? pageParam : null),
    initialPageParam: null as string | number | null,
    getNextPageParam: cursorFromPage,
    enabled: historySubject !== null,
  });
  const historyItems = useMemo(() => flattenCursorPages(history.data, (item: HumanLabelRecord) => String(item.id)), [history.data]);
  const latest = history.data?.pages[0]?.latest;

  const label = useMutation({
    mutationFn: async ({ value, item }: { value: string; item: ReviewItem }) => {
      if (isTopic) return api.topicLabel(itemId(item, true, effectiveSubjectKind) as number, value, { profile: 'operator-topic-review-evidence-v1', queue_item: item });
      return api.humanLabel({
        kind,
        subject_kind: effectiveSubjectKind,
        subject_id: itemId(item, false, effectiveSubjectKind),
        label: value,
        note,
        reviewer: 'operator',
        evidence: { profile: 'operator-review-evidence-v1', queue_item: item },
      });
    },
    onSuccess: async (_result, variables) => {
      const reviewedId = itemId(variables.item, isTopic, effectiveSubjectKind);
      setHistorySubject(reviewedId);
      setSelectedSubject(null);
      setNote('');
      pushToast({ kind: 'success', title: 'Label recorded' });
      await queryClient.invalidateQueries({ queryKey: isTopic ? ['topic-review'] : ['human-label', 'queue', kind, effectiveSubjectKind] });
      await queryClient.invalidateQueries({ queryKey: ['human-label', 'history', kind, effectiveSubjectKind, reviewedId] });
    },
    onError: (error) => pushError('Label failed', error),
  });
  const correction = useMutation({
    mutationFn: (value: string) => {
      if (historySubject === null) throw new Error('Select a label history first');
      if (isTopic) return api.topicLabel(historySubject as number, value, {
        profile: 'operator-topic-label-correction-v1',
        note: correctionNote,
        previous_label_id: latest?.id ?? null,
      });
      return api.humanLabel({
        kind,
        subject_kind: effectiveSubjectKind,
        subject_id: historySubject,
        label: value,
        note: correctionNote,
        reviewer: 'operator',
        evidence: { profile: 'operator-label-correction-v1', previous_label_id: latest?.id ?? null },
      });
    },
    onSuccess: async () => {
      setCorrectionNote('');
      pushToast({ kind: 'success', title: 'Correction appended' });
      await queryClient.invalidateQueries({ queryKey: ['human-label', 'history', kind, effectiveSubjectKind, historySubject] });
    },
    onError: (error) => pushError('Correction failed', error),
  });

  const evidenceRows = useMemo(() => current ? Object.entries(current) : [], [current]);
  const queueLoading = isTopic ? topicQueue.isPending : specs.isPending || genericQueue.isPending;
  const queueError = isTopic ? topicQueue.error : specs.error ?? genericQueue.error;
  const queueRefreshing = isTopic
    ? topicQueue.isFetching && !topicQueue.isPending && !topicQueue.isFetchingNextPage
    : genericQueue.isFetching && !genericQueue.isPending && !genericQueue.isFetchingNextPage;

  const chooseQueue = (nextKind: string) => {
    setKind(nextKind); setSelectedSubject(null); setHistorySubject(null); setHistorySubjectInput(''); setNote(''); setCorrectionNote('');
  };
  const openHistory = (event: FormEvent) => {
    event.preventDefault();
    if (!isTopic && isCaptureSubject(effectiveSubjectKind)) {
      try {
        setHistorySubject(captureIdFromWire(historySubjectInput));
      } catch (error) {
        pushError('History lookup failed', error);
      }
      return;
    }
    const parsed = Number(historySubjectInput);
    if (Number.isSafeInteger(parsed)) setHistorySubject(parsed);
    else pushError('History lookup failed', new Error('Subject ID must be a safe integer'));
  };

  return (
    <div className="page-stack">
      <div className="review-tabs" role="tablist">{QUEUES.map((queue) => <button type="button" role="tab" disabled={label.isPending || correction.isPending} aria-selected={kind === queue.kind} className={kind === queue.kind ? 'active' : ''} key={queue.kind} onClick={() => chooseQueue(queue.kind)}>{queue.label}</button>)}</div>
      {spec && spec.subjects.length > 1 ? <div className="segmented subject-switch" role="group" aria-label="Subject type">{spec.subjects.map((subject) => <button type="button" disabled={label.isPending || correction.isPending} className={effectiveSubjectKind === subject ? 'active' : ''} key={subject} onClick={() => { setSubjectKind(subject); setSelectedSubject(null); setHistorySubject(null); setHistorySubjectInput(''); }}>{subject.replaceAll('_', ' ')}</button>)}</div> : null}
      <div className="review-layout">
        <PageSection title="Review Item" actions={<><StatusBadge tone="info">{queueItems.length} loaded</StatusBadge>{queueItems.length > 1 ? <select aria-label="Review item" value={String(itemId(current, isTopic, effectiveSubjectKind))} onChange={(event) => setSelectedSubject(selectedItemId(event.target.value, isTopic, effectiveSubjectKind))}>{queueItems.map((item) => <option key={itemId(item, isTopic, effectiveSubjectKind)} value={itemId(item, isTopic, effectiveSubjectKind)}>#{itemId(item, isTopic, effectiveSubjectKind)} · {itemTitle(item, effectiveSubjectKind).slice(0, 72)}</option>)}</select> : null}</>}>
          <QueryState loading={queueLoading} error={!queueItems.length ? queueError : null} staleError={queueItems.length ? queueError : null} empty={!current} emptyLabel="This review queue is complete" refreshing={queueRefreshing} onRetry={() => void (isTopic ? topicQueue.refetch() : genericQueue.refetch())}>
            <div className="review-subject"><CheckSquare size={22} /><div><strong>{current ? itemTitle(current, effectiveSubjectKind) : ''}</strong><small>{itemContext(current)}</small></div></div>
            <dl className="evidence-grid">{evidenceRows.map(([key, value]) => <div key={key}><dt>{key.replaceAll('_', ' ')}</dt><dd>{typeof value === 'object' ? JSON.stringify(value) : String(value ?? '')}</dd></div>)}</dl>
            {!isTopic ? <label className="field"><span>Review note</span><textarea rows={3} value={note} onChange={(event) => setNote(event.target.value)} /></label> : null}
            <div className="label-actions">{vocabulary.map((value) => <button type="button" disabled={label.isPending || !current} key={value} onClick={() => current && label.mutate({ value, item: current })}>{value.replaceAll('_', ' ')}</button>)}</div>
            <button type="button" className="secondary history-button" onClick={() => current && setHistorySubject(itemId(current, isTopic, effectiveSubjectKind))}><History size={17} />History</button>
            <CursorLoadMore hasMore={isTopic ? topicQueue.hasNextPage : genericQueue.hasNextPage} loading={isTopic ? topicQueue.isFetchingNextPage : genericQueue.isFetchingNextPage} error={isTopic ? cursorLoadError(topicQueue) : cursorLoadError(genericQueue)} onLoad={() => void (isTopic ? topicQueue.fetchNextPage() : genericQueue.fetchNextPage())} onRetry={() => void (isTopic ? topicQueue.fetchNextPage() : genericQueue.fetchNextPage())} label="Load more review items" />
          </QueryState>
        </PageSection>

        <PageSection title="Label History" actions={latest ? <StatusBadge tone={toneFor(latest.label)}>{latest.label ?? 'unknown'} · latest</StatusBadge> : undefined}>
          {historySubject === null ? <div className="state">Select History on a review item</div> : (
            <QueryState loading={history.isPending} error={!historyItems.length ? history.error : null} staleError={historyItems.length && !history.isFetchNextPageError ? history.error : null} empty={!historyItems.length} emptyLabel="No labels have been recorded for this subject" refreshing={history.isFetching && !history.isPending && !history.isFetchingNextPage} onRetry={() => void history.refetch()}>
              <div className="data-list dense">{historyItems.map((record) => <div className="label-history-row" key={record.id}><div className="data-row"><div><strong>{record.label ?? 'unknown'}</strong><small>{formatUnix(record.created_at)} · {record.reviewer ?? 'unknown reviewer'}{record.note ? ` · ${record.note}` : ''}</small></div><StatusBadge tone={toneFor(record.label)}>#{record.id}</StatusBadge></div>{record.evidence ? <details className="detail-section"><summary>Evidence</summary><JsonBlock value={record.evidence} /></details> : null}</div>)}</div>
              <CursorLoadMore hasMore={history.hasNextPage} loading={history.isFetchingNextPage} error={cursorLoadError(history)} onLoad={() => void history.fetchNextPage()} onRetry={() => void history.fetchNextPage()} label="Older labels" />
              <div className="correction-box"><label className="field"><span>Correction note</span><textarea rows={2} value={correctionNote} onChange={(event) => setCorrectionNote(event.target.value)} /></label><div className="label-actions">{vocabulary.map((value) => <button className="secondary" type="button" disabled={correction.isPending || value === latest?.label} key={value} onClick={() => correction.mutate(value)}>{value.replaceAll('_', ' ')}</button>)}</div></div>
            </QueryState>
          )}
          <form className="history-lookup" onSubmit={openHistory}><label className="field"><span>Open existing subject by ID</span><input type="text" inputMode="numeric" pattern={!isTopic && isCaptureSubject(effectiveSubjectKind) ? '[0-9]+' : '-?(0|[1-9][0-9]*)'} value={historySubjectInput} onChange={(event) => setHistorySubjectInput(event.target.value)} /></label><button className="secondary" type="submit" disabled={!historySubjectInput}>Open history</button></form>
        </PageSection>
      </div>
    </div>
  );
};
