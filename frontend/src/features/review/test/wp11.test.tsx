import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { reviewApi } from '@/features/review/api';
import { ReviewPage } from '@/features/review/Page';
import { PageLabelActions } from '@/features/review/components/PageLabelActions';
import type { LearningStatusPayload, TermCandidate, TopicReviewItem } from '@/features/review/types';
import { ApiError } from '@/shared/api/client';
import { ToastProvider } from '@/shared/lib/toast';

const evidence = (text: string) => ({
  feature_schema_version: 1,
  readable_text: text,
  readable_text_truncated_for_review: false,
  readable_char_count: text.length,
  token_count: 4,
  feature_count: 7,
  feature_vector_truncated: false,
  keyword_matches: [{ term: 'archive', kind: 'approved', occurrences: 2 }],
  dom: {
    is_probably_readable: true,
    paragraph_count: 2,
    content_block_count: 2,
    candidate_content_block_count: 2,
    template_noise_ratio: 0.1,
    region_counts: { main: 2 },
    language: 'en',
  },
});

const page = (urlId: number, name: string): TopicReviewItem => ({
  url_id: urlId,
  url: `https://example.com/${name}`,
  observed_capture_id: String(urlId + 100),
  review_reason: 'uncertain-topic',
  evidence_complete: true,
  page_evidence: evidence(`${name} readable archive content`),
  page_direct_model: {
    mean: 0.62,
    trust: 0.8,
    disagreement: 0.12,
    evidence_count: 14,
    lineage: 'page-lineage',
    served_update_counter: 31,
  },
  current_projection: { discovery: null, d: 0.6, e1: 0.2, v: 0.68 },
});

const termCandidate = (): TermCandidate => ({
  term: 'web archive', status: 'candidate', support: 0.8, occurrences: 2,
  independent_support: 0, soft_support: 0.8, cohesion: 0.9,
  boundary_entropy: 0.5, direct_score: 0.1, score: 0.2,
});

const termWithoutStatistics = (): TermCandidate => ({
  ...termCandidate(), support: 0, occurrences: 0, soft_support: 0,
});

const renderPage = () => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Number.POSITIVE_INFINITY },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider><ReviewPage /></ToastProvider>
    </QueryClientProvider>,
  );
};

const mockBase = () => {
  vi.spyOn(reviewApi, 'currentLabel').mockResolvedValue({ subject: { url_id: 1, url: 'https://example.com/history' }, review_item: null, label: null });
};

afterEach(() => vi.restoreAllMocks());

describe('WP-11 page review', () => {
  it('submits a discovery-only judgment independently of direct content', async () => {
    mockBase();
    const item = page(1, 'directory');
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [item], has_more: false, next_cursor: null });
    const save = vi.spyOn(reviewApi, 'topicLabel').mockResolvedValue({
      persisted: true, id: 11, url_id: 1, label: 'abstain', discovery: 'useful', source: 'human',
    });
    renderPage();
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText('Discovery value'), 'useful');
    await user.click(screen.getByRole('button', { name: /^abstain$/ }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({
      url_id: 1, observed_capture_id: '101', label: 'abstain', discovery: 'useful',
    }));
    expect(screen.getByText('Page label updated')).toBeInTheDocument();
  });

  it('maps all documented page-label keyboard shortcuts', async () => {
    const onLabel = vi.fn();
    render(<PageLabelActions keyboard onLabel={onLabel} />);
    const user = userEvent.setup();

    await user.keyboard('1234');

    expect(onLabel.mock.calls.map(([label]) => label)).toEqual([
      'strong',
      'weak',
      'irrelevant',
      'abstain',
    ]);
  });

  it('supports blind keyboard labeling, strict evidence payloads, and automatic advance', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [page(1, 'first'), page(2, 'second')], has_more: false, next_cursor: null });
    const append = vi.spyOn(reviewApi, 'topicLabel').mockResolvedValue({ persisted: true, id: 11, url_id: 1, label: 'strong', discovery: 'unknown', source: 'human' });

    renderPage();
    const user = userEvent.setup();
    expect(await screen.findByText('first readable archive content')).toBeInTheDocument();
    expect(screen.getByText('62%')).toBeInTheDocument();
    expect(screen.getByText(/The latest valid label replaces the previous label/i)).toBeInTheDocument();

    await user.click(screen.getByLabelText('Blind mode'));
    expect(screen.queryByText('62%')).not.toBeInTheDocument();
    expect(screen.queryByText('uncertain-topic')).not.toBeInTheDocument();
    expect(screen.queryByText('archive')).not.toBeInTheDocument();
    expect(screen.getByText(/Rule hints.*PageDirectModel output.*D\/E1\/V projection are hidden/i)).toBeInTheDocument();
    await user.keyboard('1');

    await waitFor(() => expect(append).toHaveBeenCalledTimes(1));
    expect(append.mock.calls[0][0]).toEqual({
      url_id: 1,
      observed_capture_id: '101',
      label: 'strong', discovery: 'unknown',
    });
    expect(await screen.findByText('second readable archive content')).toBeInTheDocument();
  });

  it('appends a correction from a fresh history snapshot after reload', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.mocked(reviewApi.currentLabel).mockResolvedValue({
      subject: { url_id: 7, url: 'https://example.com/corrected' },
      review_item: page(7, 'corrected'),
      label: null,
    });
    const append = vi.spyOn(reviewApi, 'topicLabel').mockResolvedValue({ persisted: true, id: 12, url_id: 7, label: 'weak', discovery: 'unknown', source: 'human' });

    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText('Open existing subject by ID'), '7');
    await user.click(screen.getByRole('button', { name: 'Open label' }));
    const correct = await screen.findByRole('button', { name: 'Correct to weak' });
    await waitFor(() => expect(correct).toBeEnabled());
    await user.click(correct);

    await waitFor(() => expect(append).toHaveBeenCalledWith({
      url_id: 7,
      observed_capture_id: '107',
      label: 'weak', discovery: 'unknown',
    }));
  });

  it('prefers the fresh history capture over the queue snapshot for corrections', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [page(1, 'queued')], has_more: false, next_cursor: null });
    const fresh = page(1, 'fresh-history');
    fresh.observed_capture_id = '202';
    vi.mocked(reviewApi.currentLabel).mockResolvedValue({
      subject: { url_id: 1, url: fresh.url },
      review_item: fresh,
      label: null,
    });
    const append = vi.spyOn(reviewApi, 'topicLabel').mockResolvedValue({ persisted: true, id: 12, url_id: 1, label: 'strong', discovery: 'unknown', source: 'human' });

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Current label' }));
    await user.click(await screen.findByRole('button', { name: 'Correct to strong' }));

    await waitFor(() => expect(append).toHaveBeenCalledWith(expect.objectContaining({
      url_id: 1,
      observed_capture_id: '202',
    })));
  });

  it('refreshes history evidence after a stale-capture conflict', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    let historyGeneration = 0;
    const history = vi.mocked(reviewApi.currentLabel).mockImplementation(async () => {
      historyGeneration += 1;
      const snapshot = page(7, `corrected-${historyGeneration}`);
      snapshot.observed_capture_id = historyGeneration === 1 ? '208' : '309';
      return {
        subject: { url_id: 7, url: snapshot.url },
        review_item: snapshot,
        label: null,
      };
    });
    const append = vi.spyOn(reviewApi, 'topicLabel')
      .mockRejectedValueOnce(new ApiError(409, 'Conflict', 'page evidence changed'))
      .mockResolvedValueOnce({ persisted: true, id: 13, url_id: 7, label: 'strong', discovery: 'unknown', source: 'human' });

    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText('Open existing subject by ID'), '7');
    await user.click(screen.getByRole('button', { name: 'Open label' }));
    await user.click(await screen.findByRole('button', { name: 'Correct to strong' }));

    await waitFor(() => expect(history.mock.calls.length).toBeGreaterThanOrEqual(2));
    await user.click(await screen.findByRole('button', { name: 'Correct to strong' }));
    await waitFor(() => expect(append).toHaveBeenLastCalledWith(expect.objectContaining({
      observed_capture_id: '309',
    })));
  });

  it('shows only durable status fields and never renders live process counters', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    const status = {
      policy: { available: true, version: 'policy-v2', mode: 'shadow', predict: true, update: true, admission: false, ordinary_gate: false, expansion_in_value: false },
      checkpoints: { families: [{ family: 'page_direct', state: 'committed', lineage: 'lineage-4', feature_schema_version: 1, calibration_contract: 'calibration-v1', sample_count: 25, member_update_counts: [25, 24, 26] }] },
      sweep: { cursor: 40, fixed_tail: 100, threshold_round: 7, urgency_policy_state: '{"mode":"pure-id-high-recall-v1"}', sweep_started_at: 1000, completion: 0.4 },
      rpc_latency: 'LIVE-RPC-SECRET',
      fast_lane_live_size: 'LIVE-FAST-SECRET',
      uncheckpointed_update_count: 'LIVE-UPDATE-SECRET',
    } as unknown as LearningStatusPayload;
    vi.spyOn(reviewApi, 'learningStatus').mockResolvedValue(status);

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('tab', { name: 'Learning Status' }));
    expect(await screen.findByText('lineage-4')).toBeInTheDocument();
    expect(screen.getByText('40%')).toBeInTheDocument();
    expect(screen.getByText('{"mode":"pure-id-high-recall-v1"}')).toBeInTheDocument();
    expect(screen.queryByText(/LIVE-RPC-SECRET|LIVE-FAST-SECRET|LIVE-UPDATE-SECRET/)).not.toBeInTheDocument();
  });

  it('allows human term decisions from current statistics below the recommendation threshold', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    const term = termCandidate();
    vi.spyOn(reviewApi, 'termCandidates').mockResolvedValue({ items: [term] });
    const decide = vi.spyOn(reviewApi, 'termDecision').mockResolvedValue({});

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('tab', { name: 'Term Candidates' }));
    const candidate = await screen.findByText('web archive');
    expect(screen.getByText('Current word statistics')).toBeInTheDocument();
    await user.click(within(candidate.closest('article') as HTMLElement).getByRole('button', { name: 'Pin' }));

    await waitFor(() => expect(decide).toHaveBeenCalledWith('web archive', { decision: 'pin' }));
  });

  it('runs LLM batches only on request and continues past abstained or missing evidence', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    const batch = vi.spyOn(reviewApi, 'llmLabelsBatch').mockResolvedValueOnce({
      requested_limit: 25, processed_count: 25, persisted_count: 10, abstained_count: 5,
      skipped_no_evidence_count: 10, has_more: true, next_cursor: 'opaque/next',
    }).mockResolvedValueOnce({
      requested_limit: 25, processed_count: 2, persisted_count: 2, abstained_count: 0,
      skipped_no_evidence_count: 0, has_more: false, next_cursor: null,
    });
    renderPage();
    const user = userEvent.setup();
    expect(batch).not.toHaveBeenCalled();
    await user.click(await screen.findByRole('button', { name: 'Run LLM batch (25 pages)' }));
    expect(batch).toHaveBeenNthCalledWith(1, null);
    expect(await screen.findByText('Last LLM batch: 10 saved, 5 abstained, 10 without evidence.')).toBeInTheDocument();
    await user.click(await screen.findByRole('button', { name: 'Continue LLM batch (25 pages)' }));
    expect(batch).toHaveBeenNthCalledWith(2, 'opaque/next');
    expect(await screen.findByRole('button', { name: 'Run LLM batch (25 pages)' })).toBeInTheDocument();
  });

  it('allows correcting a reviewed term after its statistics expire', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    const term: TermCandidate = {
      ...termWithoutStatistics(),
      status: 'pin',
    };
    vi.spyOn(reviewApi, 'termCandidates').mockResolvedValue({ items: [term] });
    const decide = vi.spyOn(reviewApi, 'termDecision').mockResolvedValue({});

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('tab', { name: 'Term Candidates' }));
    const article = (await screen.findByText('web archive')).closest('article') as HTMLElement;
    expect(within(article).getByText('pin')).toBeInTheDocument();
    expect(within(article).queryByRole('button', { name: 'Abstain' })).not.toBeInTheDocument();
    await user.click(within(article).getByRole('button', { name: 'Exclude' }));

    await waitFor(() => expect(decide).toHaveBeenCalledWith('web archive', { decision: 'veto' }));
    expect(await screen.findByText('Term decision recorded')).toBeInTheDocument();
  });
});
