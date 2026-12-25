import { useEffect, useMemo, useState, type FormEvent } from 'react';
import * as api from './api';
import { columnLabel, useKanban } from './i18n';
import { errText } from './KanbanView';
import type { KanbanProfile, SwarmView } from './types';

const MAX_WORKERS = 8;
const newKey = () => `hud-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;

/** Several agents side by side, one that checks them, one that writes the answer. */
export function SwarmDialog({ slug, profiles, onClose, onCreated }: {
  slug: string; profiles: KanbanProfile[]; onClose: () => void; onCreated: (rootId: string) => void;
}) {
  const k = useKanban();
  const [goal, setGoal] = useState('');
  const [workers, setWorkers] = useState([{ profile: '', title: '' }, { profile: '', title: '' }]);
  const [verifier, setVerifier] = useState('');
  const [synthesizer, setSynthesizer] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  // The same plan sent twice (an answer that got lost) is one swarm; a changed plan is another.
  const key = useMemo(newKey, [goal, workers, verifier, synthesizer]);
  const change = (at: number, fields: Partial<{ profile: string; title: string }>) =>
    setWorkers(all => all.map((one, i) => (i === at ? { ...one, ...fields } : one)));
  const agents = (without: string[] = []) => <>
    <option value="">{k.ui.nobody}</option>
    {profiles.filter(p => !without.includes(p.name)).map(p => <option key={p.name} value={p.name}>{p.description ? `${p.name} · ${p.description}` : p.name}</option>)}
  </>;
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setError('');
    try { onCreated((await api.createSwarm(slug, { goal, workers, verifier, synthesizer, idempotency_key: key })).swarm.root); }
    catch (e) { setError(errText(e)); setBusy(false); }
  };
  return <div className="kb-overlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}><div role="dialog" aria-modal="true" aria-label={k.ui.newSwarm} className="kb-dialog kb-task-create">
    <header><h3>{k.ui.newSwarm}</h3><button type="button" aria-label={k.close} onClick={onClose}><span aria-hidden="true">×</span></button></header>
    <form onSubmit={submit}>
      <p className="kb-muted">{k.ui.swarmNote}</p>
      <label>{k.ui.swarmGoal}<textarea autoFocus required maxLength={4000} value={goal} onChange={e => setGoal(e.target.value)} /></label>
      {workers.map((one, at) => <div className="kb-grid-two" key={at}>
        <label>{k.ui.swarmWorker(at + 1)}<select required value={one.profile} onChange={e => change(at, { profile: e.target.value })}>{agents()}</select></label>
        <label>{k.ui.swarmWorkerTitle(at + 1)}<input required maxLength={200} value={one.title} onChange={e => change(at, { title: e.target.value })} /></label>
        {workers.length > 1 && <button type="button" onClick={() => setWorkers(all => all.filter((_, i) => i !== at))}>{k.ui.swarmRemoveWorker(at + 1)}</button>}
      </div>)}
      {workers.length < MAX_WORKERS && <button type="button" onClick={() => setWorkers(all => [...all, { profile: '', title: '' }])}>{k.ui.swarmAddWorker}</button>}
      <div className="kb-grid-two">
        <label>{k.ui.swarmVerifier}<select required value={verifier} onChange={e => setVerifier(e.target.value)}>{agents(workers.map(one => one.profile))}</select></label>
        <label>{k.ui.swarmSynthesizer}<select required value={synthesizer} onChange={e => setSynthesizer(e.target.value)}>{agents()}</select></label>
      </div>
      {error && <div className="kb-alert" role="alert">{error}</div>}
      <footer><button type="button" onClick={onClose}>{k.cancel}</button><button type="submit" disabled={busy}>{k.ui.swarmCreate}</button></footer>
    </form>
  </div></div>;
}

/** Where the whole swarm of a card stands. Read again whenever *stamp*, the card on the page, is. */
export function SwarmSection({ slug, rootId, stamp, onOpen }: { slug: string; rootId: string; stamp: unknown; onOpen: (id: string) => void }) {
  const k = useKanban();
  const [view, setView] = useState<SwarmView | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    api.fetchSwarm(slug, rootId).then(answer => { if (live) { setView(answer.swarm); setError(''); } },
      e => { if (live) setError(errText(e)); });
    return () => { live = false; };
  }, [slug, rootId, stamp]);
  return <section className="kb-section" aria-label={k.ui.swarm}><h4>{k.ui.swarm}{view ? ` · ${k.ui.swarmState[view.state] || view.state}` : ''}</h4>
    {error && <div className="kb-muted" role="status">{error}</div>}
    {view && <ul className="kb-ops-list">{view.cards.map(card => <li key={card.id}>
      {k.ui.swarmStep[card.step] || card.step}{card.assignee ? ` · ${card.assignee}` : ''} · {columnLabel(k, card.status)}{' '}
      {card.title === null ? card.id : <button type="button" onClick={() => onOpen(card.id)}>{card.title}</button>}
    </li>)}</ul>}
    {view && Object.keys(view.blackboard).length > 0 && <><h4>{k.ui.swarmBlackboard}</h4>
      <ul className="kb-ops-list">{Object.entries(view.blackboard).map(([name, entry]) => <li key={name}>
        <strong>{name}</strong> · {entry.by}: {typeof entry.value === 'string' ? entry.value : JSON.stringify(entry.value)}</li>)}</ul></>}
  </section>;
}
