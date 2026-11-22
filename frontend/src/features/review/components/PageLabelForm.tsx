import { useState } from 'react';
import type { DiscoveryLabel, PageLabel, TopicReviewItem } from '../types';
import { DiscoveryLabelSelect } from './DiscoveryLabelSelect';
import { PageLabelActions } from './PageLabelActions';

export const PageLabelForm = ({
  item, defaultDiscovery, disabled, correction = false, onLabel,
}: {
  item: TopicReviewItem;
  defaultDiscovery: DiscoveryLabel;
  disabled: boolean;
  correction?: boolean;
  onLabel: (label: PageLabel, discovery: DiscoveryLabel) => void;
}) => {
  const [override, setOverride] = useState<DiscoveryLabel | null>(null);
  const hasEvidence = item.evidence_complete;
  const discovery = hasEvidence ? override ?? defaultDiscovery : 'unknown';

  return <>
    {!hasEvidence ? <p className="evidence-warning">
      {correction
        ? 'Current page evidence is incomplete. Refresh the capture before correcting.'
        : 'Current page evidence is incomplete. Abstain is the only valid decision.'}
    </p> : null}
    <DiscoveryLabelSelect
      name={correction ? 'Correct discovery value' : 'Discovery value'}
      value={discovery}
      disabled={!hasEvidence || disabled}
      onChange={setOverride}
    />
    <PageLabelActions
      keyboard={!correction}
      secondary={correction}
      ariaLabelPrefix={correction ? 'Correct to' : undefined}
      canPersist={hasEvidence}
      canAbstain={!correction || (hasEvidence && discovery !== 'unknown')}
      disabled={disabled}
      onLabel={(value) => onLabel(value, discovery)}
    />
  </>;
};
