import type { DiscoveryLabel } from '../types';

export const DiscoveryLabelSelect = ({ value, onChange, disabled, name = 'Discovery value' }: {
  value: DiscoveryLabel;
  onChange: (value: DiscoveryLabel) => void;
  disabled?: boolean;
  name?: string;
}) => (
  <label className="field">
    <span>{name}</span>
    <select aria-label={name} value={value} onChange={(event) => onChange(event.target.value as DiscoveryLabel)} disabled={disabled}>
      <option value="unknown">Unknown</option>
      <option value="useful">Useful entry to topic content</option>
      <option value="not_useful">No useful entry to topic content</option>
    </select>
  </label>
);
