import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { onOwnerSession } from './api/owner-session';
import { historyOwnerKey } from './chat-history-search';
import { isLocalOnlyAgent } from './signals/agents-policy';
import { getWorkshopBoard } from './workshop-studio/api';
import { workshopCardHref, type WorkshopCardRef } from './workshop-card-ref';

async function readCard(ref: WorkshopCardRef) {
  const { board } = await getWorkshopBoard(ref.boardId);
  const card = board.cards.find(item => item.id === ref.cardId);
  const latest = card?.versions[card.versions.length - 1];
  if (board.id !== ref.boardId || !card || latest?.version !== ref.version || !latest.content.trim()) {
    throw new Error('Workshop revision unavailable');
  }
  return { board: board.title, name: 'Workshop · ' + Array.from(card.title).slice(0, 160).join('') + ' · v' + latest.version,
    text: latest.content.replace(/\r\n?/g, '\n') };
}

export function WorkshopReturn({ source, ro }: { source: WorkshopCardRef; ro: boolean }) {
  return <a href={workshopCardHref(source)} target="_blank" rel="noopener">
    {ro ? 'Înapoi în Workshop' : 'Back to Workshop'}
  </a>;
}

export function useWorkshopCard(source: WorkshopCardRef | null | undefined, agent: string, session: string,
  ro: boolean, dismiss?: () => void) {
  const [card, setCard] = useState<Awaited<ReturnType<typeof readCard>> | null>(null);
  const [excerpt, setExcerpt] = useState('');
  const [consent, setConsent] = useState(false);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(false);
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const sending = useRef(false);
  const owner = source ? historyOwnerKey() : '';
  const cloud = !isLocalOnlyAgent(agent);

  useLayoutEffect(() => {
    const id = ++generation.current;
    setCard(null); setExcerpt(''); setConsent(false); setFailed(false); setRetry(false);
    sending.current = false; setBusy(false);
    if (!source) return;
    void readCard(source).then(value => {
      if (generation.current !== id || owner !== historyOwnerKey()) return;
      setCard(value);
      if (source.focusNode) {
        const header = `[Diagram node: ${source.focusNode.label} (${source.focusNode.nodeId})]`;
        const citeLines = (source.citations || []).map(
          c => `[Source ${c.label} L${c.start_line}–L${c.end_line}]: ${c.quote.trim()}`,
        );
        const focused = [header, ...citeLines, '', value.text].join('\n').slice(0, 60000);
        setExcerpt(focused);
      } else {
        setExcerpt(value.text);
      }
    }).catch(() => { if (generation.current === id) setFailed(true); });
    return () => { generation.current++; };
  }, [source, agent, session, owner]);

  useEffect(() => {
    if (!source) return;
    return onOwnerSession(() => {
      if (owner !== historyOwnerKey()) { generation.current++; dismiss?.(); }
    });
  }, [source, owner, dismiss]);

  const bytes = new TextEncoder().encode(excerpt).byteLength;
  const blocked = busy || !card || !excerpt.trim() || bytes > 64000 || (cloud && !consent);
  function select(text: string) {
    if (sending.current || text === excerpt) return;
    setExcerpt(text); setConsent(false); setRetry(false);
  }

  async function send(submit: (passage: { name: string; text: string }, allowCloud: boolean) => Promise<boolean>) {
    if (!source || !card || blocked || sending.current || owner !== historyOwnerKey()) return false;
    const id = generation.current;
    sending.current = true; setBusy(true); setRetry(false);
    try {
      const fresh = await readCard(source).catch(() => null);
      if (id !== generation.current || owner !== historyOwnerKey()) return false;
      if (!fresh || fresh.name !== card.name || fresh.text !== card.text || fresh.board !== card.board) {
        setCard(null); setExcerpt(''); setConsent(false); setFailed(true);
        return false;
      }
      const accepted = await submit({ name: card.name, text: excerpt }, cloud && consent).catch(() => false);
      if (id !== generation.current || owner !== historyOwnerKey()) return false;
      if (accepted) dismiss?.();
      else setRetry(true);
      return accepted;
    } finally {
      if (id === generation.current) { sending.current = false; setBusy(false); }
    }
  }

  const panel = source && <section className="n-composer__staged" data-staged="workshop"
    aria-label={ro ? 'Card din Workshop' : 'Workshop card'} style={{ maxHeight: '36vh', overflow: 'auto' }}>
    <div><WorkshopReturn source={source} ro={ro}/> · <button type="button" className="tool-btn" disabled={busy}
      onClick={dismiss}>{ro ? 'Detașează' : 'Remove card'}</button></div>
    {failed ? <p role="alert">{ro ? 'Cardul nu mai este disponibil sau s-a schimbat. Redeschide-l în Workshop.' :
      'The card is unavailable or has changed. Open it again in Workshop.'}</p> :
      !card ? <p role="status">{ro ? 'Deschid cardul…' : 'Opening card…'}</p> : <>
      <strong>{card.board} / {card.name}</strong>
      <p>{ro ? 'Selectează un pasaj sau păstrează tot textul. Următorul mesaj va include atașamentul pentru ' :
        'Highlight a passage or keep the full text. Your next message will include the attachment for '}{agent}.</p>
      <textarea readOnly rows={5} style={{ width: '100%', boxSizing: 'border-box' }}
        aria-label={ro ? 'Textul cardului din Workshop' : 'Workshop card text'} value={card.text}
        onSelect={event => {
          const { selectionStart, selectionEnd } = event.currentTarget;
          if (selectionEnd > selectionStart) select(card.text.slice(selectionStart, selectionEnd));
        }}/>
      {excerpt !== card.text && <>
        <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{excerpt}</pre>
        <button type="button" className="tool-btn" disabled={busy} onClick={() => select(card.text)}>
          {ro ? 'Folosește tot cardul' : 'Use full card'}
        </button>
      </>}
      <small>{bytes.toLocaleString()} / 64,000 B</small>
      {(!excerpt.trim() || bytes > 64000) && <p role="alert">{ro ? 'Alege un pasaj de cel mult 64 KB.' : 'Choose a passage up to 64 KB.'}</p>}
      {cloud && <label className="board-cloud-consent">
        <input type="checkbox" checked={consent} disabled={busy} onChange={e => setConsent(e.target.checked)}/>
        {ro ? 'Permit trimiterea acestui pasaj către furnizorul cloud al agentului.' :
          'Allow this passage to reach the agent’s cloud provider.'}
      </label>}
      {busy && <p role="status">{ro ? 'Verific și trimit pasajul…' : 'Checking and sending the passage…'}</p>}
      {retry && <p role="alert">{ro ? 'Trimiterea nu a fost confirmată. Verifică mesajul și reîncearcă.' :
        'Send was not confirmed. Check the message and try again.'}</p>}
    </>}
  </section>;
  return { panel, blocked, send };
}
