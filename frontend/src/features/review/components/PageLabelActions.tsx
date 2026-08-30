import { useEffect } from 'react';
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
  keyboard = false,
  labels,
  secondary = false,
  ariaLabelPrefix,
}: {
  onLabel: (label: PageLabel) => void;
  disabled?: boolean;
  canPersist?: boolean;
  keyboard?: boolean;
  labels?: readonly PageLabel[];
  secondary?: boolean;
  ariaLabelPrefix?: string;
}) => {
  const actions = labels ? ACTIONS.filter((action) => labels.includes(action.label)) : ACTIONS;

  useEffect(() => {
    if (!keyboard || disabled) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.repeat || event.ctrlKey || event.metaKey || event.altKey || isTypingTarget(event.target)) return;
      const pressed = event.key.toLowerCase();
      const action = actions.find(({ key, letter }) => pressed === key || pressed === letter);
      if (!action || (action.label !== 'abstain' && !canPersist)) return;
      event.preventDefault();
      onLabel(action.label);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [actions, canPersist, disabled, keyboard, onLabel]);

  return (
    <div className="page-label-actions" aria-label="Page label actions">
      {actions.map(({ label, key, letter }) => (
        <button
          aria-keyshortcuts={keyboard ? `${key} ${letter.toUpperCase()}` : undefined}
          aria-label={ariaLabelPrefix ? `${ariaLabelPrefix} ${label}` : label}
          className={secondary || label === 'abstain' ? 'secondary' : ''}
          disabled={disabled || (label !== 'abstain' && !canPersist)}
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
