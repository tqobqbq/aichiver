import { useMutation, useQuery, useQueryClient, type QueryKey } from '@tanstack/react-query';
import { formatTimestamp } from '@/shared/lib/format';
import { useToast } from '@/shared/lib/toast';

export const useDisplayCountsQuery = <T,>(queryKey: QueryKey, read: (recompute?: boolean) => Promise<T>) => {
  const queryClient = useQueryClient();
  const { pushError } = useToast();
  const query = useQuery({ queryKey, queryFn: () => read() });
  const recompute = useMutation({
    mutationFn: () => read(true),
    onSuccess: async (data) => {
      // Discard older live reads before publishing the newly read counts.
      await queryClient.cancelQueries({ queryKey, exact: true });
      queryClient.setQueryData(queryKey, data);
    },
    onError: (error) => pushError('Could not refresh counts', error),
  });
  return { query, recompute };
};

/** The instant the backend read the counts, including the stored URL estimate. */
export const CountsStamp = ({ computedAt, busy, onRecompute }: {
  computedAt: number;
  busy: boolean;
  onRecompute: () => void;
}) => <>
  <span className="timestamp">Updated {formatTimestamp(computedAt)}</span>
  <button className="secondary small" type="button" disabled={busy} aria-busy={busy} onClick={onRecompute}>Refresh counts</button>
</>;

export const estimatedUrlCount = (total: number | null) =>
  total === null ? 'URL estimate unavailable' : `About ${total.toLocaleString()} URLs`;
