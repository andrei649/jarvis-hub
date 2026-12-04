import React, { useEffect, useState } from 'react';
import type { WorkshopCard } from './types';

interface Props {
  card: WorkshopCard;
  ro: boolean;
  busy: boolean;
  startOpen: boolean;
  pending: boolean;
  onAsk: (instruction: string, versions: number[]) => void;
}

/** The saved card versions are the transcript. Only explicitly selected requests travel with a revision. */
export function CardConversation({ card, ro, busy, startOpen, pending, onAsk }: Props) {
  const [draft, setDraft] = useState('');
  const [chosen, setChosen] = useState<number[]>([]);
  const latest = card.versions[card.versions.length - 1];
  const turns = card.versions.filter(v => v.source_receipt?.instruction);
  const label = ro ? 'Ce vrei să schimbi în acest card?' : 'What should change in this card?';
  const [submitted, setSubmitted] = useState<{ text: string; version: number } | null>(null);
  useEffect(() => {
    if (submitted && latest?.version > submitted.version && latest.source_receipt?.instruction === submitted.text) {
      setDraft(value => value.trim() === submitted.text ? '' : value);
      setChosen([]);
      setSubmitted(null);
    }
  }, [latest?.version, latest?.source_receipt?.instruction, submitted]);

  return <details className="n-ws-thread" open={startOpen || undefined}>
    <summary>{ro ? 'Continuă cu AI' : 'Continue with AI'}</summary>
    <p>{ro
      ? 'Modelul local primește versiunea salvată, contextul planșei și comentariile deschise. Valorile nesalvate din previzualizare rămân în browser.'
      : 'The local model receives the saved version, board context and open comments. Unsaved preview inputs stay in this browser.'}</p>
    {turns.length > 0 && <fieldset>
      <legend>{ro ? 'Cereri anterioare de inclus (opțional, maximum 6)' : 'Earlier requests to include (optional, up to 6)'}</legend>
      {turns.map(v => <label key={v.version}>
        <input type="checkbox" checked={chosen.includes(v.version)}
          disabled={busy || (chosen.length >= 6 && !chosen.includes(v.version))}
          onChange={event => setChosen(event.target.checked
            ? [...chosen, v.version] : chosen.filter(n => n !== v.version))} />
        <span><b>v{v.version}</b> {v.source_receipt?.instruction}
          {v.author === 'imported:unverified' && (ro ? ' (importată)' : ' (imported)')}
        </span>
      </label>)}
    </fieldset>}
    <form onSubmit={event => {
      event.preventDefault();
      const text = draft.trim();
      if (busy || pending || !text) return;
      setSubmitted({ text, version: latest.version });
      onAsk(text, chosen);
    }}>
      <label>{label}
        <textarea className="n-field" rows={3} maxLength={2000} value={draft}
          onChange={event => setDraft(event.target.value)} />
      </label>
      <button type="submit" className="n-btn n-btn--primary" disabled={busy || pending || !draft.trim()}>
        {ro ? 'Propune modificarea' : 'Propose revision'}
      </button>
      {pending && <p role="status">{ro ? 'Verifică sau respinge propunerea deschisă înainte de următoarea cerere.' : 'Review or dismiss the open proposal before the next request.'}</p>}
    </form>
  </details>;
}
