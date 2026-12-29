/* H359: find a model by the name people use, across the providers of this hub.

   The list is on the hub (`GET /api/llm/catalog?find=…`): it came with Nerva and works offline.
   Searching asks no provider. "Update the list" lets the hub read models.dev once
   (`POST /api/llm/catalog/refresh`); nothing of the owner is in that request, and a failure
   leaves the list as it was. Picking a row opens that provider with the exact model filled in;
   choosing it stays there, with its key and its questions. */
import React, { useState } from 'react';
import { opensWith } from '../romanian/words';
import { apiGet, apiPost } from '../api/client';
import { Card, Tag, inpS, mono, note } from '../panel-kit';
import { longPriceWords, type LongPrice } from '../model-facts';
import { sentence } from './model-in-use';

export type About = { name: string; retired: boolean; preview: boolean; context_tokens: number; vision: boolean; tools: boolean;
  efforts: string[]; input_usd: number | null; output_usd: number | null; long_prices?: LongPrice[] | null };
type Offer = About & { read?: string; provider: string; provider_name: string; model: string; keyed: boolean; group: { label: string } | null };
type Found = { model: string; name: string; released: string; offers: Offer[] };
type Listed = { as_of: string; origin: string; problem: string; models: number; providers: number; stale?: boolean; automatic?: boolean;
  find?: { models: Found[]; more: number } };

const small = { fontSize: 'var(--n-fs-meta)' } as const;

/** Limits and list price, in one line. Not what a call will cost. `read`: the day, when it is not the list's. */
export function aboutLine(a: About, read = ''): string {
  return [a.retired && 'retired by its maker', a.preview && 'preview',
    a.context_tokens > 0 && `reads ${a.context_tokens.toLocaleString('en-US')} tokens`,
    a.vision && 'reads images', a.efforts?.length > 0 && `effort ${a.efforts.join(', ')}`,
    a.input_usd != null && a.output_usd != null && `list price $${a.input_usd} in, $${a.output_usd} out per million tokens${longPriceWords(a.long_prices)}`,
    read && `read ${read}`,
  ].filter(Boolean).join(' · ');
}

export function ModelFinder({ onPick }: { onPick: (provider: string, model: string) => void }) {
  const [text, setText] = useState('');
  const [listed, setListed] = useState<Listed | null>(null);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState('');
  const search = (words: string) => {
    if (!words.trim()) return Promise.resolve();
    setBusy(true); setSaid('');
    return apiGet(`/api/llm/catalog?find=${encodeURIComponent(words.trim())}`, { admin: true })
      .then((r: any) => setListed(r))
      .catch((err: any) => { setListed(null); setSaid(`not searched · ${sentence(err)}`); })
      .finally(() => setBusy(false));
  };
  const update = () => {
    setBusy(true); setSaid('');
    apiPost('/api/llm/catalog/refresh', {}, { admin: true })
      .then((r: any) => { setSaid(`updated · ${r.models} models at ${r.providers} providers`); return search(text); })
      .catch((err: any) => setSaid(`not updated · ${sentence(err)}`))
      .finally(() => setBusy(false));
  };
  const found = listed?.find;
  return (
    <Card title="FIND A MODEL">
      <form onSubmit={(ev) => { ev.preventDefault(); void search(text); }} style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <label htmlFor="model-finder" style={small}>Model name</label>
        <input id="model-finder" value={text} maxLength={200} placeholder="opus, or openrouter: glm"
          onChange={(ev) => setText(ev.target.value)} style={{ ...inpS, minWidth: 200 }} />
        <button className="tool-btn" type="submit" disabled={busy || !text.trim()}>find</button>
        <button className="tool-btn" type="button" disabled={busy} onClick={update}>update the list from models.dev</button>
      </form>
      <div style={{ ...note, marginTop: 4 }}>
        {listed ? <>Model list of {String(listed.as_of).slice(0, 10)}{listed.origin === 'refreshed' ? ', updated from models.dev' : ', which came with Nerva'}.
          {listed.stale ? ' It may be out of date: limits and prices are the ones of that day.' : ''}
          {listed.automatic ? ' The hub reads it again once a day.' : ''}
          {listed.problem ? ` ${listed.problem}.` : ''}</> : 'Searching asks no provider. Updating reads one public list and sends nothing of yours.'}
      </div>
      {said && <div role="status" style={{ ...small, marginTop: 4, color: opensWith(said, 'not ') ? 'var(--amber)' : 'var(--ink-2)' }}>{said}</div>}
      {found && <ul aria-label="models found" style={{ listStyle: 'none', margin: '6px 0 0', padding: 0 }}>
        {found.models.map((m) => (
          <li key={m.model} style={{ padding: '4px 0', borderBottom: '1px solid var(--panel-line)' }}>
            <div style={small}><b>{m.name}</b> <span style={{ color: 'var(--ink-2)' }}>released {m.released}</span></div>
            <ul style={{ listStyle: 'none', margin: 0, padding: '0 0 0 10px' }}>
              {m.offers.map((o) => (
                <li key={o.provider} style={{ ...small, display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                  <button className="tool-btn" aria-label={`open ${o.provider_name} with ${o.model}`} onClick={() => onPick(o.provider, o.model)}>{o.provider_name}</button>
                  {o.keyed && <Tag c="var(--amber)">key set</Tag>}
                  <span style={mono}>{o.model}</span>
                  <span style={{ color: 'var(--ink-2)' }}>{aboutLine(o, o.read && o.read !== String(listed?.as_of).slice(0, 10) ? o.read : '')}</span>
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>}
      {found && !found.models.length && <div style={{ ...small, marginTop: 4 }}>The list has no model with that name. A provider may still have it: type its ID there.</div>}
      {found && found.more > 0 && <div style={{ ...small, marginTop: 4 }}>{found.more} more. Add a word to narrow it down.</div>}
    </Card>
  );
}
