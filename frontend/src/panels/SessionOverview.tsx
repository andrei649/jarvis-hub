/* H438 / H218 — what the chat store holds, and what happens to chats by itself.
   `POST /sessions/stats` counts the chats, what they used, how large the store is and what the
   automatic sweep is set to do. `GET /sessions/defaults` reads the two settings behind it: after
   how many idle days a chat is archived (0: never), and the default project folder with the
   folders that can be picked. Both are saved through the settings routes, which refuse a folder
   the hub could not use. */
import React, { useRef, useState } from 'react';
import { apiGet, apiPost, apiPut } from '../api/client';
import { refusalReason } from '../panel-kit';
import { showDate } from '../clock';

type Stats = {
  chats: number; sessions: number; messages: number; archived: number; pinned: number; telegram: number;
  by_source: Record<string, number>; by_model: Record<string, number>;
  tokens: number; cost_usd: number; tokens_unknown: number; cost_unknown: number;
  transcript_bytes: number; database_bytes: number; deletes_kept: number; deletes_kept_bytes: number;
  sweep: { archive_after_days: number; delete_after_days: number; delete_awaits_approval: boolean; last_run_at: string | null };
};
type Defaults = { archive_after_days: number; max_days: number; project_dir: string; project_problem: string | null;
  folders: { path: string; repository: boolean }[]; more: boolean };

const small = { fontSize: 'var(--n-fs-meta)' } as const;
const list = (counts: Record<string, number>, none: string) =>
  Object.entries(counts).map(([name, n]) => `${name} ${n}`).join(', ') || none;

export function size(bytes: number): string {
  let value = bytes;
  for (const unit of ['bytes', 'KB', 'MB']) {
    if (value < 1024) return `${unit === 'bytes' ? value : value.toFixed(1)} ${unit}`;
    value /= 1024;
  }
  return `${value.toFixed(1)} GB`;
}

/** The refusal of a settings write says which field and why; the general reason does not. */
const settingRefusal = (err: any) => {
  const details = err?.body?.details;
  return Array.isArray(details) && details.length ? details.join('; ') : refusalReason(err, 'the hub did not answer');
};

export function SessionOverview() {
  const [stats, setStats] = useState<Stats | null>(null);
  const [defaults, setDefaults] = useState<Defaults | null>(null);
  const [days, setDays] = useState('0');
  const [folder, setFolder] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const running = useRef(false);

  const run = async (work: () => Promise<void>, failed: string) => {
    if (running.current) return;
    running.current = true; setBusy(true); setError(''); setNote('');
    try { await work(); } catch (err: any) { setError(`${failed} · ${settingRefusal(err)}`); }
    finally { running.current = false; setBusy(false); }
  };
  const readDefaults = async () => {
    const answer = await apiGet<Defaults>('/sessions/defaults', { admin: true });
    if (!Array.isArray(answer?.folders)) throw new Error('invalid answer');
    setDefaults(answer); setDays(String(answer.archive_after_days)); setFolder(answer.project_dir);
  };
  const count = () => stats ? setStats(null) : void run(async () => {
    const answer = await apiPost<Stats>('/sessions/stats', {}, { admin: true });
    if (typeof answer?.chats !== 'number' || !answer.sweep) throw new Error('invalid answer');
    setStats(answer);
  }, 'not counted');
  const dayCount = Number(days);
  const badDays = !!defaults && (!/^\d+$/.test(days) || dayCount > defaults.max_days);
  const save = (category: string, values: Record<string, unknown>, said: string) => run(async () => {
    const answer: any = await apiPut(`/api/admin/settings/${category}`, { values }, { admin: true });
    await readDefaults();
    setNote(answer?.pending ? `Request ${answer.pending} waits for your approval, because this would delete more chats by itself.` : said);
  }, 'not saved');

  return <section aria-label="Chat storage and defaults" style={{ marginBottom: 6, overflowWrap: 'anywhere' }}>
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
      <button className="tool-btn" disabled={busy} aria-expanded={!!stats} onClick={count}>statistics…</button>
      <button className="tool-btn" disabled={busy} aria-expanded={!!defaults}
        onClick={() => defaults ? setDefaults(null) : void run(readDefaults, 'not read')}>automatic archive and default project…</button>
    </div>
    {stats && <dl aria-label="Chat statistics" style={{ ...small, display: 'grid', gridTemplateColumns: 'auto 1fr', gap: '2px 10px', margin: '6px 0' }}>
      <dt>Chats</dt><dd style={{ margin: 0 }}>{stats.chats} ({stats.archived} archived, {stats.pinned} pinned, {stats.telegram} with Telegram), {stats.messages} messages</dd>
      <dt>Sources</dt><dd style={{ margin: 0 }}>{list(stats.by_source, 'none')}</dd>
      <dt>Models</dt><dd style={{ margin: 0 }}>{list(stats.by_model, 'none recorded')}</dd>
      <dt>Used</dt><dd style={{ margin: 0 }}>{stats.tokens.toLocaleString('en-US')} tokens, ${stats.cost_usd.toFixed(4)}
        {(stats.tokens_unknown > 0 || stats.cost_unknown > 0) && ` or more: not all is recorded for ${Math.max(stats.tokens_unknown, stats.cost_unknown)} chats`}</dd>
      <dt>Size</dt><dd style={{ margin: 0 }}>{size(stats.transcript_bytes)} of saved chats, {size(stats.database_bytes)} chat database, {size(stats.deletes_kept_bytes)} in {stats.deletes_kept} deletes that can be undone</dd>
      <dt>Automatic</dt><dd style={{ margin: 0 }}>
        {stats.sweep.archive_after_days ? `archives chats not used for ${stats.sweep.archive_after_days} days` : 'archives nothing'}
        {', '}{stats.sweep.delete_after_days ? `deletes archived ones not used for ${stats.sweep.delete_after_days} days`
          : stats.sweep.delete_awaits_approval ? 'deletes nothing until you approve it' : 'deletes nothing'}
        {stats.sweep.last_run_at && `, last ran ${showDate(new Date(stats.sweep.last_run_at))}`}</dd>
    </dl>}
    {defaults && <div role="group" aria-label="Automatic archive and default project" style={{ ...small, margin: '6px 0', display: 'grid', gap: 6 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
        <label>Archive chats not used for <input aria-label="Archive after days" type="number" min="0" max={defaults.max_days} value={days}
          aria-invalid={badDays} onChange={(event) => setDays(event.target.value)} style={{ width: '5em' }} /> days (0: never)</label>
        <button className="tool-btn" disabled={busy || badDays || dayCount === defaults.archive_after_days}
          onClick={() => void save('memory', { auto_archive_days: dayCount }, dayCount ? `Chats not used for ${dayCount} days are archived from now on. Pinned chats stay.` : 'Chats are not archived by themselves.')}>save</button>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
        <label style={{ display: 'flex', gap: 6, alignItems: 'center', flex: '1 1 260px' }}>Default project folder
          <input aria-label="Default project folder" list="default-project-folders" value={folder} maxLength={4096}
            placeholder="none" onChange={(event) => setFolder(event.target.value)} style={{ flex: 1, minWidth: 0 }} /></label>
        <datalist id="default-project-folders">
          {defaults.folders.map((one) => <option key={one.path} value={one.path}>{one.repository ? 'git repository' : 'folder'}</option>)}
        </datalist>
        <button className="tool-btn" disabled={busy || folder.trim() === defaults.project_dir}
          onClick={() => void save('llm', { project_dir: folder.trim() }, folder.trim() ? `Your chats now work with ${folder.trim()}.` : 'No default project.')}>save</button>
      </div>
      {defaults.project_problem && <div role="alert" style={{ color: 'var(--amber)' }}>The saved project folder is not used: {defaults.project_problem}.</div>}
      <div style={{ color: 'var(--ink-2)' }}>
        A chat reads the project’s instruction files and trusted skills, and /worktree, /diff, /review and /verify work there.
        A relative path given to a file tool still starts at the first folder Nerva may open.
      </div>
    </div>}
    {note && <div role="status" style={small}>{note}</div>}
    {error && <div role="alert" style={{ ...small, color: 'var(--red)' }}>{error}</div>}
  </section>;
}
