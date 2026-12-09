import React, {useEffect, useRef, useState} from 'react';
import {apiPost} from './api/client';
import {readChatView} from './chat-window';
import {SessionBranch, type BranchReceipt} from './panels/session-branch';
import type {CurrentSessionSnapshot} from './session-recovery';
import './chat-task-dialog.css';

export type ChatCommand = {
  kind: 'open' | 'branch';
  selector: string;
  session: string | null;
  instance: string | null;
  current: () => boolean;
};

export function ChatSessionDialog({command, ro, close, select}: {
  command: ChatCommand; ro: boolean; close: () => void; select: (view:CurrentSessionSnapshot) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const generation = useRef(0);
  const [selector,setSelector] = useState(command.selector);
  const [choices,setChoices] = useState<{id:string;title:string}[]>([]);
  const [copy,setCopy] = useState<BranchReceipt|null>(null);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState('');
  const branch = command.kind === 'branch';
  const open = async (value:string) => {
    const request = ++generation.current;
    setBusy(true); setError(''); setChoices([]);
    try {
      if (!command.current()) throw Error();
      if (copy && !copy.session_instance) throw Error();
      const view = copy ? await readChatView(copy.session_id,copy.session_instance) :
        await apiPost<CurrentSessionSnapshot>('/sessions/resolve', {selector:value,view:true}, {admin:true});
      if (request !== generation.current) return;
      if (!command.current() || typeof view?.session !== 'string' || !view.session ||
          typeof view.session_instance !== 'string' || !view.session_instance || !Array.isArray(view.turns) ||
          (copy && view.session !== copy.session_id)) throw Error();
      select(view);
      close();
    } catch (e:any) {
      if (request !== generation.current) return;
      const candidates = e?.body?.candidates;
      if (command.current() && e?.body?.error === 'ambiguous_selector' && Array.isArray(candidates)) {
        setChoices(candidates.filter(c => typeof c?.id === 'string' && typeof c.title === 'string'));
        setError(ro ? 'Alege conversația dorită.' : 'Choose the conversation you meant.');
      } else {
        setError(ro ? 'Nu am putut deschide conversația. Verifică numele, accesul și conversația curentă.' :
          'Could not open this chat. Check its name, your access and the current conversation.');
      }
    } finally { if (request === generation.current) setBusy(false); }
  };
  useEffect(() => {
    const dialog = ref.current!;
    const opener = document.activeElement;
    dialog.showModal();
    if (!branch && command.selector) void open(command.selector);
    return () => {
      ++generation.current;
      dialog.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, [command]);
  const heading = branch ? (ro ? 'Creează o ramură' : 'Branch this chat') : (ro ? 'Deschide o conversație' : 'Open a saved chat');
  return <dialog ref={ref} className="chat-task-dialog chat-session-dialog" aria-label={heading} onCancel={close}>
    <h2>{heading}</h2>
    {!branch ? <form onSubmit={e=>{e.preventDefault(); if (!busy && selector.trim()) void open(selector.trim());}}>
      <label>{ro ? 'Titlu, identificator sau latest' : 'Title, ID or latest'}
        <input autoFocus value={selector} maxLength={128} disabled={busy} onChange={e=>{setSelector(e.target.value);setChoices([]);setError('');}}/>
      </label>
      <p>{ro ? 'Schimbă conversația doar în această fereastră. /sessions arată conversațiile recente.' :
        'Only this window switches chats. Use /sessions to list recent conversations.'}</p>
      <button type="submit" disabled={busy || !selector.trim()}>{ro ? 'Deschide' : 'Open'}</button>
    </form> : copy ? <>
      <p role="status">{ro ? 'Copie salvată' : 'Copy saved'} · {copy.session_id} · {copy.turn_count} {ro ? 'mesaje' : 'messages'}</p>
      <button disabled={busy} onClick={()=>void open(copy.session_id)}>{ro ? 'Deschide copia' : 'Open copy'}</button>
    </> : command.session && command.instance && !command.selector ?
      <SessionBranch sid={command.session} instance={command.instance} onBranch={setCopy}/> :
      <p>{ro ? 'Scrie /branch fără argumente într-o conversație salvată.' : 'Use /branch without arguments in a saved chat.'}</p>}
    {busy && <p role="status">{ro ? 'Se deschide…' : 'Opening…'}</p>}
    {error && <p role="alert">{error}</p>}
    {choices.map(c=><button key={c.id} disabled={busy} onClick={()=>void open(c.id)}>{c.title} · {c.id}</button>)}
    <footer><button onClick={close}>{ro ? 'Închide' : 'Close'}</button></footer>
  </dialog>;
}
