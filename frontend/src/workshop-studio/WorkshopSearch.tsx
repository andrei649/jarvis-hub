import React, { useEffect, useRef, useState } from 'react';
import { apiGet } from '../api/client';
import { onOwnerSession } from '../api/owner-session';
import { historyOwnerKey, searchHistory, sourcePagePath, type Hit as ChatHit, type HistoryPage } from '../chat-history-search';
import './WorkshopSearch.css';
import { defineStrings } from '../frame/strings';

type WorkshopHit = { kind: 'project' | 'source' | 'artifact'; board_id: string; card_id?: string;
  source_id?: string; version?: number; title: string; snippet: string };
const validWorkshopHit = (hit: any): hit is WorkshopHit => hit && ['project', 'source', 'artifact'].includes(hit.kind)
  && typeof hit.board_id === 'string' && hit.board_id.length <= 64 && typeof hit.title === 'string' && hit.title.length <= 140
  && typeof hit.snippet === 'string' && hit.snippet.length <= 180;

const copy = defineStrings({
  en: { heading: 'Find saved work', query: 'Search projects, sources, artifacts and chats', search: 'Search',
    workshop: 'Workshop results', chats: 'Chat results', empty: 'No matching saved work.', open: 'Open exact result',
    board: 'Open board', version: 'Version', sources: 'Sources', linked: 'Linked cards', usedBy: 'Used by',
    unavailable: 'Search is unavailable.', chatUnavailable: 'Chat search needs owner access.',
    chatFailed: 'Chat search is unavailable. Try again.',
    changed: 'This result changed. Search again.', detached: 'Source detached',
    limited: 'Results are limited. Narrow the search for more.',
    chatPage: 'Chat page', previousChatPage: 'Previous chat page', nextChatPage: 'Next chat page',
    searchChanged: 'Chat search changed. Search again.',
  },
  ro: { heading: 'Găsește lucrări salvate', query: 'Caută proiecte, surse, artefacte și conversații', search: 'Caută',
    workshop: 'Rezultate din atelier', chats: 'Rezultate din conversații', empty: 'Nicio lucrare salvată nu corespunde.', open: 'Deschide rezultatul exact',
    board: 'Deschide planșa', version: 'Versiune', sources: 'Surse', linked: 'Carduri legate', usedBy: 'Folosită de',
    unavailable: 'Căutarea nu este disponibilă.', chatUnavailable: 'Căutarea conversațiilor cere acces de proprietar.',
    chatFailed: 'Căutarea conversațiilor nu este disponibilă. Încearcă din nou.',
    changed: 'Acest rezultat s-a schimbat. Caută din nou.', detached: 'Sursa este detașată',
    limited: 'Rezultatele sunt limitate. Restrânge căutarea.',
    chatPage: 'Pagina conversațiilor', previousChatPage: 'Pagina anterioară din conversații',
    nextChatPage: 'Pagina următoare din conversații', searchChanged: 'Căutarea conversațiilor s-a schimbat. Caută din nou.',
  },
});

export function WorkshopSearch({ lang, onOpenBoard }: { lang: string; onOpenBoard?: (boardId: string) => void }) {
  const s = lang === 'ro' ? copy.ro : copy.en;
  const generation = useRef(0);
  const [query, setQuery] = useState('');
  const [hits, setHits] = useState<WorkshopHit[]>([]);
  const [chatPages, setChatPages] = useState<HistoryPage[]>([]);
  const [chatPage, setChatPage] = useState(0);
  const resultStart = useRef<HTMLHeadingElement>(null);
  useEffect(() => { resultStart.current?.focus(); }, [chatPage]);
  const currentChatPage = chatPages[chatPage] || null;
  const chatHits = currentChatPage?.hits || [];
  const [item, setItem] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [chatError, setChatError] = useState('');
  const [searched, setSearched] = useState(false);
  const [workshopLimited, setWorkshopLimited] = useState(false);

  useEffect(() => onOwnerSession(() => {
    ++generation.current; setChatPages([]); setChatPage(0); setItem(null); setChatError(''); setBusy(false);
  }), []);

  const search = async (event: React.FormEvent) => {
    event.preventDefault();
    const term = query.trim();
    if (!term || busy) return;
    const seq = ++generation.current;
    const owner = historyOwnerKey();
    setBusy(true); setItem(null); setError(''); setChatError(''); setSearched(false);
    setChatPages([]); setChatPage(0); setHits([]); setWorkshopLimited(false);
    const [workshop, chats] = await Promise.allSettled([
      apiGet<{ ok: boolean; hits: WorkshopHit[]; truncated: boolean }>(`/api/workshop/search?query=${encodeURIComponent(term)}&limit=20`, { timeoutMs: 12000 }),
      searchHistory(term, undefined, 12000),
    ]);
    if (seq !== generation.current) return;
    if (workshop.status === 'fulfilled' && Array.isArray(workshop.value.hits)
      && workshop.value.hits.length <= 20 && workshop.value.hits.every(validWorkshopHit)) {
      setHits(workshop.value.hits); setWorkshopLimited(workshop.value.truncated);
    } else { setHits([]); setError(s.unavailable); }
    if (owner === historyOwnerKey() && chats.status === 'fulfilled') {
      setChatPages([chats.value]);
    } else { setChatPages([]); setChatError(chats.status === 'rejected' && chats.reason?.status === 409
      ? s.searchChanged : chats.status === 'rejected' && [401, 403].includes(chats.reason?.status)
        ? s.chatUnavailable : s.chatFailed); }
    setSearched(true); setBusy(false);
  };

  const nextChat = async () => {
    if (busy || !currentChatPage) return;
    setItem(null); setChatError('');
    if (chatPages[chatPage + 1]) { setChatPage(chatPage + 1); return; }
    const cursor = currentChatPage.next_cursor;
    if (!cursor) return;
    const seq = ++generation.current;
    const owner = historyOwnerKey();
    setBusy(true);
    try {
      const data = await searchHistory(query.trim(), cursor, 12000);
      if (seq !== generation.current || owner !== historyOwnerKey()) return;
      setChatPages(value => [...value, data]);
      setChatPage(value => value + 1);
    } catch (error: any) { if (seq === generation.current && owner === historyOwnerKey()) {
      if (error?.status === 409) { setChatPages([]); setChatPage(0); setChatError(s.searchChanged); }
      else if ([401, 403].includes(error?.status)) { setChatPages([]); setChatPage(0); setChatError(s.chatUnavailable); }
      else setChatError(s.chatFailed);
    } }
    finally { if (seq === generation.current) setBusy(false); }
  };

  const inspect = async (hit: WorkshopHit) => {
    const seq = ++generation.current;
    setBusy(true); setError(''); setItem(null);
    const params = new URLSearchParams({ board_id: hit.board_id });
    if (hit.card_id) params.set('card_id', hit.card_id);
    if (hit.version) params.set('version', String(hit.version));
    if (hit.source_id) params.set('source_id', hit.source_id);
    try {
      const result = await apiGet<{ ok: boolean; item: any }>(`/api/workshop/inspect?${params}`, { timeoutMs: 12000 });
      if (seq === generation.current) setItem(result.item);
    } catch { if (seq === generation.current) setError(s.changed); }
    finally { if (seq === generation.current) setBusy(false); }
  };

  const inspectChat = async (hit: ChatHit) => {
    const seq = ++generation.current;
    const owner = historyOwnerKey();
    setBusy(true); setError(''); setItem(null);
    try {
      const transcript: any = await apiGet(sourcePagePath(hit.session_id, hit.turn),
        { admin: true, timeoutMs: 12000 });
      const turn = Array.isArray(transcript?.turns) && transcript.turns.length <= 100
        ? transcript.turns.find((row: any) => row.turn === hit.turn) : null;
      const snippet = hit.snippet.replace(/^…/, '').replace(/…$/, '');
      if (owner !== historyOwnerKey() || transcript?.session_id !== hit.session_id || transcript?.redacted !== true
        || transcript?.scope !== 'retained_current_history' || !turn || turn.role !== hit.role
        || turn.timestamp !== hit.timestamp || turn.agent_id !== hit.agent_id
        || !snippet || typeof turn.content !== 'string' || turn.content.length > 2 * 1024 * 1024
        || !turn.content.includes(snippet)) throw new Error('changed');
      if (seq === generation.current) setItem({ kind: 'chat', session_id: hit.session_id, turn: hit.turn,
        role: hit.role, content: turn.content });
    } catch (error: any) {
      if (seq !== generation.current) return;
      if ([401, 403].includes(error?.status)) {
        setChatPages([]); setChatPage(0); setChatError(s.chatUnavailable);
      } else setError(s.changed);
    }
    finally { if (seq === generation.current) setBusy(false); }
  };

  return <section className="n-ws-search" aria-label={s.heading}>
    <h3>{s.heading}</h3>
    <form onSubmit={search}>
      <label>{s.query}{' '}<input className="n-field" type="search" maxLength={120} value={query}
        onChange={(event) => { ++generation.current; setQuery(event.target.value); setItem(null); setSearched(false);
          setHits([]); setChatPages([]); setChatPage(0); setError(''); setChatError(''); setBusy(false); }} /></label>
      <button type="submit" className="n-btn" disabled={busy || !query.trim()}>{s.search}</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {chatError && <p role="status">{chatError}</p>}
    {searched && (workshopLimited || currentChatPage?.incomplete)
      && <p role="status">{s.limited}</p>}
    {searched && !error && !chatError && !hits.length && !chatHits.length && !currentChatPage?.next_cursor && <p>{s.empty}</p>}
    {hits.length > 0 && <div><h4>{s.workshop}</h4><ol>{hits.map((hit) =>
      <li key={`${hit.kind}:${hit.board_id}:${hit.card_id || hit.source_id || ''}:${hit.version || ''}`}>
        <strong>{hit.title}</strong> · {hit.kind} {hit.version ? `v${hit.version}` : ''} · {hit.board_id}
        <p>{hit.snippet}</p><button type="button" className="n-btn" disabled={busy} onClick={() => void inspect(hit)}>{s.open}</button>
      </li>)}</ol></div>}
    {currentChatPage && <div><h4 ref={resultStart} tabIndex={-1}>{s.chats}</h4><ol>{chatHits.map((hit) =>
      <li key={`${hit.session_id}:${hit.turn}`}><strong>{hit.session_id} · {hit.turn + 1}</strong>
        <p>{hit.snippet}</p><button type="button" className="n-btn" disabled={busy} onClick={() => void inspectChat(hit)}>{s.open}</button>
      </li>)}</ol>
      {(chatPage > 0 || currentChatPage.next_cursor)
        && <nav aria-label={s.chats}><span role="status">{s.chatPage} {chatPage + 1}</span>{' '}
          {chatPage > 0 && <button type="button" className="n-btn" disabled={busy} onClick={() => {
            setChatPage(chatPage - 1); setItem(null); setChatError('');
          }}>{s.previousChatPage}</button>}{' '}
          {currentChatPage.next_cursor
            && <button type="button" className="n-btn" disabled={busy} onClick={() => void nextChat()}>{s.nextChatPage}</button>}
        </nav>}
    </div>}
    {item && <section aria-label={s.open}>
      <h4>{item.title || item.source?.label || item.session_id} {item.version ? `v${item.version}` : ''}</h4>
      {item.kind === 'artifact' && <>
        <label>{s.version}{' '}<select className="n-field" value={item.version} onChange={(event) => void inspect({
          kind: 'artifact', board_id: item.board_id, card_id: item.card_id, version: Number(event.target.value), title: item.title, snippet: '',
        })}>{item.versions.map((version: number) => <option key={version} value={version}>v{version}</option>)}</select></label>
        <pre>{item.content}</pre>
        <h5>{s.sources}</h5><ul>{item.dependencies.sources.map((source: any) => <li key={source.source_id}>
          {source.label} · {source.status === 'detached' ? s.detached : source.status} · L{source.start_line}–L{source.end_line}
          {source.status !== 'detached' && <button type="button" className="n-btn" onClick={() => void inspect({
            kind: 'source', board_id: item.board_id, source_id: source.source_id, title: source.label, snippet: '',
          })}>{s.open}</button>}
        </li>)}</ul>
        <h5>{s.linked}</h5><ul>{item.dependencies.cards.map((link: any) => <li key={link.card_id}>
          <button type="button" className="n-btn" onClick={() => void inspect({
            kind: 'artifact', board_id: item.board_id, card_id: link.card_id, title: link.title, snippet: '',
          })}>{link.title}</button> · {link.relationship}
        </li>)}</ul>
      </>}
      {item.kind === 'source' && <><pre>{item.source.excerpt || ''}</pre><h5>{s.usedBy}</h5><ul>{item.used_by.map((link: any) =>
        <li key={`${link.card_id}:${link.version}`}><button type="button" className="n-btn" onClick={() => void inspect({
          kind: 'artifact', board_id: item.board_id, card_id: link.card_id, version: link.version, title: link.title, snippet: '',
        })}>{link.title} v{link.version}</button></li>)}</ul></>}
      {item.kind === 'project' && <><p>{item.goal}</p><ul>{item.artifacts.map((card: any) =>
        <li key={card.card_id}><button type="button" className="n-btn" onClick={() => void inspect({
          kind: 'artifact', board_id: item.board_id, card_id: card.card_id, version: card.latest_version, title: card.title, snippet: '',
        })}>{card.title} v{card.latest_version}</button></li>)}</ul></>}
      {item.kind === 'chat' && <pre>{item.content}</pre>}
      {item.board_id && onOpenBoard && <button type="button" className="n-btn" onClick={() => onOpenBoard(item.board_id)}>{s.board}</button>}
    </section>}
  </section>;
}
