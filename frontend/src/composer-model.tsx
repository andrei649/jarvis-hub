/* H364: the model for one message, chosen in the composer's Options.

   The hub says what may be chosen (`GET /api/chat/models`): this hub's local models, and each
   cloud provider that is set up, with why it cannot be used now. The choice goes out with the
   message (`provider`, `model`) and is gone after it; nothing is saved. When that model cannot
   answer, the hub refuses the message and says why, and the draft stays here. */
import React, { useEffect, useId, useState } from 'react';
import { apiGet } from './api/client';
import { modelFacts, type ModelAbout } from './model-facts';

export type TurnModel = { provider: string; model: string };
type Row = { provider: string; model: string; about: ModelAbout | null };
type Cloud = { provider: string; name: string; problem: string; models: { model: string; about: ModelAbout | null }[] };
type Offered = { local: Row[]; cloud: Cloud[] };

const LOCAL: Record<string, string> = { 'lm-studio': 'LM Studio', ollama: 'Ollama' };
const words = (lang: string) => lang === 'ro' ? {
  label: 'Model doar pentru acest mesaj', own: 'modelul conversației', loading: 'Se citesc modelele…',
  failed: 'Modelele nu au putut fi citite. Închide și deschide meniul ca să reîncerci.',
  help: 'Nu se salvează nimic. Dacă modelul nu poate răspunde, mesajul e refuzat și ciorna rămâne.',
  only: 'Doar acest mesaj', drop: 'Renunță la modelul ales', here: 'rulează pe serverul local al hub-ului',
  blocked: 'Un model ales pentru un singur mesaj merge doar cu text simplu. Renunță la el sau la ce ai atașat.',
  sending: 'Mesajul se trimite.',
} : {
  label: 'Model for this message only', own: "the conversation's model", loading: 'Reading the models…',
  failed: 'The models could not be read. Close and open the menu to try again.',
  help: 'Nothing is saved. If the model cannot answer, the message is refused and your draft stays.',
  only: 'This message only', drop: 'Drop the chosen model', here: "runs on the hub's local server",
  blocked: 'A model for one message goes with plain text only. Drop it, or remove what is attached.',
  sending: 'The message is being sent.',
};
export const turnModelWords = words;

export function ComposerModel({ lang, open, value, disabled, onChange }: {
  lang: string; open: boolean; value: TurnModel | null; disabled: boolean; onChange: (model: TurnModel | null) => void;
}) {
  const [offered, setOffered] = useState<Offered | null>(null);
  const [failed, setFailed] = useState(false);
  const id = useId(), helpId = useId();
  const s = words(lang);
  useEffect(() => {
    if (!open) return undefined;
    let current = true;
    setFailed(false);
    apiGet<Offered>('/api/chat/models', { admin: true })
      .then(got => {
        if (!Array.isArray(got?.local) || !Array.isArray(got?.cloud)) throw new Error('invalid models');
        if (current) setOffered(got);
      })
      .catch(() => { if (current) { setOffered(null); setFailed(true); } });
    return () => { current = false; };
  }, [open]);
  const key = (row: TurnModel) => JSON.stringify([row.provider, row.model]);
  const rows: Row[] = offered ? [...offered.local, ...offered.cloud.flatMap(c => c.models.map(m => ({ ...m, provider: c.provider })))] : [];
  const chosen = value && rows.find(row => key(row) === key(value));
  const servers = [...new Set((offered?.local || []).map(row => row.provider))];
  return <div className="n-tmenu__choice">
    <label className="n-tmenu__help" htmlFor={id}>{s.label}</label>
    <select id={id} className="n-input" value={value ? key(value) : ''} disabled={disabled || !offered} aria-describedby={helpId}
      onChange={event => {
        const row = rows.find(item => key(item) === event.target.value);
        onChange(row ? { provider: row.provider, model: row.model } : null);
      }}>
      <option value="">{s.own}</option>
      {value && !chosen && <option value={key(value)}>{value.model}</option>}
      {servers.map(server => <optgroup key={server} label={LOCAL[server] || server}>
        {offered!.local.filter(row => row.provider === server).map(row => <option key={key(row)} value={key(row)}>{row.model}</option>)}
      </optgroup>)}
      {(offered?.cloud || []).map(cloud => <optgroup key={cloud.provider} label={cloud.name} disabled={!!cloud.problem}>
        {cloud.models.map(m => <option key={m.model} value={key({ provider: cloud.provider, model: m.model })}>{m.model}</option>)}
      </optgroup>)}
    </select>
    {chosen && <span className="n-tmenu__help">{LOCAL[chosen.provider] ? s.here : modelFacts(chosen.about, lang)}</span>}
    {(offered?.cloud || []).filter(cloud => cloud.problem).map(cloud =>
      <span key={cloud.provider} className="n-tmenu__help">{cloud.name}: {cloud.problem}.</span>)}
    {!offered && <span className="n-tmenu__help" role="status">{failed ? s.failed : s.loading}</span>}
    <span className="n-tmenu__help" id={helpId}>{s.help}</span>
  </div>;
}
