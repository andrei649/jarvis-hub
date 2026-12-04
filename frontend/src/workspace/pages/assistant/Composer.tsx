/* The question box. Enter sends and Shift+Enter starts a new line (an IME composition is never
   cut short); while an answer streams the send button becomes Stop. The 8 000-character cap is
   the server's (spec §7), counted here before the request is made. On a phone the placeholder is
   the short form, so it is not cut off mid-word. The textarea is reachable through `inputRef`:
   the chat moves focus back to it when the button the person pressed goes away. */
import React, { useEffect, useId, useState } from 'react';
import { useI18n } from '../../i18n';
import { Button, Icon } from '../../ui';

export const MAX_QUESTION = 8000;
const COUNTER_FROM = 7000;

export interface ComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  onStop: () => void;
  phase: 'idle' | 'creating' | 'streaming';
  error: string | null;
  disabled?: boolean;
  placeholder: string;
  /** Used below 600 px instead of `placeholder`. */
  shortPlaceholder?: string;
  inputRef?: React.Ref<HTMLTextAreaElement>;
}

const NARROW = '(max-width: 599px)';

function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(() => typeof window.matchMedia === 'function' && window.matchMedia(NARROW).matches);
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return undefined;
    const query = window.matchMedia(NARROW);
    const onChange = () => setNarrow(query.matches);
    query.addEventListener?.('change', onChange);
    return () => query.removeEventListener?.('change', onChange);
  }, []);
  return narrow;
}

export function Composer({ value, onChange, onSubmit, onStop, phase, error, disabled = false, placeholder, shortPlaceholder, inputRef }: ComposerProps) {
  const { t } = useI18n();
  const narrow = useNarrow();
  const id = `c${useId().replace(/:/g, '')}`;
  const over = value.length > MAX_QUESTION;
  const describedBy = [error ? `${id}-error` : null, `${id}-hint`].filter(Boolean).join(' ');
  return (
    <form
      className={['ws-composer', error && 'has-error'].filter(Boolean).join(' ')}
      onSubmit={(event) => { event.preventDefault(); onSubmit(); }}
      noValidate
    >
      {error && (
        <p className="ws-composer__error" id={`${id}-error`} role="alert">
          <Icon name="alert" size={14} /> <span>{error}</span>
        </p>
      )}
      <div className="ws-composer__box">
        <label htmlFor={id} className="ws-sr-only">{t('chat.composer.label')}</label>
        <textarea
          ref={inputRef} id={id} className="ws-composer__input" rows={2} value={value}
          disabled={disabled}
          placeholder={narrow && shortPlaceholder ? shortPlaceholder : placeholder}
          aria-invalid={Boolean(error) || over || undefined} aria-describedby={describedBy}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
            event.preventDefault();
            if (phase === 'idle' && !disabled) onSubmit();
          }}
        />
        {phase === 'streaming'
          ? <Button variant="secondary" icon="stop" onClick={onStop}>{t('chat.composer.stop')}</Button>
          : <Button variant="primary" type="submit" icon="send" busy={phase === 'creating'} disabled={disabled || !value.trim()}>{t('chat.composer.send')}</Button>}
      </div>
      <p className="ws-composer__hint" id={`${id}-hint`}>
        <span>{t('chat.composer.hint')}</span>
        {value.length >= COUNTER_FROM && (
          <span className={['ws-counter', over && 'is-over'].filter(Boolean).join(' ')}>{t('common.charCount', { count: value.length, max: MAX_QUESTION })}</span>
        )}
      </p>
    </form>
  );
}
