/* The page the hub's own browser has open, beside the conversation (H308, H541, H216): its picture and words after
   the last approved step, and the controls to open a page, use it, hold it and close it.

   - Looking is free: the hub answers from its memory and no browser is asked.
   - Opening and using raise a card; the slip links to it. Nothing here approves.
   - The words, the title and the names of the elements are the page's own: text only, and no link leads to it.
   - The hub started again: its browser closed with it. The last picture stays, said to be old, and the page is
     opened again with one card. A hub that does not answer is asked again until it does. */
import React, { useEffect, useRef, useState } from 'react';
import { apiDelete, apiGet, apiGetBlob, apiPost } from '../api/client';
import { PageQuestion } from '../browser-page-questions';
import { showTime } from '../clock';
import { ApprovalSlip } from '../home/talk/ApprovalSlip';
import { usePolled, type Polled } from '../signals/poll';
import { addressToOpen, askOnPage, askToOpen, PREVIEW_PATH, type Asked, type PageElement, type PageView, type PreviewAnswer } from './pages';
import { remember, remembered, type RememberedPage } from './remembered';

const ASK_MS = 3_000;

/** Why no page can be opened on this hub, in the owner's terms: hub reason -> what to do. */
const UNAVAILABLE: Record<string, { text: string }> = {
  browser_switched_off: { text: 'The browser is switched off on this hub. Switch it on with NERVA_PLAYWRIGHT_HOST=1 in its file .env and start Nerva again.' },
  browser_needs_action_kernel: { text: 'The browser needs NERVA_UNIFIED_ACTION_API=1 and NERVA_ACTION_KERNEL=1 in the file .env of this hub.' },
  browser_needs_mediation: { text: 'The browser needs NERVA_TASK_MEDIATION=enforce in the file .env of this hub.' },
  browser_engine_unsupported: { text: 'This hub is set to another browser than Chrome or Chromium, and only those work.' },
  browser_allowlist_unavailable: { text: 'No site is named that the browser may open. Name them in NERVA_BROWSER_ALLOWED_DOMAINS in the file .env of this hub.' },
  browser_package_missing: { text: 'The browser part is not installed on this hub. The manual page about the browser has the command.' },
  browser_chrome_missing: { text: 'No Chrome or Chromium was found on this hub.' },
  browser_cleanup_unverified: { text: 'An earlier browser could not be closed for certain, so no new one is started. Close Chrome windows that Nerva left and start Nerva again.' },
};
const ENDED: Record<string, { text: string }> = {
  finished: { text: 'The plan is done and its browser is closed. This is the page as it was last.' },
  failed: { text: 'The plan ended early and its browser is closed. This is the page as it was last.' },
  closed: { text: 'The page is closed. This is how it was last.' },
  time_is_up: { text: 'The page was closed because its time was up. This is how it was last.' },
  withdrawn: { text: 'The page was closed because its permission no longer held. This is how it was last.' },
  browser_ended: { text: 'The browser ended by itself. This is the page as it was last.' },
};
const REFUSED: Record<string, { text: string }> = {
  browser_session_changed: { text: 'The page has changed since. Look at it again before you ask.' },
  browser_session_paused: { text: 'The page is paused. Go on with it first.' },
  browser_session_unavailable: { text: 'This page is closed or busy now.' },
  browser_session_capacity: { text: 'Another page is still open. Close it first.' },
  stale_browser_ref: { text: 'The element is no longer on the page. Read the page again.' },
};
const FIELDS = /^(?:input|textarea|textbox|searchbox|combobox)$/;

const reasonText = (reason: string, detail: string) => REFUSED[reason]?.text || detail || reason;
const isRecord = (v: unknown): v is Record<string, any> => typeof v === 'object' && v !== null && !Array.isArray(v);
const messageOf = (error: unknown) => {
  const body = isRecord(error) && isRecord(error.body) ? error.body : null;
  return body && typeof body.reason === 'string' ? reasonText(body.reason, typeof body.detail === 'string' ? body.detail : '')
    : error instanceof Error ? error.message.slice(0, 240) : 'request_failed';
};
const answers = (reading: Polled<unknown>) => reading.state === 'live' || reading.state === 'stale' || reading.state === 'empty';

/** The picture of the page as an object URL (an <img> cannot send the owner's credential). The last one stays while a
 *  newer one is fetched, while the hub is silent and after the page is gone. */
function usePicture(page: PageView | null, answering: boolean, checkedAt: number | null) {
  const [shown, setShown] = useState<{ url: string; id: string; number: number } | null>(null);
  const [failed, setFailed] = useState(false);
  const url = useRef('');
  const show = (next: { url: string; id: string; number: number } | null) => {
    if (url.current) URL.revokeObjectURL(url.current);
    url.current = next?.url || '';
    setShown(next);
  };
  const wanted = page ? `${page.id} ${page.number}` : '';
  const have = shown ? `${shown.id} ${shown.number}` : '';
  const again = failed ? checkedAt : 0;             // one more try with each answer of the hub
  useEffect(() => {
    if (!page || !answering || wanted === have) return undefined;
    if (!page.picture) { show(null); return undefined; }
    let live = true;
    apiGetBlob(`/api/browser/preview/${page.id}/picture`, { admin: true }).then((blob) => {
      if (!live) return;
      setFailed(false);
      show({ url: URL.createObjectURL(new Blob([blob], { type: 'image/jpeg' })), id: page.id, number: page.number });
    }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [wanted, answering, again]);  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { if (url.current) URL.revokeObjectURL(url.current); url.current = ''; }, []);
  return { url: shown?.url || '', current: !!page && wanted === have, failed, drop: () => show(null) };
}

/** The words of the page, a part at a time. */
function PageWords({ page }: { page: PageView }) {
  const [text, setText] = useState('');
  const [next, setNext] = useState<number | null>(0);
  const [cut, setCut] = useState(false);
  const [problem, setProblem] = useState('');
  const load = (offset: number, before: string, live: () => boolean) => {
    setProblem('');
    apiGet(`/api/browser/preview/${page.id}/text?offset=${offset}`, { admin: true }).then((raw) => {
      if (!live() || !isRecord(raw) || typeof raw.text !== 'string') return;
      setText(before + raw.text);
      setNext(Number.isSafeInteger(raw.next_offset) ? raw.next_offset : null);
      setCut(raw.truncated === true);
    }).catch((error) => { if (live()) setProblem(messageOf(error)); });
  };
  useEffect(() => {
    let here = true;
    load(0, '', () => here);
    return () => { here = false; };
  }, [page.id, page.number]);  // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <section aria-label="Words of the page" className="n-preview__words" tabIndex={0}>
      {problem ? <p role="alert">The words could not be read: {problem}</p>
        : text ? <p className="n-preview__text">{text}</p> : <p>{next === null ? 'No words were found on this page.' : 'Reading…'}</p>}
      {text && next !== null && <button type="button" className="n-btn n-btn--sm" onClick={() => load(next, text, () => true)}>Read on</button>}
      {cut && next === null && <p>The page has more words than are kept here.</p>}
    </section>
  );
}

type Outcome = { status: string; ok: boolean | null; reason: string; detail: string };
const readOutcome = (raw: unknown): Outcome => {
  if (!isRecord(raw) || raw.found !== true || typeof raw.status !== 'string') throw new Error('malformed');
  return { status: raw.status, ok: typeof raw.ok === 'boolean' ? raw.ok : null,
    reason: typeof raw.reason === 'string' ? raw.reason : '', detail: typeof raw.detail === 'string' ? raw.detail : '' };
};

/** The card that was raised, until it is decided and done. */
function AskedCard({ task, lang, onDone, onDismiss }: { task: number; lang: string; onDone: () => void; onDismiss: () => void }) {
  const reading = usePolled<Outcome>(`/api/browser/tasks/${task}`, { admin: true, intervalMs: ASK_MS, parse: readOutcome });
  const { status = '', ok = null, reason = '', detail = '' } = reading.value ?? {};
  const done = status === 'done' && ok === true;
  useEffect(() => { if (done) onDone(); }, [done]);  // eslint-disable-line react-hooks/exhaustive-deps
  if (done) return null;
  if (status === 'approved' || status === 'running') {
    return <p role="status" className="n-preview__note">Approved. It is done within a minute, and the picture follows.</p>;
  }
  const refused = status === 'rejected' || status === 'expired' || status === 'deferred';
  if (refused || status === 'done' || status === 'failed' || status === 'quarantined' || reading.status === 404) {
    return (
      <p role="status" className="n-preview__note">
        {refused ? 'You did not approve it, so nothing was done.' : <>It was not done: {reasonText(reason || status || 'unknown', detail)}</>}{' '}
        <button type="button" className="n-btn n-btn--sm n-btn--quiet" onClick={onDismiss}>All right</button>
      </p>
    );
  }
  return <ApprovalSlip ids={[task]} lang={lang} />;
}

const elementName = (row: PageElement) => `${row.role} “${row.name || row.ref}”`;

function UsePage({ page, busy, ask }: { page: PageView; busy: boolean; ask: (steps: Record<string, unknown>[]) => void }) {
  const open = page.open!;
  const [ref, setRef] = useState('');
  const [text, setText] = useState('');
  const [enter, setEnter] = useState(false);
  // The names restart with every picture: an element chosen on the old one is not asked for on the new one.
  useEffect(() => { setRef(''); }, [page.id, open.generation, page.number]);
  const chosen = open.refs.find((row) => row.ref === ref);
  const off = busy || open.active || open.paused || !!open.dialog;
  const scroll = (direction: 'up' | 'down') => ask([{ action: 'scroll', ref: (chosen ?? open.refs[0]).ref, direction, pixels: 600 }]);
  return (
    <fieldset className="n-preview__use" disabled={off}>
      <legend>Use the page</legend>
      <p className="n-preview__hint">Each of these raises a card. Nothing is done on the page before you approve it.</p>
      <label htmlFor="preview-element">Element</label>
      <select id="preview-element" className="n-field" value={ref} onChange={(event) => setRef(event.target.value)}>
        <option value="">{open.refs.length ? 'Choose an element…' : 'Read the page again to see its elements'}</option>
        {open.refs.map((row) => <option key={row.ref} value={row.ref}>{elementName(row)}</option>)}
      </select>
      <div className="n-preview__row">
        <button type="button" className="n-btn n-btn--sm" disabled={!chosen} onClick={() => ask([{ action: 'click', ref }])}>Click it</button>
        <button type="button" className="n-btn n-btn--sm" disabled={!open.refs.length} onClick={() => scroll('down')}>Scroll down</button>
        <button type="button" className="n-btn n-btn--sm" disabled={!open.refs.length} onClick={() => scroll('up')}>Scroll up</button>
        <button type="button" className="n-btn n-btn--sm" onClick={() => ask([{ action: 'back' }])}>Go back</button>
        <button type="button" className="n-btn n-btn--sm" onClick={() => ask([{ action: 'snapshot' }])}>Read again</button>
      </div>
      {chosen && FIELDS.test(chosen.role) && (
        <div className="n-preview__row">
          <label htmlFor="preview-text">Text for it</label>
          <input id="preview-text" className="n-field" value={text} maxLength={4_000} autoComplete="off" onChange={(event) => setText(event.target.value)} />
          <label><input type="checkbox" checked={enter} onChange={(event) => setEnter(event.target.checked)} /> then press Enter</label>
          <button type="button" className="n-btn n-btn--sm" disabled={!text}
            onClick={() => ask([{ action: 'type', ref, text }, ...(enter ? [{ action: 'press', ref, key: 'Enter' }] : [])])}>Type it</button>
        </div>
      )}
    </fieldset>
  );
}

export function PagePreview({ reading, lang }: { reading: Polled<PreviewAnswer>; lang: string }) {
  const answer = reading.value;
  const answering = answers(reading);
  const [picked, setPicked] = useState('');
  const [last, setLast] = useState<RememberedPage | null>(() => remembered().page);
  const [asked, setAsked] = useState<number | null>(() => remembered().asked);
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const [reads, setReads] = useState(false);
  const [address, setAddress] = useState('');
  const pages = answer?.pages ?? [];
  const page = pages.find((row) => row.id === picked) ?? pages[0] ?? null;
  const picture = usePicture(page, answering, reading.checkedAt);
  const gone = answering && !page && last ? last : null;
  const restarted = !!gone?.hubRun && !!answer && gone.hubRun !== answer.hubRun;
  const closed = !!gone && !restarted;
  // After a restart the last picture stays, said to be old. One that the hub itself has dropped is dropped here too.
  useEffect(() => { if (closed) picture.drop(); }, [closed]);  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!page || !answer) return;
    const next = { id: page.id, hubRun: answer.hubRun, title: page.title, address: page.address, addressCut: page.addressCut };
    setLast(next);
    remember({ page: next });
  }, [page?.id, page?.address, page?.title, answer?.hubRun]);  // eslint-disable-line react-hooks/exhaustive-deps

  const keepAsked = (task: number | null) => { setAsked(task); remember({ asked: task }); };
  const send = async (request: Promise<Asked>) => {
    setBusy(true);
    setProblem('');
    const result = await request;
    setBusy(false);
    if ('task' in result) keepAsked(result.task);
    else { setProblem(reasonText(result.reason, result.detail)); void reading.refresh(); }
  };
  const open = (typed: string) => {
    const target = addressToOpen(typed, answer?.sites ?? []);
    if (target === 'unreadable') return setProblem('This is not an address of a web page.');
    if (target === 'not-listed') return setProblem('Nerva may not open this site. The sites it may open are named below.');
    if (page?.open && page.kind === 'session') {
      if (page.open.hosts.includes(target.host)) return void send(askOnPage(page, [{ action: 'navigate', url: target.url }]));
      return setProblem('A page of another site needs a fresh browser. Close this page first.');
    }
    return void send(askToOpen(target.url));
  };
  const act = async (change: () => Promise<unknown>) => {
    setBusy(true);
    setProblem('');
    try { await change(); } catch (error) { setProblem(messageOf(error)); }
    await reading.refresh();
    setBusy(false);
  };
  const refusal = (status: number, body: unknown) => status < 500 && isRecord(body) && typeof body.reason === 'string';
  const putAway = () => {
    picture.drop();
    setLast(null);
    setReads(false);
    remember({ page: null });
  };
  const dismiss = () => {
    if (!page) return;
    void act(async () => {
      if (page.open) await apiPost(`/api/browser/sessions/${page.id}/close`, {}, { admin: true, accept: refusal });
      else await apiDelete(`/api/browser/preview/${page.id}`, { admin: true });
      putAway();
    });
  };

  if (reading.state === 'refused') return <p className="n-preview__note" role="status">Only the owner sees what the browser shows. Sign in as the owner first.</p>;
  if (!answer && !answering && reading.reason === 'checking') return <p className="n-preview__note" role="status">Asking the hub…</p>;

  const shown = page ?? gone;
  const old = !answering || !page || !!page.ended;
  const waiting = busy || asked !== null;
  return (
    <div className="n-preview__page" data-preview-state={!answering ? 'hub-silent' : page ? (page.ended ? 'ended' : 'open') : gone ? 'gone' : 'empty'}>
      {!answering && <p role="status" className="n-preview__note n-preview__note--warn">Nerva does not answer. The preview asks again by itself. {last || page ? 'This is what it showed last.' : ''}</p>}
      {gone && (
        <div role="status" className="n-preview__note n-preview__note--warn">
          <p>{restarted
            ? 'Nerva was started again, and the page it had open was closed with it.'
            : 'This page is closed, and its picture is no longer kept.'}</p>
          {gone.address && (
            <button type="button" className="n-btn n-btn--sm" disabled={waiting || !answer?.available} onClick={() => open(gone.address)}>Ask to open it again</button>
          )}{' '}
          <button type="button" className="n-btn n-btn--sm n-btn--quiet" onClick={putAway}>All right</button>
          {gone.address && gone.addressCut && <p>What followed the “?” in its address is not kept, so the page may look different.</p>}
        </div>
      )}
      {page?.ended && <p role="status" className="n-preview__note">{ENDED[page.ended]?.text ?? page.ended}</p>}
      {pages.length > 1 && (
        <p className="n-preview__row">
          <label htmlFor="preview-page">Page</label>
          <select id="preview-page" className="n-field" value={page?.id ?? ''} onChange={(event) => setPicked(event.target.value)}>
            {pages.map((row) => <option key={row.id} value={row.id}>{row.title || row.address || row.id}{row.ended ? ' (closed)' : ''}</option>)}
          </select>
        </p>
      )}
      {shown && (
        <header className="n-preview__head">
          <h3 className="n-preview__title">{shown.title || 'A page without a title'}</h3>
          <p className="n-preview__address">{shown.address || 'No address'}{shown.addressCut ? '?…' : ''}</p>
        </header>
      )}
      {picture.url && (
        <figure className="n-preview__picture" data-old={old || !picture.current ? '' : undefined}>
          <img src={picture.url} alt={`The visible part of “${shown?.title || shown?.address || ''}”`} />
          {page && <figcaption>
            After the last approved step, {showTime(page.takenAt, lang)}. Opened by {page.agent}.
            {page.open && page.open.generation !== page.seenGeneration && <> It may have changed since; read it again.</>}
          </figcaption>}
        </figure>
      )}
      {page && picture.failed && !picture.current && <p role="status" className="n-preview__note n-preview__note--warn">The picture could not be loaded. It is asked for again.</p>}
      {page && !page.picture && <p className="n-preview__note">There is no picture of this page.</p>}

      {problem && <p role="alert" className="n-preview__note n-preview__note--warn">{problem}</p>}
      {asked !== null && <AskedCard key={asked} task={asked} lang={lang} onDismiss={() => keepAsked(null)}
        onDone={() => { keepAsked(null); setPicked(''); void reading.refresh(); }} />}

      {page && (
        <div className="n-preview__row">
          <button type="button" className="n-btn n-btn--sm" aria-expanded={reads} onClick={() => setReads((on) => !on)}>{reads ? 'Hide the words' : 'Read the words'}</button>
          {page.open && <button type="button" className="n-btn n-btn--sm" disabled={busy || page.open.active} onClick={() => act(() => apiPost(
            `/api/browser/sessions/${page.id}/handoff`, { paused: !page.open!.paused, expected_generation: page.open!.generation }, { admin: true }))}>
            {page.open.paused ? 'Go on with the page' : 'Pause the page'}</button>}
          {page.kind === 'session' || page.ended
            ? <button type="button" className="n-btn n-btn--sm" disabled={busy} onClick={dismiss}>{page.open ? 'Close the page' : 'Forget the picture'}</button> : null}
        </div>
      )}
      {page?.open?.paused && <p role="status" className="n-preview__note">Paused. Nothing is done on this page until you go on.</p>}
      {page && reads && <PageWords page={page} />}
      {page?.open?.dialog && <PageQuestion dialog={page.open.dialog} disabled={waiting || page.open.active} onAnswer={(step) => void send(askOnPage(page, [step]))} />}
      {page?.open && page.kind === 'session' && <UsePage page={page} busy={waiting} ask={(steps) => void send(askOnPage(page, steps))} />}

      {answer && !answer.available ? <p className="n-preview__note">{UNAVAILABLE[answer.reason]?.text ?? 'No page can be opened on this hub now.'}</p> : answer && (
        <form className="n-preview__open" onSubmit={(event) => { event.preventDefault(); open(address); }}>
          <label htmlFor="preview-address">Open a page</label>
          <div className="n-preview__row">
            <input id="preview-address" className="n-field" value={address} maxLength={2_000} inputMode="url" autoComplete="off" spellCheck={false}
              placeholder="example.com/page" onChange={(event) => setAddress(event.target.value)} />
            <button type="submit" className="n-btn n-btn--sm" disabled={waiting || !answering || !address.trim()}>Ask to open</button>
          </div>
          <p className="n-preview__hint">In a fresh browser without your accounts, after your approval. Sites it may open: <span className="n-preview__sites">{answer.sites.join(', ')}</span></p>
        </form>
      )}
    </div>
  );
}
