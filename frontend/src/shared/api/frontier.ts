export interface SweepSnapshot {
  persisted_cursor: number;
  sweep_started_at: number;
  fixed_tail: number;
  threshold_round: number;
  urgency_policy_state: string;
}
