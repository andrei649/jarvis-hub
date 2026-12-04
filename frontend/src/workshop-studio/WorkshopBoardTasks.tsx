import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import type { WorkshopCard } from './types';
import './WorkshopBoardTasks.css';

type BoardTask = { id: number; board_id: string; card_id: string; instruction: string;
  status: string; plan: { title: string; status: string }[];
  context: { base_version: number; base_content: string; source_receipt: { sources: { label: string; quote: string; start_line: number; end_line: number }[];
    comment_ids: string[]; prompt_sha256: string } };
  result: { content: string; author: string; source_receipt: { models?: unknown[] } } | null };

const copy = {
  en: { title: 'Board tasks', target: 'Target card', instruction: 'Task instruction', launch: 'Launch local task',
    empty: 'No board tasks yet.', context: 'Inputs and plan', result: 'Draft result', cancel: 'Cancel task',
    approve: 'Approve and apply to card', refresh: 'Refresh tasks', failed: 'Task request failed.',
    stale: 'The board changed. Review the current card and launch a new task.', sources: 'Attached sources',
    models: 'Model calls', version: 'Base version', interrupted: 'Interrupted after restart; no task was rerun.',
    noSources: 'No attached source text.',
  },
  ro: { title: 'Sarcini pe planșă', target: 'Card vizat', instruction: 'Instrucțiunea sarcinii', launch: 'Pornește sarcina locală',
    empty: 'Nicio sarcină pe planșă.', context: 'Intrări și plan', result: 'Rezultat propus', cancel: 'Anulează sarcina',
    approve: 'Aprobă și aplică pe card', refresh: 'Actualizează sarcinile', failed: 'Cererea sarcinii a eșuat.',
    stale: 'Planșa s-a schimbat. Verifică acest card și pornește o sarcină nouă.', sources: 'Surse atașate',
    models: 'Apeluri de model', version: 'Versiunea inițială', interrupted: 'Sarcină întreruptă după repornire; nu a fost reluată.',
    noSources: 'Niciun text sursă atașat.',
  },
};

export function WorkshopBoardTasks({ boardId, cards, lang, onApplied }: {
  boardId: string; cards: WorkshopCard[]; lang: string; onApplied: () => void;
}) {
  const s = lang === 'ro' ? copy.ro : copy.en;
  const base = `/api/workshop/boards/${encodeURIComponent(boardId)}/tasks`;
  const [tasks, setTasks] = useState<BoardTask[]>([]);
  const [cardId, setCardId] = useState(cards[0]?.id || '');
  const [instruction, setInstruction] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [loaded, setLoaded] = useState(false);
  const mounted = useRef(false);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const refresh = async () => {
    try {
      const response = await apiGet<{ ok: boolean; tasks: BoardTask[] }>(base, { timeoutMs: 12000 });
      setTasks(response.tasks); setLoaded(true);
    } catch { setError(s.failed); }
  };
  useEffect(() => {
    setTasks([]); setLoaded(false); setError(''); setCardId(cards[0]?.id || ''); setInstruction('');
    void refresh();
  }, [boardId]);
  useEffect(() => {
    setCardId((current) => cards.some((card) => card.id === current) ? current : cards[0]?.id || '');
  }, [cards]);
  useEffect(() => {
    if (!tasks.some((task) => ['planned', 'active'].includes(task.status))) return;
    const timer = window.setInterval(() => { void refresh(); }, 2000);
    return () => window.clearInterval(timer);
  }, [boardId, tasks]);

  const mutate = async (path: string, body?: unknown) => {
    if (busy) return false;
    setBusy(true); setError('');
    try {
      await apiPost(path, body || {}, { timeoutMs: 12000 });
      await refresh();
      return true;
    } catch (reason: any) {
      setError(reason?.status === 409 ? s.stale : s.failed);
      await refresh();
      return false;
    } finally { setBusy(false); }
  };
  const launch = async () => {
    if (!cardId || !instruction.trim()) return;
    if (await mutate(base, { card_id: cardId, instruction: instruction.trim() })) setInstruction('');
  };

  return <section className="n-ws-tasks" aria-label={s.title}>
    <h3>{s.title}</h3>
    <div className="n-ws-tasks__form">
      <label>{s.target}{' '}<select className="n-field" value={cardId} onChange={(event) => setCardId(event.target.value)}>
        {cards.map((card) => <option key={card.id} value={card.id}>{card.title} · {card.id}</option>)}
      </select></label>
      <label>{s.instruction}{' '}<input className="n-field" maxLength={2000} value={instruction}
        onChange={(event) => setInstruction(event.target.value)} /></label>
      <button type="button" className="n-btn n-btn--primary" disabled={busy || !cardId || !instruction.trim()}
        onClick={() => void launch()}>{s.launch}</button>
      <button type="button" className="n-btn" disabled={busy} onClick={() => void refresh()}>{s.refresh}</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {loaded && !tasks.length && <p>{s.empty}</p>}
    <ol className="n-ws-tasks__list">{tasks.map((task) => <li key={task.id}>
      <h4>#{task.id} · {cards.find((card) => card.id === task.card_id)?.title || task.card_id} · {task.status}</h4>
      <p>{task.instruction}</p>
      {task.status === 'interrupted' && <p role="status">{s.interrupted}</p>}
      <details><summary>{s.context}</summary>
        <p>{s.version}: v{task.context.base_version}</p>
        <pre>{task.context.base_content}</pre>
        <p>{s.sources}: {task.context.source_receipt.sources.length || s.noSources}</p>
        {task.context.source_receipt.sources.map((source, index) => <p key={index}>{source.label} · L{source.start_line}–L{source.end_line}: {source.quote}</p>)}
        <p>SHA-256: {task.context.source_receipt.prompt_sha256}</p>
        <ol>{task.plan.map((step, index) => <li key={index}>{step.title} · {step.status}</li>)}</ol>
      </details>
      {task.result && <details open><summary>{s.result}</summary><pre>{task.result.content}</pre>
        <p>{s.models}: {JSON.stringify(task.result.source_receipt.models || [])}</p></details>}
      {['planned', 'active', 'interrupted'].includes(task.status) && <button type="button" className="n-btn" disabled={busy}
        onClick={() => void mutate(`${base}/${task.id}/cancel`)}>{s.cancel}</button>}
      {task.status === 'done' && task.result && <button type="button" className="n-btn n-btn--primary" disabled={busy}
        onClick={() => void mutate(`${base}/${task.id}/approve`).then((ok) => { if (ok && mounted.current) onApplied(); })}>{s.approve}</button>}
    </li>)}</ol>
  </section>;
}
