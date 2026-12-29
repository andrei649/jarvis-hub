/* H377: one provider's models, with what each costs and can do, before one is chosen.

   The rows come with the Integrations listing: what the hub knows itself, no provider asked.
   "Read the list from …" asks the provider (`POST …/{id}/models`, one free read) for all it has;
   OpenRouter publishes its prices there, so those are its own and current. What nobody recorded
   reads "unknown", never zero or "no". Picking a row fills the Model field; choosing it stays with
   the button there, with its key and its questions. */
import React, { useMemo, useState } from 'react';
import { apiPost } from '../api/client';
import { abilityWords, longPriceWords, priced, type ModelAbout } from '../model-facts';
import { inpS, mono } from '../panel-kit';
import { sentence } from './model-in-use';

export type ModelRow = { model: string; data_policy?: string; about: (ModelAbout & { price_from?: string }) | null };
const SHOWN = 40;
const small = { fontSize: 'var(--n-fs-meta)' } as const;
const cell = { padding: '2px 8px 2px 0', textAlign: 'left', verticalAlign: 'top' } as const;
/** `claude-sonnet-4.6`, `Claude Sonnet 4 6` and `claude-sonnet-4-6` find the same model. */
const spelled = (text: string) => text.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
const dollars = (amount: number) => `$${amount.toLocaleString('en-US', { maximumFractionDigits: 3 })}`;
const HEADS = ['Model', 'In, per million', 'Out, per million', 'What it can do'];

export function ProviderModels({ id, name, rows, chosen, value, readable, anyModel, onPick }: {
  id: string; name: string; rows: ModelRow[]; chosen: string; value: string; readable: boolean; anyModel: boolean;
  onPick: (model: string) => void;
}) {
  const [read, setRead] = useState<{ models: ModelRow[]; complete: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState('');
  const [query, setQuery] = useState('');
  const all = read ? read.models : rows;
  const found = useMemo(() => {
    const words = spelled(query).split(' ').filter(Boolean);
    return all.filter(row => words.every(word => spelled(row.model).includes(word)));
  }, [all, query]);
  const load = () => {
    setBusy(true); setFailed('');
    apiPost<{ models: ModelRow[]; complete: boolean }>(`/api/admin/integrations/${id}/models`, {}, { admin: true })
      .then(got => {
        if (!Array.isArray(got?.models)) throw new Error('invalid list');
        setRead({ models: got.models, complete: got.complete !== false });
      })
      .catch((err: any) => setFailed(`not read · ${sentence(err)}`))
      .finally(() => setBusy(false));
  };
  // Nerva's own prices and those of its model list were read on different days.
  const days = [...new Set(all.map(row => row.about?.price_checked).filter(Boolean))].sort();
  const checked = days.length > 1 ? `days from ${days[0]} to ${days[days.length - 1]}` : days[0];
  const live = all.some(row => row.about?.price_from === 'provider');
  const searchId = `find-${id}`;
  return (
    <div style={{ marginTop: 6 }}>
      <div style={{ ...small, display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        {all.length > 8 && <><label htmlFor={searchId}>Find a model</label>
          <input id={searchId} type="search" value={query} onChange={ev => setQuery(ev.target.value)} style={{ ...inpS, minWidth: 160 }} /></>}
        <button className="tool-btn" disabled={busy || !readable} onClick={load}>{busy ? 'reading…' : `read the list from ${name}`}</button>
        {!readable && <span>needs a key first</span>}
        {read && <span role="status">{read.models.length} models{read.complete ? '' : ', the first part of its list'}</span>}
      </div>
      {failed && <div role="status" style={{ ...small, color: 'var(--amber)', marginTop: 4 }}>{failed}</div>}
      {found.length > 0 && <div style={{ overflowX: 'auto' }}>
        <table aria-label={`${name} models`} style={{ ...small, borderCollapse: 'collapse', marginTop: 4 }}>
          <thead><tr>{HEADS.map(head => <th key={head} scope="col" style={cell}>{head}</th>)}</tr></thead>
          <tbody>{found.slice(0, SHOWN).map(row => (
            <tr key={row.model}>
              <td style={cell}>
                <button className="tool-btn" aria-pressed={value.trim() === row.model} aria-label={`pick ${row.model}`}
                  onClick={() => onPick(row.model)}><span style={mono}>{row.model}</span></button>
                {row.model === chosen && ' in use'}
              </td>
              <td style={cell}>{priced(row.about) ? dollars(row.about.input_usd) : 'unknown'}</td>
              <td style={cell}>{priced(row.about) ? dollars(row.about.output_usd) : 'unknown'}</td>
              <td style={cell}>{abilityWords(row.about).join(' · ')}{priced(row.about) && longPriceWords(row.about.long_prices).replace('; ', ' · ')}{row.data_policy === 'trains-on-inputs' && ' · may train on your prompts'}{row.about?.retired && ' · retired by its maker'}</td>
            </tr>))}</tbody>
        </table>
      </div>}
      {found.length > SHOWN && <div style={small}>{found.length - SHOWN} more. Add a word to the search.</div>}
      {!found.length && <div style={{ ...small, marginTop: 4 }}>
        {query.trim() ? 'No model here has that name.'
          : `Nerva has no model list of its own for ${name}. ${readable ? 'Read its list, or type' : 'Type'} a model ID.`}
        {query.trim() && anyModel ? ' Type its ID in Model if you know it.' : ''}
      </div>}
      <div style={{ ...small, color: 'var(--ink-2)', marginTop: 4 }}>
        {live ? `Prices are ${name}'s own, from the list just read. ` : checked ? `List prices as checked on ${checked}, in US dollars. ` : ''}
        They are not what one message costs. With a daily cloud limit set, one message with an unknown price holds cloud requests until the next UTC day.
      </div>
    </div>
  );
}
