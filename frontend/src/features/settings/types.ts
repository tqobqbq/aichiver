export interface SettingItem {
  key: string;
  type: 'bool' | 'int' | 'float';
  description: string;
  category: string;
  apply_mode: 'live' | 'next-run' | 'restart-required';
  minimum?: number | null;
  maximum?: number | null;
  default_value: boolean | number;
  override_value?: boolean | number | null;
  active_value: boolean | number;
  pending_value?: boolean | number | null;
  restart_targets?: string[];
  updated_at?: number | null;
}

interface ReadOnlySetting {
  key: string;
  value?: unknown;
  apply_mode?: 'restart-required';
}

export interface SettingsPayload {
  editable?: SettingItem[];
  read_only?: ReadOnlySetting[];
}
