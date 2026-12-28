/* H522: whole files with a message (PDF, Office, notebook, text). The hub keeps each file for this
   chat and agent, also over a restart, until it is deleted or its time is up. A message names the
   chosen ones, and the hub gives the agent their text. A passage of a document, reviewed word by
   word, is composer-office.tsx. */
import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { apiFetchOnce, apiPostChatFile } from './api/client';
import { onOwnerSession } from './api/owner-session';
import { showDate } from './clock';
import { defineStrings, pick } from './frame/strings';

export type KeptFile = { id: string; name: string; size: number; text_bytes: number; sent_bytes: number; notes: string[]; kept_until: string };
/** What a message names of a kept file, beside the reviewed passages of `attachments`. */
export type FileReference = { name: string; kept: string };
const MAX_CHOSEN = 8, MAX_BYTES = 10 * 1024 * 1024, MAX_TEXT = 128_000;
const PATH = '/api/chat/attachments';
export const FILE_ACCEPT = '.pdf,.docx,.xlsx,.pptx,.odt,.ods,.epub,.rtf,.ipynb,.txt,.md,.csv,.tsv,.json,.yaml,.yml,.toml,.ini,.xml,.html,.log,.py,.js,.ts,.tsx,.css,.sql,.sh,text/*';

const FILE_STRINGS = defineStrings({
  en: {
    title: 'Files for this message', whole: 'Whole file (PDF, Office, text)', saved: 'Files kept in this chat',
    reading: 'Reading', tooLarge: 'the file must be between 1 byte and 10 MiB', failed: 'the file could not be kept. Check the connection and try again',
    owner: 'Only the owner can attach files. Sign in and try again.', none: 'No files are kept for this chat and agent.',
    unread: 'The kept files could not be read.', many: 'At most 8 files with one message.',
    tooMuch: 'The text of the chosen files is over 128,000 bytes, which is what one message carries. Leave one out.', cut: 'only the first 64,000 bytes of its text are sent',
    use: 'Send with the message', leave: 'Leave out', remove: 'Delete', removeAll: 'Delete all files', until: 'kept until', close: 'Close',
    gone: 'A chosen file is no longer kept. Attach it again.', notDeleted: 'The file could not be deleted.',
    where: 'The agent gets the text of the chosen files; when a cloud model answers, the text goes to it. The copy stays on Nerva’s computer.',
    images: 'Send images and files in separate messages.', vault: 'Not attached: vault notes are open for this message. Close them under Attach, or send the message first.',
    other: 'Not attached: this message already carries a passage or a result from elsewhere. Send it or take that out first.', sending: 'Still reading the files…', command: 'A command that starts with / cannot carry files or images. Write an ordinary message, or leave them out.',
  },
  ro: {
    title: 'Fișiere pentru mesaj', whole: 'Fișier întreg (PDF, Office, text)', saved: 'Fișierele păstrate ale conversației',
    reading: 'Se citește', tooLarge: 'fișierul trebuie să aibă între 1 octet și 10 MiB', failed: 'fișierul nu a putut fi păstrat. Verifică conexiunea și încearcă din nou',
    owner: 'Doar proprietarul poate atașa fișiere. Conectează-te și încearcă din nou.', none: 'Nu există fișiere păstrate pentru această conversație și acest agent.',
    unread: 'Fișierele păstrate nu au putut fi citite.', many: 'Cel mult 8 fișiere într-un mesaj.',
    tooMuch: 'Textul fișierelor alese depășește 128.000 de octeți, cât duce un mesaj. Scoate unul.', cut: 'din text se trimit doar primii 64.000 de octeți',
    use: 'Trimite cu mesajul', leave: 'Scoate din mesaj', remove: 'Șterge', removeAll: 'Șterge toate fișierele', until: 'păstrat până la', close: 'Închide',
    gone: 'Un fișier ales nu mai este păstrat. Atașează-l din nou.', notDeleted: 'Fișierul nu a putut fi șters.',
    where: 'Agentul primește textul fișierelor alese; dacă răspunde un model din cloud, textul ajunge la el. Copia rămâne pe calculatorul Nervei.',
    images: 'Trimite imaginile și fișierele în mesaje separate.', vault: 'Nu s-a atașat: notele din vault sunt deschise pentru acest mesaj. Închide-le din Atașează sau trimite întâi mesajul.',
    other: 'Nu s-a atașat: mesajul duce deja un pasaj sau un rezultat din altă parte. Trimite-l sau scoate-l întâi pe acela.', sending: 'Se citesc fișierele…', command: 'O comandă care începe cu / nu poate duce fișiere sau imagini. Scrie un mesaj obișnuit sau scoate-le.',
  },
});
const words = (ro: boolean) => pick(FILE_STRINGS, ro ? 'ro' : 'en');

function isKept(value: unknown): value is KeptFile {
  const row = value as KeptFile;
  return !!row && typeof row === 'object' && /^at-[0-9a-f]{32}$/.test(row.id) && typeof row.name === 'string' && !!row.name && row.name.length <= 200
    && [row.size, row.text_bytes, row.sent_bytes].every(Number.isInteger) && Array.isArray(row.notes) && row.notes.every(note => typeof note === 'string')
    && typeof row.kept_until === 'string';
}
const sizeWords = (size: number) => size < 1024 ? `${size} B` : size < 1024 * 1024 ? `${Math.round(size / 1024)} KB` : `${(size / 1024 / 1024).toFixed(1)} MB`;

export function useChatFiles(agent: string, session: string, blocked: boolean, lang: string) {
  const s = words(lang === 'ro');
  const [chosen, setChosen] = useState<KeptFile[]>([]);
  const [kept, setKept] = useState<KeptFile[] | null>(null);
  const [reading, setReading] = useState<string[]>([]);
  const [problems, setProblems] = useState<string[]>([]);
  const input = useRef<HTMLInputElement>(null);
  const run = useRef(new AbortController());
  const chosenNow = useRef<KeptFile[]>([]);
  const choose = (next: KeptFile[]) => { chosenNow.current = next; setChosen(next); };
  const place = `agent=${encodeURIComponent(agent)}${session ? `&session_id=${encodeURIComponent(session)}` : ''}`;
  const clear = () => {
    run.current.abort(); run.current = new AbortController();
    choose([]); setKept(null); setReading([]); setProblems([]);
  };
  // The hub's current chat takes a file before the page has learnt that chat's name.
  const before = useRef({ agent, session });
  useLayoutEffect(() => {
    const named = !before.current.session && session && before.current.agent === agent;
    before.current = { agent, session };
    if (!named) clear();
  }, [agent, session]);
  useEffect(() => () => run.current.abort(), []);
  useEffect(() => onOwnerSession(current => { if (current && !current.signed_in) clear(); }), []);

  const why = async (response: Response, name: string) => {
    if (response.status === 401 || response.status === 403) return s.owner;
    const body = await response.json().catch(() => null) as { detail?: unknown } | null;
    return `${name}: ${typeof body?.detail === 'string' ? body.detail.slice(0, 300) : s.failed}`;
  };
  const add = async (files: Iterable<File>) => {
    if (blocked) return;
    const signal = run.current.signal;
    setProblems([]);
    for (const file of files) {
      const name = file.name || 'file';
      const problem = (text: string) => setProblems(current => [...current, text]);
      if (!file.size || file.size > MAX_BYTES) { problem(`${name}: ${s.tooLarge}`); continue; }
      if (chosenNow.current.length >= MAX_CHOSEN) { problem(s.many); break; }
      setReading(current => [...current, name]);
      try {
        const response = await apiPostChatFile(`${PATH}?${place}&name=${encodeURIComponent(name.slice(-300))}`, file, signal);
        const text = response.ok ? '' : await why(response, name);
        const row: unknown = response.ok ? await response.json() : null;
        if (signal.aborted) return;
        if (text) { problem(text); continue; }
        if (!isKept(row)) throw new Error('invalid file');
        if (!chosenNow.current.some(item => item.id === row.id)) choose([...chosenNow.current, row]);
        setKept(current => current && !current.some(item => item.id === row.id) ? [...current, row] : current);
      } catch { if (!signal.aborted) problem(`${name}: ${s.failed}`); else return; }
      finally {
        if (!signal.aborted) setReading(current => { const at = current.indexOf(name); return at < 0 ? current : current.filter((_, i) => i !== at); });
      }
    }
  };
  /** Read what is kept; a chosen file that is not among it is dropped, and that is said. */
  const show = async (open = true) => {
    const signal = run.current.signal;
    try {
      const response = await apiFetchOnce(`${PATH}?${place}`, { admin: true, signal });
      if (signal.aborted) return;
      if (!response.ok) { setProblems([response.status === 401 || response.status === 403 ? s.owner : s.unread]); return; }
      const files = (await response.json() as { files?: unknown }).files;
      if (signal.aborted) return;
      if (!Array.isArray(files) || !files.every(isKept)) throw new Error('invalid files');
      const still = chosenNow.current.filter(item => files.some(file => file.id === item.id));
      setProblems(still.length < chosenNow.current.length ? [s.gone] : []);
      choose(still);
      if (open) setKept(files);
    } catch { if (!signal.aborted) setProblems([s.unread]); }
  };
  const remove = async (id: string | null) => {
    const signal = run.current.signal;
    try {
      const response = await apiFetchOnce(`${PATH}${id ? `/${id}` : ''}?${place}`, { admin: true, method: 'DELETE' });
      if (signal.aborted) return;
      if (!response.ok && !(id && response.status === 404)) throw new Error('not deleted');
      choose(id ? chosenNow.current.filter(item => item.id !== id) : []);
      setKept(current => current && (id ? current.filter(item => item.id !== id) : []));
      setProblems([]);
    } catch { if (!signal.aborted) setProblems([s.notDeleted]); }
  };
  const toggle = (file: KeptFile) => {
    if (chosenNow.current.some(item => item.id === file.id)) choose(chosenNow.current.filter(item => item.id !== file.id));
    else if (chosenNow.current.length >= MAX_CHOSEN) { setProblems([s.many]); return; }
    else choose([...chosenNow.current, file]);
    setProblems([]);
  };
  const tooMuch = chosen.reduce((sum, file) => sum + file.sent_bytes, 0) > MAX_TEXT;
  return { chosen, kept, reading, problems, input, words: s, clear, add, show, remove, toggle, tooMuch, blocked,
    /** They hold the message: chosen, or still on their way. */
    active: chosen.length > 0 || reading.length > 0,
    why: reading.length ? s.sending : tooMuch ? s.tooMuch : null,
    references: (): FileReference[] => chosen.map(file => ({ name: file.name, kept: file.id })),
    say: (text: string) => setProblems([text]), unsay: (text: string) => setProblems(current => current.length === 1 && current[0] === text ? [] : current), hide: () => { setKept(null); setProblems([]); } };
}
export type FilesDraft = ReturnType<typeof useChatFiles>;

export function ChatFilesInput({ draft }: { draft: FilesDraft }) {
  return <input ref={draft.input} type="file" multiple accept={FILE_ACCEPT} aria-label={draft.words.whole} style={{ display: 'none' }}
    onChange={event => { void draft.add(Array.from(event.target.files || [])); event.target.value = ''; }}/>;
}

export function ChatFiles({ draft, lang }: { draft: FilesDraft; lang: string }) {
  const s = draft.words;
  if (!draft.active && !draft.kept && !draft.problems.length) return null;
  const rows = draft.kept ? [...draft.chosen.filter(file => !draft.kept!.some(item => item.id === file.id)), ...draft.kept] : draft.chosen;
  const isChosen = (file: KeptFile) => draft.chosen.some(item => item.id === file.id);
  return <div className="n-composer__staged" data-staged="files" role="group" aria-label={s.title} style={{ maxHeight: '32vh', overflow: 'auto' }}>
    {draft.kept && <p><strong>{s.saved}</strong>{' '}<button type="button" className="tool-btn" onClick={draft.hide}>{s.close}</button></p>}
    {draft.kept && !rows.length && <p role="status">{s.none}</p>}
    {rows.map(file => <div key={file.id} data-chat-file={isChosen(file) ? 'chosen' : 'kept'} style={{ overflowWrap: 'anywhere', marginBottom: 6 }}>
      <strong>{file.name}</strong> <small>{sizeWords(file.size)} · {s.until} {showDate(file.kept_until, lang)}
        {file.sent_bytes < file.text_bytes && ` · ${s.cut}`}{file.notes.map(note => ` · ${note}`)}</small>{' '}
      <button type="button" className="tool-btn" aria-label={`${isChosen(file) ? s.leave : s.use}: ${file.name}`} onClick={() => draft.toggle(file)}>{isChosen(file) ? s.leave : s.use}</button>{' '}
      <button type="button" className="tool-btn" aria-label={`${s.remove}: ${file.name}`} onClick={() => { void draft.remove(file.id); }}>{s.remove}</button>
    </div>)}
    {!!draft.kept?.length && <button type="button" className="tool-btn" onClick={() => { void draft.remove(null); }}>{s.removeAll}</button>}
    {draft.reading.map((name, i) => <p key={i} role="status">{s.reading} {name}…</p>)}
    {draft.problems.map((text, i) => <p key={i} role="alert">{text}</p>)}
    {draft.chosen.length > 0 && <p><small>{s.where}</small></p>}
  </div>;
}
