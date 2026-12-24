/* In use now — which models answer here, and proof that one uses its saved key or address (H208).

   The rows come with the Integrations list (`in_use`): the routes the running router would
   send a chat to, with the host, the model and the key's name and last four characters. The
   button sends one short fixed message through that route (`POST …/integrations/proof`);
   the hub looks at the request as it leaves and says whether the saved key went with it,
   and what the provider answered. A result is shown again only while the key, the address
   and the model are still the ones it proved. Where the settings choose another model or
   provider than the one running, the row says so (`behind`) and a check of it is "not proven". */
import React, { useState } from 'react';
import { apiPost, apiPut } from '../api/client';
import { Card, Tag, mono, note, refusalReason } from '../panel-kit';
import { showDateTime } from '../clock';

export type Proof = { ok: boolean; verdict: string; message: string; at?: number; seconds?: number;
  input_tokens?: number | null; output_tokens?: number | null; cost_usd?: number | null };
export type RouteInUse = { id: 'local' | 'cloud' | 'gemini' | 'anthropic'; provider: string; name: string; model: string;
  host: string; ready: boolean; problem: string; when: string; behind?: string; other_model?: string;
  key: { kind: 'key' | 'sign-in' | 'none'; name: string; hint: string | null }; last_proof: Proof | null };

const small = { fontSize: 'var(--n-fs-meta)' } as const;

/** The hub's sentence when it sent one; its short code says nothing to the owner. */
export const sentence = (err: any): string => (typeof err?.body?.detail === 'string' && err.body.detail.trim()
  ? err.body.detail.trim() : refusalReason(err, String(err?.status || 'error')));

function keyText(r: RouteInUse) {
  if (r.key.kind === 'none') return 'no key needed';
  return `${r.key.name}${r.key.hint ? ` (${r.key.hint})` : ''}`;
}

export function ProofResult({ proof }: { proof: Proof }) {
  const when = proof.at ? showDateTime(proof.at * 1000) : '';
  const tokens = proof.input_tokens != null && proof.output_tokens != null
    ? `${proof.input_tokens} tokens in, ${proof.output_tokens} out` : '';
  const cost = typeof proof.cost_usd === 'number' ? `$${proof.cost_usd.toFixed(6)}` : '';
  const facts = [when, tokens, cost].filter(Boolean).join(' · ');
  return (
    <div role="status" style={{ ...small, marginTop: 4 }}>
      <Tag c={proof.ok ? 'var(--green)' : 'var(--red)'}>{proof.ok ? 'proven' : 'not proven'}</Tag>{' '}
      {proof.message}
      {facts && <span style={{ color: 'var(--ink-2)' }}> {facts}</span>}
    </div>
  );
}

/** One real message through one route; the answer says what left the hub and what came back. */
export function ProveRoute({ route, onDone }: { route: RouteInUse; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState('');
  const send = () => {
    setBusy(true); setRefused('');
    apiPost('/api/admin/integrations/proof', { route: route.id }, { admin: true })
      .catch((err: any) => setRefused(`nothing was sent · ${sentence(err)}`))
      .finally(() => { setBusy(false); onDone(); });
  };
  return (
    <div style={{ marginTop: 4 }}>
      <button className="tool-btn" disabled={busy || !route.ready} onClick={send}
        aria-label={`send a test message to ${route.name}`}>{busy ? 'waiting for the answer…' : 'send a test message'}</button>
      {refused && <div role="status" style={{ ...small, marginTop: 4, color: 'var(--amber)' }}>{refused}</div>}
      {!busy && !refused && route.last_proof && <ProofResult proof={route.last_proof} />}
    </div>
  );
}

/** The local server offers the model that the settings choose: saving that choice again uses it. */
function UseChosen({ model, onDone }: { model: string; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const use = () => {
    setBusy(true); setMsg('');
    apiPut('/api/admin/settings/llm', { values: { default_model: model } }, { admin: true })
      .then(() => onDone()).catch((err: any) => setMsg(`not done · ${sentence(err)}`)).finally(() => setBusy(false));
  };
  return <>
    <button className="tool-btn" disabled={busy} onClick={use}>use {model} now</button>
    {msg && <span role="status"> {msg}</span>}
  </>;
}

export function ModelInUse({ routes, fallbacks = [], onChanged }: { routes: RouteInUse[]; fallbacks?: string[]; onChanged: () => void }) {
  return (
    <Card title="IN USE NOW" sub={`${routes.filter((r) => r.ready).length} can answer`}>
      <div style={{ ...note, color: 'var(--ink-2)', marginBottom: 6 }}>
        What the running hub would use for a chat at this moment. A test message is one short fixed sentence, holds
        nothing of yours, and is billed by a cloud provider like any other message.
      </div>
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label="models in use">
        {routes.map((r) => (
          <li key={r.id} aria-label={r.name} style={{ borderBottom: '1px solid var(--panel-line)', padding: '5px 0' }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', ...small }}>
              <b>{r.name}</b>
              <Tag c={r.ready ? 'var(--green)' : 'var(--amber)'}>{r.ready ? 'can answer' : 'cannot answer'}</Tag>
              {r.model && <span style={mono}>{r.model}</span>}
              {r.host && <span style={{ ...mono, color: 'var(--ink-2)' }}>{r.host}</span>}
              {r.provider && <span>key: {keyText(r)}</span>}
            </div>
            <div style={{ ...small, color: r.problem ? 'var(--amber)' : 'var(--ink-2)' }}>{r.problem || r.when}</div>
            {r.behind && <div style={{ ...small, color: 'var(--amber)' }}>
              {r.behind}{' '}{r.other_model && <UseChosen model={r.other_model} onDone={onChanged} />}
            </div>}
            {r.provider && <ProveRoute route={r} onDone={onChanged} />}
          </li>
        ))}
      </ul>
      {fallbacks.length > 0 && <div style={{ ...small, marginTop: 6 }}>
        When a model fails, your fallback list is tried in this order: {fallbacks.join(', ')}.
      </div>}
    </Card>
  );
}
