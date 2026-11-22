import { useEffect, useEffectEvent } from 'react';
import type { PageLabel } from '../types';

const ACTIONS: ReadonlyArray<{ label: PageLabel; key: string; letter: string }> = [
  { label: 'strong', key: '1', letter: 's' },
  { label: 'weak', key: '2', letter: 'w' },
  { label: 'irrelevant', key: '3', letter: 'i' },
  { label: 'abstain', key: '4', letter: 'a' },
];

const isTypingTarget = (target: EventTarget | null): boolean => {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable || ['SELECT', 'TEXTAREA'].includes(target.tagName)) return true;
  return target instanceof HTMLInputElement && !['button', 'checkbox', 'radio'].includes(target.type);
};

export const PageLabelActions = ({
  onLabel,
  disabled = false,
  canPersist = true,
  canAbstain = true,
  keyboard = false,
  secondary = false,
  ariaLabelPrefix,
}: {
  onLabel: (label: PageLabel) => void;
  disabled?: boolean;
  canPersist?: boolean;
  canAbstain?: boolean;
  keyboard?: boolean;
  secondary?: boolean;
  ariaLabelPrefix?: string;
}) => {
  const onKeyDown = useEffectEvent((event: KeyboardEvent) => {
    if (event.repeat || event.ctrlKey || event.metaKey || event.altKey || isTypingTarget(event.target)) return;
    const pressed = event.key.toLowerCase();
    const action = ACTIONS.find(({ key, letter }) => pressed === key || pressed === letter);
    if (!action || !(action.label === 'abstain' ? canAbstain : canPersist)) return;
    event.preventDefault();
    onLabel(action.label);
  });
  useEffect(() => {
    if (!keyboard || disabled) return undefined;
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [disabled, keyboard]);

  return (
    <div className="page-label-actions" aria-label="Page label actions">
      {ACTIONS.map(({ label, key, letter }) => (
        <button
          aria-keyshortcuts={keyboard ? `${key} ${letter.toUpperCase()}` : undefined}
          aria-label={ariaLabelPrefix ? `${ariaLabelPrefix} ${label}` : label}
          className={secondary || label === 'abstain' ? 'secondary' : ''}
          disabled={disabled || !(label === 'abstain' ? canAbstain : canPersist)}
          key={label}
          type="button"
          onClick={() => onLabel(label)}
        >
          <span>{label[0].toUpperCase() + label.slice(1)}</span>
          {keyboard ? <kbd>{key}</kbd> : null}
        </button>
      ))}
    </div>
  );
};
