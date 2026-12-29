/* H447 — "What Nerva holds true": the owner reads each fact with its trust and where it
   came from, says right or wrong, corrects or retracts it after seeing what that touches,
   answers the held changes, and joins two names of one person. */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  RECALL_FLOOR, addFact, decideHeldFact, loadHeldFacts, loadKnownFacts, mergeNames, rateFact, retractFact, reviewFact,
  reviewMerge, type FactList, type FactReview, type HeldList, type KnownFact, type MergeReview,
} from '../api/memory-facts';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { inpS } from '../panel-kit';
import { showDate } from '../clock';

const SHOWN = 50;
const words = (fact: KnownFact) => `${fact.subject} ${fact.predicate.replace(/_/g, ' ')} ${fact.object}`;
const SOURCES: Record<string, string> = {
  owner: 'stated by you', approved: 'approved by you', conversation: 'heard in chat', user: 'from another user',
  pasted: 'from pasted text', '': 'source not recorded',
};
const origin = (source: string) => SOURCES[source] ?? (source.startsWith('capture') ? 'from a capture' : 'from ' + source);
const REASONS: Record<string, string> = {
  contradicts_confirmed: 'It would replace a fact you confirmed.',
  contradicts_own_words: 'It differs from what you said, and did not come from you.',
  retracted_before: 'You retracted this before.',
  unclear_time: 'It may be about the past.',
  extracted: 'The local model read it in one of your messages.',
};
const FULL: Record<string, string> = {
  conversation: 'your own messages', user: 'other users', pasted: 'pasted text', capture: 'captures', '': 'sources not recorded',
};
const failure = (error: any): string => {
  if (error?.status === 401 || (error?.status === 403 && !/^(kernel|contract) denied/.test(error?.body?.error || '')))
    return 'Only the owner can do this. Sign in as the owner first.';
  if (error?.status === 409) return 'This changed since you saw it. The list was reloaded.';
  if (error?.status === 404) return 'Not found. The list was reloaded.';
  const said = error?.body?.error;
  if (typeof said === 'string') return said.slice(0, 200);
  return error?.status ? `The hub refused (${error.status}).` : 'No answer from the hub. Check the list before trying again.';
};
const small = { fontSize: 'var(--n-fs-label)' } as const;

function MergeOutcome({ merge }: { merge: MergeReview }) {
  const waits = merge.held.filter(item => !item.declined);
  const declined = merge.held.filter(item => item.declined);
  const list = (rows: KnownFact[]) => rows.map(words).join('; ');
  return <ul style={{ paddingLeft: 18 }}>
    <li>{merge.moved === 1 ? '1 fact moves' : `${merge.moved} facts move`} to {merge.into}.</li>
    {merge.closed.length > 0 && <li>No longer true now, a newer fact takes over: {list(merge.closed)}</li>}
    {merge.restored.length > 0 && <li>True again: {list(merge.restored)}</li>}
    {waits.length > 0 && <li>Set aside until you approve it: {list(waits)}</li>}
    {declined.length > 0 && <li>Dropped, you declined it before: {list(declined)}</li>}
  </ul>;
}

function Review({ review, busy, onRetract, onClose }: {
  review: FactReview; busy: boolean; onRetract: (replacement?: string) => Promise<unknown>; onClose: () => void;
}) {
  const [replacement, setReplacement] = useState('');
  const right = replacement.trim();
  const said = words(review.fact);
  return <div role="group" aria-label={`Retract: ${said}`} style={{ ...small, margin: '8px 0', padding: 8, border: '1px solid var(--amber)', borderRadius: 4, overflowWrap: 'anywhere' }}>
    <p style={{ marginTop: 0 }}>Retracting says <strong>{said}</strong> was never true. It is no longer recalled.</p>
    <ul style={{ paddingLeft: 18 }}>
      {right ? <li>Replaced by: {words({ ...review.fact, object: right })}</li>
        : review.restores ? <li>Comes back: {words(review.restores)}</li> : <li>Nothing takes its place.</li>}
      {review.also > 0 && <li>{review.also === 1 ? 'One other time' : `${review.also} other times`} it was held true goes too.</li>}
      <li>{review.onMap === null ? 'The memory graph could not be checked.' : review.onMap ? 'Its line on the memory graph is removed.' : 'It has no line on the memory graph.'}</li>
      <li>{review.stays}</li>
    </ul>
    <label>What is true instead (optional)
      <input value={replacement} maxLength={512} onChange={event => setReplacement(event.target.value)} style={{ ...inpS, width: '100%', margin: '4px 0 8px' }} />
    </label>
    <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={right ? 'Correct fact' : 'Retract fact'} disabled={busy} busy={busy}
      repeatConfirms={false} onConfirm={() => onRetract(right || undefined)} />{' '}
    <button type="button" className="tool-btn" onClick={onClose}>Close</button>
  </div>;
}

export function MemoryFacts() {
  const [list, setList] = useState<FactList | null>(null);
  const [held, setHeld] = useState<HeldList | null>(null);
  const [problem, setProblem] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState('');
  const [review, setReview] = useState<FactReview | null>(null);
  const [name, setName] = useState('');
  const [into, setInto] = useState('');
  const [merge, setMerge] = useState<MergeReview | null>(null);
  const [stated, setStated] = useState({ subject: '', relation: '', object: '' });
  const live = useRef(true);
  const mergeAsk = useRef(0);        // a review of names that were changed since is dropped
  const renamed = () => { mergeAsk.current += 1; setMerge(null); };

  const load = useCallback(async () => {
    const [known, waiting] = await Promise.allSettled([loadKnownFacts(), loadHeldFacts()]);
    if (!live.current) return;
    setList(known.status === 'fulfilled' ? known.value : null);
    setProblem(known.status === 'fulfilled' ? '' : 'Facts unavailable. No sample data is shown.');
    setHeld(waiting.status === 'fulfilled' ? waiting.value : null);   // null: not the owner, or unavailable
  }, []);
  useEffect(() => { live.current = true; void load(); return () => { live.current = false; }; }, [load]);

  /** Run one owner change, say what happened, and reload whatever the answer was. */
  const act = async (run: () => Promise<string>) => {
    setBusy(true); setNote('');
    let said: string;
    let ok = true;
    try { said = await run(); } catch (error) { said = failure(error); ok = false; }
    await load();
    if (live.current) { setNote(said); setReview(null); setMerge(null); setBusy(false); }
    return ok;
  };
  const behind = (result: { map_updated: boolean }) => result.map_updated ? '' : ' The memory graph could not be updated and may still show the old line.';

  const wanted = filter.trim().toLocaleLowerCase();
  const matching = (list?.facts ?? []).filter(fact => !wanted || words(fact).toLocaleLowerCase().includes(wanted));
  const shown = matching.slice(0, SHOWN);

  return <section aria-label="What Nerva holds true" style={{ border: '1px solid var(--panel-line)', borderRadius: 'var(--radius)', padding: 14, marginTop: 12 }}>
    <h3 style={{ fontSize: 'var(--n-fs-ui)', marginTop: 0 }}>What Nerva holds true</h3>
    <p style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>Your verdict on a fact moves its trust. Higher trust is recalled first; under {RECALL_FLOOR * 100}% a fact is kept but no longer recalled.</p>
    <div role="status" style={small}>{note || problem || (list ? `${list.facts.length} facts true now${list.clipped ? ', newest shown' : ''}` : 'Loading facts…')}</div>

    {held !== null && held.items.length > 0 && <>
      <h4 style={{ fontSize: 'var(--n-fs-ui)' }}>Waiting for you ({held.items.length})</h4>
      {held.full.length > 0 && <p style={{ ...small, color: 'var(--amber)' }}>The list is full for {held.full.map(kind => FULL[kind] ?? kind).join(', ')}. New changes from there are dropped until you answer some.</p>}
      <ul aria-label="Held changes" style={{ ...small, listStyle: 'none', padding: 0, maxHeight: 260, overflowY: 'auto' }}>
        {held.items.map(item => <li key={item.id} style={{ margin: '8px 0', overflowWrap: 'anywhere' }}>
          <strong>{words(item)}</strong> <span style={{ color: 'var(--ink-2)' }}>{REASONS[item.reason] ?? ''}{item.since !== null && ` Said to be true from ${showDate(item.since * 1000)}.`}{item.contradicts.length > 0 && ` ${item.since === null ? 'Now' : 'Replaces from then'}: ${item.contradicts.map(words).join('; ')}.`}{item.several && ' It would stand beside other values.'}</span>{' '}
          <button type="button" className="tool-btn" disabled={busy} aria-label={`Approve: ${words(item)}`}
            onClick={() => void act(async () => 'Approved.' + behind(await decideHeldFact(item.id, true)))}>Approve</button>{' '}
          <button type="button" className="tool-btn" disabled={busy} aria-label={`Decline: ${words(item)}`}
            onClick={() => void act(async () => { await decideHeldFact(item.id, false); return 'Declined. It will not be proposed again.'; })}>Decline</button>
        </li>)}
      </ul>
    </>}

    {list && list.facts.length > 0 && <input aria-label="Filter facts" placeholder="Filter" value={filter} maxLength={200}
      onChange={event => setFilter(event.target.value)} style={{ ...inpS, width: '100%', marginTop: 8 }} />}
    <ul aria-label="Facts" tabIndex={0} style={{ ...small, listStyle: 'none', padding: 0, maxHeight: 360, overflowY: 'auto' }}>
      {shown.map(fact => <li key={fact.id} style={{ margin: '8px 0', overflowWrap: 'anywhere' }}>
        {words(fact)}{' '}
        <span style={{ color: 'var(--ink-2)' }}>
          · {fact.trust === null ? 'trust not rated' : `trust ${Math.round(fact.trust * 100)}%`} · {origin(fact.source)}
          {fact.confirmed && ' · confirmed'}{fact.seen > 1 && ` · heard ${fact.seen} times`}
          {fact.trust !== null && fact.trust < RECALL_FLOOR && ' · not recalled'}
        </span>{' '}
        <button type="button" className="tool-btn" disabled={busy} aria-label={`Right: ${words(fact)}`}
          onClick={() => void act(async () => { await rateFact(fact.id, true); return 'Marked right. Its trust went up.'; })}>Right</button>{' '}
        <button type="button" className="tool-btn" disabled={busy} aria-label={`Wrong: ${words(fact)}`}
          onClick={() => void act(async () => (await rateFact(fact.id, false)).recalled ? 'Marked wrong. Its trust went down.' : 'Marked wrong. It is no longer recalled.')}>Wrong</button>{' '}
        <button type="button" className="tool-btn" disabled={busy} aria-label={`Correct or retract: ${words(fact)}`}
          onClick={() => { setNote(''); reviewFact(fact.id).then(value => { if (live.current) setReview(value); }, error => { if (live.current) { setNote(failure(error)); void load(); } }); }}>Correct or retract</button>
        {review?.fact.id === fact.id && <Review key={review.review} review={review} busy={busy} onClose={() => setReview(null)}
          onRetract={replacement => act(async () => (replacement ? 'Corrected.' : 'Retracted.') + behind(await retractFact(fact.id, review.review, replacement)))} />}
      </li>)}
    </ul>
    {list && list.facts.length === 0 && <p style={small}>No facts yet. They appear as you talk with Nerva.</p>}
    {matching.length > SHOWN && <p style={small}>Showing {SHOWN} of {matching.length}. Filter to find the others.</p>}

    <details style={small}>
      <summary>Add a fact</summary>
      <p>Three parts, for example Dana, works at, Acme. It counts as said by you, and replaces the older one, except for what a person can have several of, such as likes or owns.</p>
      <form style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }} onSubmit={event => { event.preventDefault();
        const { subject, relation, object } = stated;
        if (busy || !subject.trim() || !relation.trim() || !object.trim()) return;
        void act(async () => {
          const done = await addFact(subject.trim(), relation.trim(), object.trim());
          setStated({ subject: '', relation: '', object: '' });
          if (done.pending) return 'It waits for your approval in Long-term memory. Nothing was written yet.';
          if (!done.fact) return 'Not added yet. It waits for the owner in this list.';
          return done.closed?.length ? 'Added. It replaces what was true before.' : 'Added.';
        }); }}>
        <input aria-label="Who or what" placeholder="Who or what" value={stated.subject} maxLength={512} onChange={event => setStated({ ...stated, subject: event.target.value })} style={{ ...inpS, minWidth: 0, flex: 1 }} />
        <input aria-label="Relation" placeholder="Relation" value={stated.relation} maxLength={512} onChange={event => setStated({ ...stated, relation: event.target.value })} style={{ ...inpS, minWidth: 0, flex: 1 }} />
        <input aria-label="What is true" placeholder="What is true" value={stated.object} maxLength={512} onChange={event => setStated({ ...stated, object: event.target.value })} style={{ ...inpS, minWidth: 0, flex: 1 }} />
        <button type="submit" className="tool-btn" disabled={busy || !stated.subject.trim() || !stated.relation.trim() || !stated.object.trim()}>Add fact</button>
      </form>
    </details>

    <details style={small}>
      <summary>Two names, one person or thing</summary>
      <p>Facts and later mentions of the first name move to the second. This cannot be split again.</p>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
        <input aria-label="Name to merge" value={name} maxLength={512} onChange={event => { setName(event.target.value); renamed(); }} style={{ ...inpS, minWidth: 0, flex: 1 }} />
        <input aria-label="Name to keep" value={into} maxLength={512} onChange={event => { setInto(event.target.value); renamed(); }} style={{ ...inpS, minWidth: 0, flex: 1 }} />
      </div>
      {merge === null ? <button type="button" className="tool-btn" style={{ marginTop: 6 }} disabled={busy || !name.trim() || !into.trim()}
        onClick={() => { setNote(''); const asked = ++mergeAsk.current;
          reviewMerge(name.trim(), into.trim()).then(value => { if (live.current && mergeAsk.current === asked) setMerge(value); },
            error => { if (live.current) setNote(failure(error)); }); }}>Review merge</button>
        : <div role="group" aria-label="Merge review">
          <MergeOutcome merge={merge} />
          <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="Merge names" armedLabel={`Move ${name.trim()} to ${merge.into}`}
            disabled={busy} busy={busy} repeatConfirms={false}
            onConfirm={() => act(async () => {
              const done = await mergeNames(name.trim(), into.trim(), merge.review);
              setName(''); setInto('');
              return `${done.facts_moved} facts now belong to ${done.into}.` + behind(done);
            })} />
        </div>}
    </details>
  </section>;
}
