import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { reviewApi } from '@/features/review/api';
import { ReviewPage } from '@/features/review/Page';
import { PageLabelActions } from '@/features/review/components/PageLabelActions';
import type { LearningStatusPayload, TopicReviewItem } from '@/features/review/types';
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
  current_projection: { d: 0.6, e1: 0.2, v: 0.68 },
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
  vi.spyOn(reviewApi, 'topicHistory').mockResolvedValue({ subject: { url_id: 1, url: 'https://example.com/history' }, review_item: null, items: [], authoritative: null, latest: null, latest_append: null, has_more: false, next_cursor: null });
};

afterEach(() => vi.restoreAllMocks());

describe('WP-11 page review', () => {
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
    const append = vi.spyOn(reviewApi, 'topicLabel').mockResolvedValue({ persisted: true, id: 11, url_id: 1, label: 'strong', source: 'human' });

    renderPage();
    const user = userEvent.setup();
    expect(await screen.findByText('first readable archive content')).toBeInTheDocument();
    expect(screen.getByText('62%')).toBeInTheDocument();
    expect(screen.getByText(/Existing link gradients are not retroactively undone/i)).toBeInTheDocument();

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
      label: 'strong',
      confidence: 1,
      reason_codes: ['human_review'],
      evidence: [{ code: 'readable_text', excerpt: 'first readable archive content' }],
    });
    expect(await screen.findByText('second readable archive content')).toBeInTheDocument();
  });

  it('appends a correction from a fresh history snapshot after reload', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.mocked(reviewApi.topicHistory).mockResolvedValue({
      subject: { url_id: 7, url: 'https://example.com/corrected' },
      review_item: page(7, 'corrected'),
      items: [],
      authoritative: null,
      latest: null,
      latest_append: null,
      has_more: false,
      next_cursor: null,
    });
    const append = vi.spyOn(reviewApi, 'topicLabel').mockResolvedValue({ persisted: true, id: 12, url_id: 7, label: 'weak', source: 'human' });

    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText('Open existing subject by ID'), '7');
    await user.click(screen.getByRole('button', { name: 'Open history' }));
    const correct = await screen.findByRole('button', { name: 'Correct to weak' });
    await waitFor(() => expect(correct).toBeEnabled());
    await user.click(correct);

    await waitFor(() => expect(append).toHaveBeenCalledWith({
      url_id: 7,
      observed_capture_id: '107',
      label: 'weak',
      confidence: 1,
      reason_codes: ['human_review'],
      evidence: [{ code: 'readable_text', excerpt: 'corrected readable archive content' }],
    }));
  });

  it('prefers the fresh history capture over the queue snapshot for corrections', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [page(1, 'queued')], has_more: false, next_cursor: null });
    const fresh = page(1, 'fresh-history');
    fresh.observed_capture_id = '202';
    vi.mocked(reviewApi.topicHistory).mockResolvedValue({
      subject: { url_id: 1, url: fresh.url },
      review_item: fresh,
      items: [],
      authoritative: null,
      latest: null,
      latest_append: null,
      has_more: false,
      next_cursor: null,
    });
    const append = vi.spyOn(reviewApi, 'topicLabel').mockResolvedValue({ persisted: true, id: 12, url_id: 1, label: 'strong', source: 'human' });

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Label history' }));
    await user.click(await screen.findByRole('button', { name: 'Correct to strong' }));

    await waitFor(() => expect(append).toHaveBeenCalledWith(expect.objectContaining({
      url_id: 1,
      observed_capture_id: '202',
      evidence: [{ code: 'readable_text', excerpt: 'fresh-history readable archive content' }],
    })));
  });

  it('refreshes history evidence after a stale-capture conflict', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    let historyGeneration = 0;
    const history = vi.mocked(reviewApi.topicHistory).mockImplementation(async () => {
      historyGeneration += 1;
      const snapshot = page(7, `corrected-${historyGeneration}`);
      snapshot.observed_capture_id = historyGeneration === 1 ? '208' : '309';
      return {
        subject: { url_id: 7, url: snapshot.url },
        review_item: snapshot,
        items: [],
        authoritative: null,
        latest: null,
        latest_append: null,
        has_more: false,
        next_cursor: null,
      };
    });
    const append = vi.spyOn(reviewApi, 'topicLabel')
      .mockRejectedValueOnce(new ApiError(409, 'Conflict', 'page evidence changed'))
      .mockResolvedValueOnce({ persisted: true, id: 13, url_id: 7, label: 'strong', source: 'human' });

    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText('Open existing subject by ID'), '7');
    await user.click(screen.getByRole('button', { name: 'Open history' }));
    await user.click(await screen.findByRole('button', { name: 'Correct to strong' }));

    await waitFor(() => expect(history.mock.calls.length).toBeGreaterThanOrEqual(2));
    await user.click(await screen.findByRole('button', { name: 'Correct to strong' }));
    await waitFor(() => expect(append).toHaveBeenLastCalledWith(expect.objectContaining({
      observed_capture_id: '309',
      evidence: [{ code: 'readable_text', excerpt: 'corrected-2 readable archive content' }],
    })));
  });

  it('shows only durable status fields and never renders live process counters', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    const status = {
      policy: { available: true, version: 'policy-v2', mode: 'shadow', predict: true, update: true, admission: false, ordinary_gate: false, expansion_in_value: false },
      checkpoints: { families: [{ family: 'page_direct', state: 'ready', generation: 4, lineage: 'lineage-4', feature_schema_version: 1, calibration_contract: 'calibration-v1', sample_count: 25, member_update_counts: [25, 24, 26], family_model_digest: 'digest-4' }] },
      sweep: { cursor: 40, fixed_tail: 100, threshold_round: 7, urgency_policy_version: 'urgency-v2', sweep_started_at: 1000, completion: 0.4 },
      feedback: {
        durable_counts_available: false,
        exact_expansion_count: null,
        lower_bound_telemetry_count: null,
        weak_expansion_count: null,
        reason: 'not durably persisted',
      },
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
    expect(screen.getByText('not durably persisted')).toBeInTheDocument();
    const feedback = screen.getByText('Durable feedback counts').closest('div') as HTMLElement;
    expect(within(feedback).getAllByText('Unavailable')).toHaveLength(3);
    expect(within(feedback).queryByText('0')).not.toBeInTheDocument();
    expect(screen.queryByText(/LIVE-RPC-SECRET|LIVE-FAST-SECRET|LIVE-UPDATE-SECRET/)).not.toBeInTheDocument();
  });

  it('submits strict human term decisions from bounded candidate evidence', async () => {
    mockBase();
    vi.spyOn(reviewApi, 'topicQueue').mockResolvedValue({ items: [], has_more: false, next_cursor: null });
    vi.spyOn(reviewApi, 'termCandidates').mockResolvedValue({ items: [{ id: 7, term: 'web archive', status: 'pending', evidence: { excerpt: 'content corpus support' } }] });
    const decide = vi.spyOn(reviewApi, 'termDecision').mockResolvedValue({});

    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('tab', { name: 'Term Candidates' }));
    const candidate = await screen.findByText('web archive');
    await user.click(within(candidate.closest('article') as HTMLElement).getByRole('button', { name: 'Approve' }));

    await waitFor(() => expect(decide).toHaveBeenCalledWith(7, {
      decision: 'approve',
      confidence: 1,
      reason_codes: ['human_review'],
      evidence: [{ code: 'term_candidate_evidence', excerpt: '{"excerpt":"content corpus support"}' }],
    }));
  });
});
