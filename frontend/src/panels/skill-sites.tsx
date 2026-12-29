/* H335 — skill sources that are no GitHub folder (a website, one SKILL.md address, skills.sh,
   ClawHub), and the lock of the installed skills. Asking for a source makes the hub read it
   once; the approval card names the sha256 of what it served, and only those bytes can be
   installed after a person accepts it. A registry search sends its words to that registry and
   trusts nothing it finds. */
import React, { useState } from 'react';
import { Row, Tag, arr, inpS, mono, note as noteS, refusalReason } from '../panel-kit';
import { apiPost } from '../api/client';

const TAPS_PATH = '/api/skills/taps';
const REGISTRY_SEARCH_PATH = '/api/skills/registries/search';
export const LOCK_PATH = '/api/skills/lock';
const META: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const EXAMPLE: Record<string, string> = {
  'well-known': 'https://docs.example.com', url: 'https://example.com/SKILL.md', 'skills.sh': 'owner/repo/skill', clawhub: 'owner/skill',
};
const why = (err: any) => String(err?.body?.detail || refusalReason(err, String(err?.status || 'the hub did not answer')));

export function SkillSites({ demo, onAsked }: { demo: boolean; onAsked: () => void }) {
  const [kind, setKind] = useState('well-known');
  const [address, setAddress] = useState('');
  const [trust, setTrust] = useState('community');
  const [registry, setRegistry] = useState('skills.sh');
  const [query, setQuery] = useState('');
  const [found, setFound] = useState<any[] | null>(null);
  const [busy, setBusy] = useState('');
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null);
  const open = kind === 'skills.sh' || kind === 'clawhub';
  const ask = async (what: { kind: string; address: string }, trusted = 'community') => {
    if (busy) return;
    setBusy('ask'); setSaid(null);
    try {
      const r: any = await apiPost(TAPS_PATH, { kind: what.kind, address: what.address, trust: trusted }, { admin: true });
      setSaid({ ok: true, text: `approval card #${String(r?.task_id)} queued for ${String(r?.tap?.address || what.address)} · `
        + `${Number(r?.tap?.skills) || 0} skills · sha256 ${String(r?.tap?.revision || '').slice(0, 12)} — accept it in the decision inbox` });
      onAsked();
    } catch (err: any) {
      setSaid({ ok: false, text: `not asked · ${why(err)}` });
    }
    setBusy('');
  };
  const search = async () => {
    if (busy || query.trim().length < 2) return;
    setBusy('search'); setSaid(null);
    try {
      const r: any = await apiPost(REGISTRY_SEARCH_PATH, { registry, q: query.trim() }, { admin: true });
      setFound(arr(r, 'results'));
    } catch (err: any) {
      setFound(null);
      setSaid({ ok: false, text: `${registry} was not searched · ${why(err)}` });
    }
    setBusy('');
  };
  return (
    <div style={{ display: 'grid', gap: 6, marginTop: 8 }}>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
        <select aria-label="kind of source" value={kind} onChange={(ev) => setKind(ev.target.value)} style={inpS}>
          <option value="well-known">website</option>
          <option value="url">one SKILL.md</option>
          <option value="skills.sh">skills.sh</option>
          <option value="clawhub">ClawHub</option>
        </select>
        <input aria-label="address of the source" placeholder={EXAMPLE[kind]} value={address} onChange={(ev) => setAddress(ev.target.value)}
          style={{ ...inpS, flex: 1, minWidth: 180 }} />
        <select aria-label="trust in the source" value={open ? 'community' : trust} disabled={open} onChange={(ev) => setTrust(ev.target.value)} style={inpS}>
          <option value="community">community</option>
          <option value="trusted">trusted</option>
        </select>
        <button type="button" className="tool-btn" disabled={demo || !!busy || !address.trim()}
          onClick={() => void ask({ kind, address: address.trim() }, open ? 'community' : trust)}>{busy === 'ask' ? 'reading…' : 'ask to add source'}</button>
      </div>
      <div style={META}>The hub reads the address once now, and the approval card names the sha256 of what it served. If it serves
        anything else later, that is refused until you approve it again. Anyone can publish on a registry, so its skills are always community.</div>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
        <select aria-label="registry" value={registry} onChange={(ev) => setRegistry(ev.target.value)} style={inpS}>
          <option value="skills.sh">skills.sh</option>
          <option value="clawhub">ClawHub</option>
        </select>
        <input aria-label="search a public registry" placeholder="your words go to this registry" value={query} maxLength={100}
          onChange={(ev) => setQuery(ev.target.value)} onKeyDown={(ev) => { if (ev.key === 'Enter') void search(); }}
          style={{ ...inpS, flex: 1, minWidth: 160 }} />
        <button type="button" className="tool-btn" disabled={demo || !!busy || query.trim().length < 2}
          onClick={() => void search()}>{busy === 'search' ? 'asking…' : 'search registry'}</button>
      </div>
      {found && found.length === 0 && <div style={META}>the registry finds nothing for that</div>}
      {found && found.map((r) => (
        <Row key={`${r.registry}-${r.from}-${r.name}`}>
          <span style={mono}>{String(r.name)}</span>
          <Tag>{String(r.from)}</Tag>
          {typeof r.installs === 'number' && <Tag>{r.installs} installs</Tag>}
          <span style={{ ...META, flex: 1 }}>{String(r.description || '')}</span>
          <button type="button" className="tool-btn" disabled={demo || !!busy} aria-label={`ask to add ${r.name} from ${r.from}`}
            onClick={() => void ask({ kind: String(r.add?.kind), address: String(r.add?.address) })}>ask to add</button>
        </Row>
      ))}
      {said && <div role="status" style={{ ...META, color: said.ok ? 'var(--green)' : 'var(--amber)' }}>{said.text}</div>}
    </div>
  );
}

const STATE: Record<string, (r: any) => string> = {
  mismatch: (r) => `another program changed its install record (${arr(r, 'differs').join(', ')}); no update moves it. Remove it and install it again`,
  not_locked: () => 'the hub has no record of installing it, so an update asks you first',
  unconfirmed: () => 'the audit log does not confirm the record of its install, so an update asks you first',
};

/** `api` is the page's own read of LOCK_PATH, so that a change on the page reads it again. */
export function SkillLock({ api }: { api: { d: any; e: any } }) {
  const { d, e } = api;
  if (e) return <div role="alert" style={{ ...META, color: 'var(--amber)' }}>what the installed skills are locked to could not be read</div>;
  const rows = arr(d, 'skills');
  if (!rows.length) return null;
  const odd = rows.filter((r) => r.state !== 'verified');
  return (
    <details open={odd.length > 0}>
      <summary style={META}>{rows.length - odd.length} of {rows.length} skills are locked to their source{odd.length ? ` · ${odd.length} to look at` : ''}</summary>
      {rows.map((r) => (
        <Row key={r.skill}>
          <span style={mono}>{String(r.skill)}</span>
          <Tag c={r.state === 'verified' ? 'var(--green)' : 'var(--amber)'}>{r.state === 'verified' ? 'locked' : r.state === 'mismatch' ? 'changed' : 'not confirmed'}</Tag>
          <span style={{ ...META, overflowWrap: 'anywhere' }} title={String(r.revision)}>{String(r.from)} @{String(r.revision).slice(0, 8)} · {arr(r, 'files').length} files</span>
          {STATE[r.state] && <span style={{ ...META, color: 'var(--amber)' }}>{STATE[r.state](r)}</span>}
        </Row>
      ))}
    </details>
  );
}
