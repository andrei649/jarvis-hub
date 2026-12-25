/**
 * H345: skills other hubs offered this one. Nothing is installed until the owner has the
 * whole skill open and approves that exact content; an organisation's skill carries its
 * author's label. Text from the sender is shown as text, with hidden characters spelled out.
 */
import { useEffect, useState } from 'react';
import { apiDelete, apiGet, apiPost, apiPut } from '../api/client';
import { PackageScan, type Scan } from './package-scan';

export type OrgStatus = {
  name: string; author: string; folder: string; url: string; skills: string[]; has_key: boolean; has_token: boolean;
};

type Offer = {
  id: string; tier: string; folder: string; address: string; source: string; source_label: string;
  author: string; label: string; state: string; provenance: Record<string, string>; kept_copy: string;
};

export type Review = Offer & {
  name: string; description: string; version: string; license: string; license_files: string[];
  asks_for: { runs_code: boolean } & Record<string, unknown>;
  files: { path: string; size: number; sha256: string; text: string | null }[];
  scan?: Scan; code_warnings: unknown[]; notes: string[]; warnings: string[]; blocked: string; local: string | null;
  changes: { added: string[]; removed: string[]; changed: string[] } | null;
};

const small = { fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };

// As `unseen_characters` in the hub: everything but U+FE0F, which ordinary emoji carry.
const UNSEEN = /[\p{C}\p{Zl}\p{Zp}\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0e\uffa0\u{e0100}-\u{e01ef}]/gu;

/** Characters that do not show (or reorder the text) as their code, so a review hides nothing. */
export function visible(text: string): string {
  return text.replace(/\r\n/g, '\n').replace(UNSEEN, (ch) => (
    ch === '\n' || ch === '\t' ? ch : `<U+${(ch.codePointAt(0) || 0).toString(16).toUpperCase().padStart(4, '0')}>`));
}

const reason = (err: any, fallback: string) => String(err?.body?.error || err?.message || fallback);
const origin = (o: Offer) => visible(o.label || `from your device ${o.source_label || o.source}`);

/** `made`: a skill this hub made out of a document (H619), so no sender states anything about it. */
export function ReviewView({ offer, busy, onApprove, onReject, made = false }: {
  offer: Review & { diffs?: { path: string; diff: string }[] }; busy: boolean; onApprove: () => void; onReject: () => void; made?: boolean;
}) {
  const facts = Object.entries(offer.provenance).filter(([, value]) => value)
    .map(([key, value]) => `${made ? key.replace(/_/g, ' ') : key}: ${visible(value)}`);
  const asks = Object.entries(offer.asks_for).filter(([key, value]) => key !== 'runs_code' && Array.isArray(value) && value.length);
  return (
    <section aria-label={`Review of ${offer.folder}`} style={{ border: '1px solid var(--line)', padding: 8, marginBottom: 8 }}>
      <strong>{visible(offer.name)}</strong> {visible(offer.version)} · {made ? `from ${visible(offer.source_label)}` : origin(offer)}
      <p style={small}>{visible(offer.description)}</p>
      <p style={small}>
        {made ? facts.join(' · ') : `Licence (as the sender states it): ${visible(offer.license) || 'none stated'}`}
        {!made && facts.map((fact) => ` · ${fact}`).join('')}
        <br />Runs code on this hub: {offer.asks_for.runs_code ? 'yes' : 'no'}
        {asks.map(([key, value]) => ` · ${key}: ${visible((value as unknown[]).join(', '))}`).join('')}
        <br />Address: <code>{offer.address}</code>
      </p>
      {offer.changes && (
        <p style={small}>
          Against the installed one: {(['added', 'changed', 'removed'] as const)
            .map((key) => `${key} ${offer.changes![key].map(visible).join(', ') || 'nothing'}`).join('; ')}
        </p>
      )}
      {[...offer.warnings, ...offer.notes, ...offer.code_warnings.map((w) => JSON.stringify(w))].map((text) => (
        <p key={text} role="alert" style={{ fontSize: 'var(--n-fs-meta)' }}>{visible(text)}</p>
      ))}
      <PackageScan scan={offer.scan} />
      {(offer.diffs || []).map((row) => (
        <details key={row.path} open>
          <summary>what changes in {visible(row.path)}</summary>
          <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 320, overflow: 'auto' }}>{visible(row.diff)}</pre>
        </details>
      ))}
      {offer.files.map((file) => (
        <details key={file.path} open={file.path === 'SKILL.md'}>
          <summary>{visible(file.path)} · {file.size} bytes{file.text === null ? ` · not text · sha256 ${file.sha256}` : ''}</summary>
          {file.text !== null && (
            <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 320, overflow: 'auto' }}>{visible(file.text)}</pre>
          )}
        </details>
      ))}
      <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
        <button className="tool-btn" disabled={busy || !!offer.blocked} onClick={onApprove}>
          {offer.local ? 'replace the installed skill (a copy is kept)' : 'install and switch on'}
        </button>
        <button className="tool-btn" disabled={busy} onClick={onReject}>reject</button>
      </div>
    </section>
  );
}

export function SkillOffers({ reload = 0 }: { reload?: number }) {
  const [offers, setOffers] = useState<Offer[]>([]);
  const [review, setReview] = useState<Review | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');

  const load = () => apiGet('/api/sync/offers', { admin: true })
    .then((res: any) => setOffers(Array.isArray(res?.offers) ? res.offers : []))
    .catch((err: any) => { setOffers([]); if (err?.body?.error) setNote(String(err.body.error)); });

  useEffect(() => { load(); }, [reload]);

  const open = async (offer: Offer) => {
    setNote('');
    try {
      setReview(await apiGet<Review>(`/api/sync/offers/${encodeURIComponent(offer.id)}`, { admin: true }));
    } catch (err: any) {
      setNote(reason(err, 'the offer could not be read'));
    }
  };

  const decide = async (offer: Offer, decision: 'approve' | 'reject' | 'reconsider', replace = '') => {
    setBusy(true);
    try {
      const res: any = await apiPost(`/api/sync/offers/${encodeURIComponent(offer.id)}`,
        { decision, address: offer.address, ...(replace ? { replace } : {}) }, { admin: true });
      setNote(decision === 'reject' ? `${offer.folder} was refused; it is not offered again`
        : decision === 'reconsider' ? `the next pull may offer ${offer.folder} again`
          : `${offer.folder}: ${res?.active ? 'installed and on' : res?.message || 'installed, not switched on'}`
            + (res?.kept_copy ? `. The old one is kept in ${res.kept_copy}` : ''));
      setReview(null);
    } catch (err: any) {
      setNote(reason(err, 'the decision failed'));
    }
    setBusy(false);
    await load();
  };

  const waiting = offers.filter((o) => o.state === 'pending');
  const decided = offers.filter((o) => o.state !== 'pending');
  return (
    <div style={{ marginBottom: 10 }}>
      <h4>Skills offered to this hub</h4>
      {waiting.length === 0 && <p style={small}>None waits for you.</p>}
      {waiting.map((o) => (
        <div key={o.id} style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 3 }}>
          <code>{o.folder}</code><span style={small}>{origin(o)}</span>
          <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => open(o)}>review {o.folder}</button>
        </div>
      ))}
      {review && (
        <ReviewView offer={review} busy={busy} onApprove={() => decide(review, 'approve', review.local || '')}
          onReject={() => decide(review, 'reject')} />
      )}
      {decided.length > 0 && (
        <details>
          <summary style={small}>Decided ({decided.length})</summary>
          {decided.map((o) => (
            <div key={o.id} style={{ ...small, display: 'flex', gap: 8, alignItems: 'center' }}>
              <code>{o.folder}</code>{o.state} · {origin(o)}
              <button className="tool-btn" style={{ marginLeft: 'auto' }} disabled={busy} onClick={() => decide(o, 'reconsider')}>
                reconsider {o.folder}
              </button>
            </div>
          ))}
        </details>
      )}
      {note && <p role="status" style={small}>{note}</p>}
    </div>
  );
}

const EMPTY = { name: '', author: '', key: '', where: '', token: '' };

export function OrgMirror({ org, onChange }: { org: OrgStatus | null; onChange: () => void }) {
  const [form, setForm] = useState(EMPTY);
  const [skill, setSkill] = useState('');
  const [note, setNote] = useState('');
  const field = (key: keyof typeof EMPTY, text: string, secret = false) => (
    <input aria-label={text} placeholder={text} value={form[key]} type={secret ? 'password' : 'text'} autoComplete="off"
      onChange={(ev) => setForm({ ...form, [key]: ev.target.value })} style={{ flex: '1 1 160px', padding: '4px 6px' }} />
  );
  const run = async (work: () => Promise<any>, done: string) => {
    try {
      const res = await work();
      setNote(res?.warning || done);
      onChange();
      return true;
    } catch (err: any) {
      setNote(reason(err, 'that did not work'));
      return false;
    }
  };
  const join = async () => {
    const url = /^https?:\/\//i.test(form.where.trim());
    const ok = await run(() => apiPut('/api/sync/org', {
      name: form.name, author: form.author, key: form.key, token: form.token,
      ...(url ? { url: form.where.trim() } : { folder: form.where.trim() }),
    }, { admin: true }), `joined ${form.name}`);
    if (ok) setForm(EMPTY);
  };
  const share = (slug: string, enabled: boolean) => run(
    () => apiPut(`/api/sync/org/skills/${encodeURIComponent(slug)}`, { enabled }, { admin: true }),
    enabled ? `${slug} goes to the organisation with the next push` : `${slug} is no longer proposed`);

  return (
    <details style={{ marginBottom: 10 }}>
      <summary>Organisation mirror{org ? ` · ${visible(org.name)} as ${visible(org.author)}` : ''}</summary>
      {org ? (
        <>
          <p style={small}>
            {org.folder || org.url}. Skills you propose are read and approved by each member on their own hub.
            {!org.has_key && ' Its key is missing: join again.'}
          </p>
          {org.skills.map((slug) => (
            <div key={slug} style={{ display: 'flex', gap: 8 }}>
              <code>{slug}</code>
              <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => share(slug, false)}>stop proposing {slug}</button>
            </div>
          ))}
          <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
            <input aria-label="Skill to propose" placeholder="skill slug" value={skill}
              onChange={(ev) => setSkill(ev.target.value)} style={{ flex: 1, padding: '4px 6px' }} />
            <button className="tool-btn" disabled={!skill.trim()} onClick={() => share(skill.trim().toLowerCase(), true)}>propose skill</button>
            <button className="tool-btn" onClick={() => run(() => apiDelete('/api/sync/org', { admin: true }), 'left the organisation')}>leave</button>
          </div>
        </>
      ) : (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 6 }}>
          {field('name', 'Organisation name')}
          {field('author', 'Name your skills carry')}
          {field('where', 'Shared folder or hub address')}
          {field('key', 'Organisation key', true)}
          {field('token', "Mirror hub's user token", true)}
          <button className="tool-btn" disabled={!form.name || !form.author || !form.key || !form.where} onClick={join}>join</button>
        </div>
      )}
      {note && <p role="status" style={small}>{note}</p>}
    </details>
  );
}
