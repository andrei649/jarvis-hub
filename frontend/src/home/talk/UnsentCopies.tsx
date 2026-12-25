import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { onOwnerSession } from '../../api/owner-session';
import { historyOwnerKey } from '../../chat-history-search';
import { createDraftCipher, openDraftCopy, type DraftCopy } from './draft-copy';
import { showDateTime } from '../../clock';

const prefix = 'nerva.chat.unsent.';
const keys = () => Object.keys(localStorage).filter(k => k.startsWith(prefix)).sort().reverse();
type Writer = { scope: string; owner: string; key: string; seal: Awaited<ReturnType<typeof createDraftCipher>>; last: string | null };
type Props = Omit<DraftCopy, 'held'> & { instance?: string | null; held: ReadonlyArray<DraftCopy['held'][number] & { guidance?: unknown }>; lang: string; open: boolean; onClose: () => void };
export const recoveryTitle = (lang: string) => lang === 'ro' ? 'Recuperează textul netrimis' : 'Recover unsent text';

export function UnsentCopies({ draft, agent, session, instance, held, attached = [], lang, open, onClose }: Props) {
  const scope = JSON.stringify([agent, session, instance]);
  const ro = lang === 'ro';
  const [writer, setWriter] = useState<Writer | null>(null);
  const [status, setStatus] = useState<'idle'|'pending'|'saved'|'failed'>('idle');
  const [revision, refresh] = useState(0);
  const owner = useRef(historyOwnerKey());
  const close = useRef(onClose);
  close.current = onClose;
  const stop = (failed = false) => { setWriter(null); setStatus(failed ? 'failed' : 'idle'); };
  const invalidate = () => {
    if (owner.current === historyOwnerKey()) return;
    owner.current = historyOwnerKey();
    stop();
    close.current();
  };
  useLayoutEffect(invalidate);
  useEffect(() => {
    const off = onOwnerSession(invalidate);
    const changed = (event: StorageEvent) => {
      invalidate();
      if (!event.key || event.key.startsWith(prefix)) {
        if (writer && (!event.key || event.key === writer.key)) stop(true);
        refresh(n => n + 1);
      }
    };
    const leave = () => { stop(); close.current(); };
    window.addEventListener('pagehide', leave);
    window.addEventListener('storage', changed);
    return () => {
      off();
      window.removeEventListener('pagehide', leave);
      window.removeEventListener('storage', changed);
    };
  }, [writer]);

  // Project only display text and its labels. Held items also carry live account and turn guards.
  const copy = writer && (draft || held.length || attached.length) ? JSON.stringify({
    draft, agent, session, held: held.map(({ text, agent, session, guidance }) =>
      ({ text, agent, session, ...(guidance ? { correction: true } : {}) })),
    ...(attached.length ? { attached } : {}),
  }) : '';
  useLayoutEffect(() => {
    if (!writer) return;
    if (writer.scope !== scope) { stop(true); return; }
    let current = true;
    setStatus('pending');
    const save = async () => {
      const sealed = copy ? await writer.seal(JSON.parse(copy)) : null;
      await navigator.locks.request(writer.key, () => {
        if (!current || writer.owner !== historyOwnerKey()) return;
        // A deletion from another tab must win even if its storage event is still queued.
        if (localStorage.getItem(writer.key) !== writer.last) throw new Error('copy changed');
        if (sealed) localStorage.setItem(writer.key, sealed);
        else localStorage.removeItem(writer.key);
        writer.last = sealed;
        setStatus(sealed ? 'saved' : 'idle');
        refresh(n => n + 1);
      });
    };
    void save().catch(() => { if (current) stop(true); });
    return () => { current = false; };
  }, [writer, copy, scope]);

  return <>
    {(writer || status === 'failed') && <small className="n-composer__why" role="status">{{
      idle: ro ? 'Salvare locală activă' : 'Local saving on',
      pending: ro ? 'Se salvează…' : 'Saving…',
      saved: ro ? 'Textul netrimis a fost salvat' : 'Unsent text saved',
      failed: ro ? 'Salvarea s-a oprit. Verifică ultima copie din Opțiuni.' : 'Saving stopped. Check the last copy in Options.',
    }[status]}</small>}
    {open && <CopyDialog pending={status === 'pending'} ro={ro} title={recoveryTitle(lang)} revision={revision} writer={writer}
      start={next => { setWriter({...next, scope}); setStatus('pending'); }} stop={() => stop()} close={onClose}/>}
  </>;
}

function CopyDialog({ ro, title, revision, writer, pending, start, stop, close }: {
  ro:boolean; title:string; revision:number; writer:Writer|null; pending:boolean; start:(w:Omit<Writer,'scope'>)=>void; stop:()=>void; close:()=>void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const password = useRef<HTMLInputElement>(null);
  const [list, setList] = useState<string[]>([]);
  const [key, select] = useState('');
  const [opened, show] = useState<{key:string; value:string; text:DraftCopy} | null>(null);
  const preview = opened?.key === key ? opened.text : null;
  const [deletion, ask] = useState<{key:string; value:string} | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, fail] = useState(false);
  const generation = useRef(0);
  const owner = useRef(historyOwnerKey());
  useLayoutEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => { generation.current++; node.close(); };
  }, []);
  useLayoutEffect(() => {
    try {
      const available = keys();
      setList(available);
      select(current => available.includes(current) ? current : available[0] || '');
      if (opened && localStorage.getItem(opened.key) !== opened.value) show(null);
      if (deletion && localStorage.getItem(deletion.key) !== deletion.value) ask(null);
    } catch { show(null); ask(null); fail(true); }
  }, [revision, opened, deletion]);
  const act = async (action:'start'|'unlock'|'delete') => {
    const id = ++generation.current;
    const valid = () => id === generation.current && owner.current === historyOwnerKey();
    const phrase = password.current!.value;
    if (action !== 'delete' && (phrase.length < 12 || phrase.length > 1024)) {
      password.current!.reportValidity();
      password.current!.focus();
      return;
    }
    password.current!.value = '';
    setBusy(true); fail(false); show(null); ask(null);
    try {
      if (action === 'start') {
        if (!navigator.locks) throw new Error('unavailable');
        const seal = await createDraftCipher(phrase);
        if (valid()) start({ owner: owner.current, key: prefix + Date.now() + '.' + crypto.randomUUID(), seal, last:null });
      } else if (action === 'unlock') {
        const value = localStorage.getItem(key);
        if (!value) throw new Error('missing');
        const text = await openDraftCopy(phrase, value);
        if (valid() && value === localStorage.getItem(key)) show({key, value, text});
      } else if (deletion?.key !== key) {
        const value = localStorage.getItem(key);
        if (!value) throw new Error('missing');
        ask({key, value});
      } else {
        await navigator.locks.request(key, () => {
          if (!valid()) return;
          if (localStorage.getItem(key) !== deletion.value) throw new Error('copy changed');
          localStorage.removeItem(key);
          if (writer?.key === key) stop();
          const remaining = keys();
          setList(remaining);
          select(remaining[0] || '');
        });
      }
    } catch { if (valid()) fail(true); }
    finally { if (valid()) setBusy(false); }
  };
  const dismiss = () => { dialog.current?.close(); close(); };
  return createPortal(<dialog ref={dialog} className="n-unsent" aria-label={title} onCancel={e => { e.preventDefault(); dismiss(); }}
    onKeyDown={e => e.stopPropagation()} onPaste={e => e.stopPropagation()} onDrop={e => e.stopPropagation()}>
    <h2>{title}</h2>
    <p>{ro ? 'Salvarea include și copiile corecțiilor fără confirmare. Modelul le poate fi primit deja. Verifică răspunsul înainte să le retrimiți.' :
      'Saving includes copies of unconfirmed corrections. The model may already have received them. Check the reply before sending again.'}</p>
    <p>{ro ? 'Salvează criptat textul din casetă și mesajele în așteptare din această filă. Din atașamente păstrează doar numele. Salvarea se oprește când se schimbă conversația sau destinatarul și la reîncărcare. Copiile rămân în acest browser până le ștergi sau golești datele site-ului.' :
      'Save the text in the composer and held questions from this tab, encrypted. Of attachments it keeps only the names. Saving stops on a chat or recipient change and on reload. Copies stay in this browser until removed or site data is cleared.'}</p>
    <p>{ro ? 'Alege o parolă separată de minimum 12 caractere. Nu o putem recupera. Oricine are acces la browser poate șterge copiile și le poate citi dacă știe parola.' :
      'Choose a separate passphrase of at least 12 characters. It cannot be recovered. Anyone using this browser can delete copies and can read them with the passphrase.'}</p>
    <label>{ro ? 'Parolă locală' : 'Local passphrase'}<input ref={password} type="password" autoComplete="new-password" required minLength={12} maxLength={1024} disabled={busy}/></label>
    {writer ? <button type="button" disabled={busy || pending} onClick={stop}>{ro ? 'Oprește salvarea și păstrează copia' : 'Stop saving and keep copy'}</button> :
      <button type="button" disabled={busy} onClick={() => act('start')}>{ro ? 'Pornește salvarea' : 'Start saving'}</button>}
    {key ? <>
      <label>{ro ? 'Copie începută la' : 'Copy started'}<select disabled={busy} value={key} onChange={e => { select(e.target.value); show(null); ask(null); }}>
        {list.map(k => <option key={k} value={k}>{showDateTime(Number(k.slice(prefix.length).split('.')[0]))} · {k.slice(-6)}{writer?.key === k ? ' •' : ''}</option>)}
      </select></label>
      <button type="button" disabled={busy} onClick={() => act('unlock')}>{ro ? 'Deblochează' : 'Unlock'}</button>
      <button type="button" disabled={busy} onClick={() => act('delete')}>{deletion?.key === key ? (ro ? 'Confirmă ștergerea' : 'Confirm deletion') : (ro ? 'Șterge copia' : 'Delete copy')}</button>
      {preview && <section>
        <p>{ro ? 'Verifică istoricul înainte să copiezi textul. Unele mesaje pot fi deja trimise.' : 'Check history before copying. Some messages may already have been sent.'}</p>
        {[{text:preview.draft, agent:preview.agent, session:preview.session}, ...preview.held].map((item,i) => item.text && <div key={i}>
          <small>{item.agent} · {item.session || '—'}</small>
          <label>{'correction' in item && item.correction ? (ro ? 'Corecție fără confirmare ' : 'Unconfirmed correction ') + i :
            i ? (ro ? 'Mesaj în așteptare ' : 'Held follow-up ') + i : (ro ? 'Ciornă salvată' : 'Saved draft')}
            <textarea readOnly value={item.text} onFocus={e => e.currentTarget.select()}/></label>
        </div>)}
        {!!preview.attached?.length && <div role="note">
          <p>{ro ? 'Aceste atașamente ale ciornei s-au pierdut. Copia le păstrează doar numele, așa că atașează-le din nou:' :
            'These attachments of the draft are lost. The copy keeps only their names, so attach them again:'}</p>
          <ul>{preview.attached.map((name, i) => <li key={i}>{name}</li>)}</ul>
        </div>}
      </section>}
    </> : <p>{ro ? 'Nicio copie salvată.' : 'No saved copies.'}</p>}
    {busy && <p role="status">{ro ? 'Așteaptă înainte să închizi fereastra…' : 'Please wait before closing…'}</p>}
    {error && <p role="alert">{ro ? 'Operația a eșuat. Verifică parola și spațiul de stocare sau folosește un browser modern pe localhost ori HTTPS.' : 'Could not complete this action. Check the passphrase and browser storage, or use a modern browser on localhost or HTTPS.'}</p>}
    <button type="button" onClick={dismiss}>{ro ? 'Închide' : 'Close'}</button>
  </dialog>, document.body);
}
