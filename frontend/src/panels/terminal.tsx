/* The terminals of the owner (H138, H185). A terminal is kept by the hub: a folder, a size and what was shown. This
   page draws one of them, and finds it again after another page, a reload or a lost connection.

   Each line is one program and waits for a yes, which is given here or in Approvals. What is typed while a program
   runs goes to it only when its card said so.

   GET, POST /api/terminal/sessions · POST …/{id}/lines · POST …/{id}/stop · DELETE …/{id}?running=
   WS …/{id}/ws?since= with a ticket of POST /api/terminal/ticket (agents/core/routers/terminal.py has its frames) */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { apiDelete, apiGet, apiPost } from '../api/client';
import { decide } from '../api/decisions';
import { openOwnerSocket } from '../api/owner-socket';
import { showTime } from '../clock';
import { defineStrings, fmt, pick } from '../frame/strings';
import { Card, State, Tag, inpS, mono, note as noteS, refusalReason } from '../panel-kit';
import { useRomanian } from './memory-removal';
import { answerTerminalAsks } from './terminal-requests';
import { MAX_ROWS, Screen, pieces, type Row, type Style } from './terminal-screen';

const LIST = '/api/terminal/sessions';
const KEPT = 'hud.terminals';
const AGAIN_MS = [500, 1_000, 2_000, 5_000, 10_000];
const HISTORY = 100;
const KEYS: Record<string, string> = {
  ArrowUp: '\x1b[A', ArrowDown: '\x1b[B', ArrowRight: '\x1b[C', ArrowLeft: '\x1b[D', Tab: '\t', Escape: '\x1b', Backspace: '\x7f',
};

type Line = {
  task_id: number | null; process_id: string | null; cwd: string; minutes: number; risk: string | null; ends_at: number | null;
  command: string; hidden: boolean; typed_input: boolean; approved?: boolean;
};
export type Terminal = {
  id: string; state: 'idle' | 'waiting' | 'running'; cwd: string; cols: number; rows: number; line: Line | null; real: boolean; echo: boolean;
};
type Listed = { sessions: Terminal[]; available: boolean; why: string; folders: string[]; most_at_once: number };
type Link = 'joining' | 'open' | 'lost' | 'taken' | 'refused' | 'ended';

export const TERMINAL_STRINGS = defineStrings({
  en: {
    title: 'TERMINAL', sub: 'every line waits for your yes; only what you approve runs', rail: 'Terminals', create: 'New terminal', folder: 'Folder',
    empty: 'No terminal is open. Open one, type a command, and approve it here. It stays open while you use other pages, and after a reload.',
    off: 'No terminal can be opened: {why}', close: 'Close {name}', closeShort: 'Close', output: 'What {name} shows', idle: 'ready', waiting: 'waits for you',
    running: 'running', line: 'Command', submit: 'Ask to run', typing: 'Let me type into it while it runs', minutes: 'Ends after (minutes)',
    card: 'Run this program?', cardIn: 'In {folder}, for at most {minutes} minutes.', cardTyping: 'You can type into it while it runs. What you type goes to the program and is not asked about again. A program that runs commands, such as an interpreter or an editor, runs what you type.',
    cardNoTyping: 'Nothing can be typed into it.', cardHidden: 'A part is hidden here because it looks like a key. What runs is the line as you typed it.',
    held: 'You approved it. It starts now, or once the agents are no longer stopped.', yes: 'Run it', no: 'Do not run it', demo: 'This is the demo: nothing is sent.', noAnswer: 'The hub gave no reason.',
    type: 'Type into the program', typeHidden: 'Type into the program (it does not show what you type)', send: 'Send', interrupt: 'Ctrl+C', end: 'End of input', stop: 'Stop',
    noTyping: 'You did not allow typing into this program.', untilThen: 'Ends at {time} at the latest.', plain: 'This computer gave the program no terminal: it has no size and Ctrl+C stops it.',
    whole: 'This program draws on the whole screen. It may look wrong here.', missed: 'Older output is not kept.',
    joining: 'Connecting…', lost: 'The connection is lost. The terminal goes on in the hub, and this page tries again.', taken: 'Another window shows this terminal now.', take: 'Use it here',
    refused: 'The hub did not let this page in. Sign in as the owner and try again.', again: 'Try again', ended: 'This terminal is closed. The hub was started again, nobody looked at it for half an hour, or it was closed elsewhere.', forget: 'Remove',
    leaving: '{command} still runs.', stopIt: 'Stop it and close', leaveIt: 'Leave it running and close', stay: 'Keep the terminal', left: 'The program goes on. You find it in Background programs.',
  },
  ro: {
    title: 'TERMINAL', sub: 'fiecare linie așteaptă acordul tău; rulează doar ce aprobi', rail: 'Terminale', create: 'Terminal nou', folder: 'Dosar',
    empty: 'Niciun terminal deschis. Deschide unul, scrie o comandă și aprob-o aici. Rămâne deschis cât folosești alte pagini și după o reîncărcare.',
    off: 'Nu se poate deschide niciun terminal: {why}', close: 'Închide {name}', closeShort: 'Închide', output: 'Ce arată {name}', idle: 'pregătit', waiting: 'te așteaptă',
    running: 'rulează', line: 'Comandă', submit: 'Cere rularea', typing: 'Lasă-mă să scriu în el cât rulează', minutes: 'Se oprește după (minute)',
    card: 'Rulezi acest program?', cardIn: 'În {folder}, cel mult {minutes} minute.', cardTyping: 'Poți scrie în el cât rulează. Ce scrii ajunge la program și nu se mai cere acordul. Un program care rulează comenzi, cum e un interpretor sau un editor, rulează ce scrii.',
    cardNoTyping: 'Nu se poate scrie nimic în el.', cardHidden: 'O parte e ascunsă aici fiindcă seamănă cu o cheie. Rulează linia așa cum ai scris-o.',
    held: 'L-ai aprobat. Pornește acum sau după ce agenții nu mai sunt opriți.', yes: 'Rulează-l', no: 'Nu-l rula', demo: 'Acesta e modul demo: nu se trimite nimic.', noAnswer: 'Hub-ul nu a dat un motiv.',
    type: 'Scrie în program', typeHidden: 'Scrie în program (nu arată ce scrii)', send: 'Trimite', interrupt: 'Ctrl+C', end: 'Sfârșitul intrării', stop: 'Oprește',
    noTyping: 'Nu ai permis scrierea în acest program.', untilThen: 'Se oprește cel târziu la {time}.', plain: 'Acest calculator nu i-a dat programului un terminal: nu are mărime, iar Ctrl+C îl oprește.',
    whole: 'Acest program desenează pe tot ecranul. Aici poate arăta greșit.', missed: 'Ce a scris mai demult nu se păstrează.',
    joining: 'Se conectează…', lost: 'Conexiunea s-a pierdut. Terminalul merge mai departe în hub, iar pagina încearcă din nou.', taken: 'Altă fereastră arată acum acest terminal.', take: 'Folosește-l aici',
    refused: 'Hub-ul nu a lăsat pagina să intre. Autentifică-te ca proprietar și încearcă din nou.', again: 'Încearcă din nou', ended: 'Acest terminal s-a închis. Hub-ul a fost repornit, nu s-a uitat nimeni la el o jumătate de oră sau a fost închis din altă parte.', forget: 'Elimină',
    leaving: '{command} încă rulează.', stopIt: 'Oprește-l și închide', leaveIt: 'Lasă-l să ruleze și închide', stay: 'Păstrează terminalul', left: 'Programul merge mai departe. Îl găsești în Programe în fundal.',
  },
});
type Words = (typeof TERMINAL_STRINGS)['en'];

/** The hub's sentence for a refusal, before its one word for it. */
const why = (error: any): string => (typeof error?.body?.detail === 'string' && error.body.detail) || refusalReason(error);
/** A write whose refusal is said here, beside the line it is about, and not once more at the top of the page. */
async function ask<T>(path: string, body: object): Promise<T> {
  const reply = await apiPost<any>(path, body, { admin: true, accept: (_status, no: any) => typeof no?.detail === 'string' && typeof no?.reason === 'string' });
  if (reply?.ok === false) throw Object.assign(new Error(reply.detail), { body: reply });
  return reply as T;
}
const folderName = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() || path;

/* What this page has read of each terminal, kept while another page is shown, and the lines typed in it. A reload
   starts from nothing and reads what the hub still has. */
type Shown = { screen: Screen; since: number; missed: boolean; lines: string[] };
const shown = new Map<string, Shown>();
const shownOf = (id: string): Shown => {
  let had = shown.get(id);
  if (!had) shown.set(id, had = { screen: new Screen(), since: 0, missed: false, lines: [] });
  return had;
};

type Remembered = { active: string; open: { id: string; name: string }[] };
function remembered(): Remembered {
  try {
    const kept = JSON.parse(localStorage.getItem(KEPT) || '{}');
    return { active: String(kept.active || ''), open: (Array.isArray(kept.open) ? kept.open : [])
      .filter((t: any) => typeof t?.id === 'string' && typeof t?.name === 'string').slice(0, 16) };
  } catch { return { active: '', open: [] }; }
}
function remember(kept: Remembered) { try { localStorage.setItem(KEPT, JSON.stringify(kept)); } catch { /* a convenience only */ } }

function look(st: Style | null): React.CSSProperties | undefined {
  if (!st) return undefined;
  const [fg, bg] = st.swap ? [st.bg ?? 'var(--void)', st.fg ?? 'var(--ink)'] : [st.fg, st.bg];
  return { color: fg, background: bg && !st.swap ? `color-mix(in oklab, ${bg} 30%, transparent)` : bg, fontWeight: st.bold ? 700 : undefined,
    fontStyle: st.italic ? 'italic' : undefined, opacity: st.dim ? 0.85 : undefined,
    textDecoration: [st.under && 'underline', st.strike && 'line-through'].filter(Boolean).join(' ') || undefined };
}
const ScreenLine = React.memo(function ScreenLine({ row }: { row: Row }) {
  return <div>{row.length ? pieces(row).map((p, i) => <span key={i} style={look(p.st)}>{p.text}</span>) : '\u00a0'}</div>;
});

const outputStyle: React.CSSProperties = { ...mono, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', height: 'clamp(180px, calc(100vh - 440px), 640px)', overflow: 'auto',
  background: 'var(--void)', color: 'var(--ink)', border: '1px solid var(--panel-line)', borderRadius: 'var(--radius)', padding: 8 };
const rowStyle: React.CSSProperties = { display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', margin: '6px 0' };

/** How many letters fit, from one that is measured. */
function sizeOf(box: HTMLElement, probe: HTMLElement): [number, number] | null {
  const letter = probe.getBoundingClientRect();
  if (!letter.width || !letter.height || !box.clientWidth) return null;
  return [Math.max(20, Math.floor((box.clientWidth - 16) / (letter.width / 10))), Math.max(5, Math.floor((box.clientHeight - 16) / letter.height))];
}

function TerminalView({ first, name, s, onState, onEnded }: {
  first: Terminal; name: string; s: Words; onState: (t: Terminal) => void; onEnded: () => void;
}) {
  const id = first.id;
  const kept = useMemo(() => shownOf(id), [id]);
  const [now, setNow] = useState<Terminal>(first);
  const [screen, setScreen] = useState<Screen>(kept.screen);
  const [link, setLink] = useState<Link>('joining');
  const [round, setRound] = useState(0);
  const [problem, setProblem] = useState('');
  const [text, setText] = useState('');
  const [typing, setTyping] = useState(false);
  const [minutes, setMinutes] = useState(60);
  const [busy, setBusy] = useState(false);
  const socket = useRef<WebSocket | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const probe = useRef<HTMLSpanElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const low = useRef(true);
  const back = useRef(0);
  const tries = useRef(0);
  const told = useRef({ onState, onEnded });
  told.current = { onState, onEnded };

  const send = useCallback((frame: object) => {
    if (socket.current?.readyState !== 1) return false;
    socket.current.send(JSON.stringify(frame));
    return true;
  }, []);
  const tellSize = useCallback(() => {
    const size = box.current && probe.current && sizeOf(box.current, probe.current);
    if (!size) return;
    kept.screen.height = size[1];
    send({ type: 'resize', cols: size[0], rows: size[1] });
  }, [kept, send]);

  useEffect(() => {
    let tail = '';
    let timer: ReturnType<typeof setTimeout> | undefined;
    let live = true;
    const draw = () => setScreen(tail ? kept.screen.copy().write(tail) : kept.screen.copy());
    const again = () => {
      if (!live) return;
      setLink('lost');
      timer = setTimeout(() => setRound((n) => n + 1), AGAIN_MS[Math.min(tries.current, AGAIN_MS.length - 1)]);
      tries.current += 1;
    };
    draw();
    const close = openOwnerSocket(`/api/terminal/sessions/${id}/ws`, '/api/terminal/ticket', `since=${kept.since}`, 'nerva-terminal', (ws) => {
      socket.current = ws;
      ws.onopen = () => { if (live) tellSize(); };
      ws.onmessage = (event) => {
        if (!live) return;
        let frame: any;
        try { frame = JSON.parse(event.data); } catch { return; }
        if (frame?.type === 'output' && typeof frame.text === 'string') {
          if (frame.missed > 0) kept.missed = true;
          kept.screen.write(frame.text);
          kept.since = frame.next;
          tail = '';
          draw();
        } else if (frame?.type === 'tail' && typeof frame.text === 'string') {
          tail = frame.text;
          draw();
        } else if (frame?.type === 'state') {
          tries.current = 0;
          setLink('open');
          setNow(frame);
          told.current.onState(frame);
        } else if (frame?.type === 'refused') setProblem(frame.detail);
      };
      ws.onclose = (event) => {
        if (!live) return;
        socket.current = null;
        if (event.code === 4404) { setLink('ended'); told.current.onEnded(); }
        else if (event.code === 4409) setLink('taken');
        else if (event.code === 1008) setLink('refused');
        else again();
      };
    }, again);
    return () => { live = false; clearTimeout(timer); socket.current = null; close(); };
  }, [id, kept, round, tellSize]);

  useEffect(() => {
    if (!box.current || typeof ResizeObserver === 'undefined') return undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const watch = new ResizeObserver(() => { clearTimeout(timer); timer = setTimeout(tellSize, 100); });
    watch.observe(box.current);
    return () => { clearTimeout(timer); watch.disconnect(); };
  }, [tellSize]);
  useLayoutEffect(() => { if (low.current && box.current) box.current.scrollTop = box.current.scrollHeight; }, [screen]);
  // The field a state offers takes the focus when the last one had it, so the keyboard stays in the terminal.
  const typable = now.state === 'running' && !!now.line?.typed_input;
  const hadFocus = useRef(false);
  useEffect(() => { setText(''); setProblem(''); if (hadFocus.current) field.current?.focus(); }, [now.state]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (now.state !== 'idle' || busy) return;
    setBusy(true);
    setProblem('');
    try {
      const next = await ask<Terminal>(`/api/terminal/sessions/${id}/lines`, { line: text, typed_input: typing, minutes });
      kept.lines = [...kept.lines.filter((line) => line !== text), text].slice(-HISTORY);
      back.current = 0;
      setNow(next);
      told.current.onState(next);
      setText('');
    } catch (error) { setProblem(why(error)); }
    setBusy(false);
  };
  const answer = async (yes: boolean) => {
    if (!now.line?.task_id) return;
    setBusy(true);
    setProblem('');
    const outcome = await decide(now.line.task_id, yes ? 'accept' : 'reject');
    if (!outcome.ok) setProblem(outcome.demo ? s.demo : outcome.reason ?? s.noAnswer);
    setBusy(false);
  };
  const type = (typed: string) => { setProblem(''); if (!send({ type: 'input', text: typed })) setProblem(s.lost); };
  const interrupt = () => { send({ type: 'interrupt' }); };
  const stop = async () => {
    setProblem('');
    try { await ask(`/api/terminal/sessions/${id}/stop`, {}); } catch (error) { setProblem(why(error)); }
  };
  const onKey = (event: React.KeyboardEvent<HTMLInputElement>) => {
    const plain = !event.metaKey && !event.altKey && !event.ctrlKey && !event.shiftKey;
    const input = event.currentTarget;
    if (event.ctrlKey && !event.shiftKey && event.key.toLowerCase() === 'c' && input.selectionStart === input.selectionEnd && now.state === 'running') {
      event.preventDefault();
      interrupt();
    } else if (now.state === 'idle' && plain && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
      event.preventDefault();
      back.current = Math.max(0, Math.min(kept.lines.length, back.current + (event.key === 'ArrowUp' ? 1 : -1)));
      setText(back.current ? kept.lines[kept.lines.length - back.current] : '');
    } else if (typable && event.ctrlKey && event.key.toLowerCase() === 'd' && !text) {
      event.preventDefault();
      type('\x04');
    } else if (typable && plain && !text && KEYS[event.key]) {
      event.preventDefault();                      // an empty field gives the keys of a menu to the program
      type(KEYS[event.key]);
    }
  };
  const focus = { onFocus: () => { hadFocus.current = true; }, onBlur: (e: React.FocusEvent) => { if (e.relatedTarget) hadFocus.current = false; } };

  if (link === 'ended') return <div role="status" style={{ ...noteS, color: 'var(--ink)' }}>{s.ended}</div>;
  const line = now.line;
  return <>
    {link !== 'open' && <div role="status" style={{ ...noteS, color: link === 'joining' ? 'var(--ink-2)' : 'var(--amber)', ...rowStyle }}>
      {link === 'joining' ? s.joining : link === 'lost' ? s.lost : link === 'taken' ? s.taken : s.refused}
      {(link === 'taken' || link === 'refused') && <button className="tool-btn" onClick={() => { setLink('joining'); setRound((n) => n + 1); }}>{link === 'taken' ? s.take : s.again}</button>}
    </div>}
    <div style={{ position: 'relative' }}>
      <span ref={probe} aria-hidden="true" style={{ ...mono, position: 'absolute', visibility: 'hidden', whiteSpace: 'pre' }}>0123456789</span>
      <div ref={box} role="log" aria-live="off" aria-label={fmt(s.output, { name })} tabIndex={0} style={outputStyle}
        onScroll={(e) => { const at = e.currentTarget; low.current = at.scrollHeight - at.scrollTop - at.clientHeight < 24; }}>
        {(kept.missed || screen.first > 0) && <div style={{ color: 'var(--ink-2)' }}>{s.missed}</div>}
        {screen.rows.slice(-MAX_ROWS).map((row, i) => <ScreenLine key={screen.first + i} row={row} />)}
      </div>
    </div>
    {screen.whole && <div style={{ ...noteS, color: 'var(--ink-2)' }}>{s.whole}</div>}
    {problem && <div role="alert" style={{ ...noteS, color: 'var(--red)' }}>{problem}</div>}
    {now.state === 'idle' && <form onSubmit={submit} style={rowStyle}>
      <span aria-hidden="true" style={mono}>{folderName(now.cwd)} $</span>
      <input ref={field} {...focus} aria-label={s.line} value={text} disabled={link !== 'open'} spellCheck={false} autoComplete="off" autoCapitalize="off"
        style={{ ...inpS, ...mono, flex: '1 1 240px' }} onChange={(e) => setText(e.target.value)} onKeyDown={onKey} />
      <button className="tool-btn" type="submit" disabled={busy || link !== 'open' || !text.trim()}>{s.submit}</button>
      <label style={{ ...noteS, display: 'flex', gap: 4, alignItems: 'center' }}><input type="checkbox" checked={typing} onChange={(e) => setTyping(e.target.checked)} />{s.typing}</label>
      <label style={{ ...noteS, display: 'flex', gap: 4, alignItems: 'center' }}>{s.minutes}<input type="number" min={1} max={1440} value={minutes} style={{ ...inpS, width: 72 }}
        onChange={(e) => setMinutes(Math.max(1, Math.min(1440, Math.round(Number(e.target.value)) || 1)))} /></label>
    </form>}
    {now.state === 'waiting' && line && <div role="group" aria-label={s.card} style={{ border: '1px solid var(--amber)', borderRadius: 'var(--radius)', padding: 8, margin: '6px 0' }}>
      <strong style={noteS}>{s.card}</strong>
      <pre style={{ ...mono, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: '4px 0' }}>{line.command}</pre>
      {line.hidden && <div style={{ ...noteS, color: 'var(--amber)' }}>{s.cardHidden}</div>}
      <div style={noteS}>{fmt(s.cardIn, { folder: line.cwd, minutes: line.minutes })} {line.typed_input ? s.cardTyping : s.cardNoTyping}</div>
      {line.risk && <div style={noteS}>{line.risk}</div>}
      {line.approved ? <div role="status" style={noteS}>{s.held}</div> : <div style={rowStyle}>
        <button className="tool-btn" disabled={busy || !line.task_id} onClick={() => { void answer(true); }}>{s.yes}</button>
        <button className="tool-btn" disabled={busy || !line.task_id} onClick={() => { void answer(false); }}>{s.no}</button>
      </div>}
    </div>}
    {now.state === 'running' && line && <>
      <form style={rowStyle} onSubmit={(e) => { e.preventDefault(); if (typable) { type(`${text}\r`); setText(''); } }}>
        {typable ? <>
          <input ref={field} {...focus} aria-label={now.echo ? s.type : s.typeHidden} type={now.echo ? 'text' : 'password'} value={text} disabled={link !== 'open'} spellCheck={false}
            autoComplete="off" autoCapitalize="off" style={{ ...inpS, ...mono, flex: '1 1 240px' }} onChange={(e) => setText(e.target.value)} onKeyDown={onKey} />
          <button className="tool-btn" type="submit" disabled={link !== 'open'}>{s.send}</button>
          <button className="tool-btn" type="button" disabled={link !== 'open'} onClick={() => type('\x04')}>{s.end}</button>
        </> : <span style={{ ...noteS, color: 'var(--ink-2)', flex: '1 1 240px' }}>{s.noTyping}</span>}
        <button className="tool-btn" type="button" disabled={link !== 'open'} onClick={interrupt}>{s.interrupt}</button>
        <button className="tool-btn" type="button" onClick={() => { void stop(); }}>{s.stop}</button>
      </form>
      <div style={{ ...noteS, color: 'var(--ink-2)' }}>{line.ends_at ? fmt(s.untilThen, { time: showTime(line.ends_at * 1000) }) : ''} {!now.real && s.plain}</div>
    </>}
  </>;
}

export function TerminalPanel() {
  const ro = useRomanian();
  const s = pick(TERMINAL_STRINGS, ro ? 'ro' : 'en');
  const [listed, setListed] = useState<Listed | null>(null);
  const [error, setError] = useState('');
  const [active, setActive] = useState(() => remembered().active);
  const [gone, setGone] = useState<{ id: string; name: string }[]>([]);
  const [folder, setFolder] = useState('');
  const [closing, setClosing] = useState<Terminal | null>(null);
  const [said, setSaid] = useState<{ bad: boolean; text: string } | null>(null);
  const open = useMemo(() => listed?.sessions ?? [], [listed]);
  const tabs = useMemo(() => [...open.map((t) => ({ id: t.id, name: folderName(t.cwd), t: t as Terminal | null })), ...gone.map((g) => ({ ...g, t: null }))], [open, gone]);
  const current = tabs.find((tab) => tab.id === active) ?? tabs[0] ?? null;

  const load = useCallback(async () => {
    try {
      const reply = await apiGet(LIST, { admin: true }) as Listed;
      const had = remembered().open.filter((t) => !reply.sessions.some((live) => live.id === t.id));
      if (had.length) setGone((g) => [...g, ...had.filter((t) => !g.some((known) => known.id === t.id))]);
      setListed(reply);
      setError('');
    } catch (failed) { setError(why(failed)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    if (listed) remember({ active: current?.id ?? '', open: open.map((t) => ({ id: t.id, name: folderName(t.cwd) })) });
  }, [listed, open, current?.id]);

  const change = useCallback((t: Terminal) => setListed((had) => had && { ...had, sessions: had.sessions.map((old) => (old.id === t.id ? t : old)) }), []);
  const forget = useCallback((id: string) => { shown.delete(id); setGone((g) => g.filter((t) => t.id !== id)); }, []);
  const end = useCallback((id: string, name: string) => {
    setListed((had) => had && { ...had, sessions: had.sessions.filter((t) => t.id !== id) });
    setGone((g) => (g.some((t) => t.id === id) ? g : [...g, { id, name }]));
  }, []);
  const create = async () => {
    setSaid(null);
    try {
      const made = await ask<Terminal>(LIST, { cwd: folder || current?.t?.cwd || null });
      setListed((had) => had && { ...had, sessions: [...had.sessions, made] });
      setActive(made.id);
    } catch (failed) { setSaid({ bad: true, text: why(failed) }); }
  };
  const close = async (t: Terminal, running: '' | 'stop' | 'leave' = '') => {
    setSaid(null);
    if (t.state === 'running' && !running) { setClosing(t); return; }
    setClosing(null);
    try {
      await apiDelete(`/api/terminal/sessions/${t.id}?running=${running}`, { admin: true });
      setListed((had) => had && { ...had, sessions: had.sessions.filter((old) => old.id !== t.id) });
      forget(t.id);
      if (running === 'leave') setSaid({ bad: false, text: s.left });
    } catch (failed) {
      if ((failed as any)?.body?.reason === 'program_running') setClosing(t);
      else if ((failed as any)?.status === 404) end(t.id, folderName(t.cwd));
      else setSaid({ bad: true, text: why(failed) });
    }
  };
  const step = (by: number) => {
    const at = tabs.findIndex((tab) => tab.id === current?.id);
    if (tabs.length) setActive(tabs[(at + by + tabs.length) % tabs.length].id);
  };
  const asks = useRef<(ask: string) => void>(() => {});
  asks.current = (ask) => {
    if (ask === 'new') void create();
    else if (ask === 'close' && current) { if (current.t) void close(current.t); else forget(current.id); }
    else if (ask === 'next') step(1);
    else if (ask === 'previous') step(-1);
  };
  const ready = listed !== null && listed.available;
  useEffect(() => (ready ? answerTerminalAsks((ask) => asks.current(ask)) : undefined), [ready]);

  return <Card title={s.title} live={listed?.available ? 'live' : undefined} onReload={() => { void load(); }} sub={s.sub}>
    <State e={error} loading={!listed && !error} n={listed ? 1 : 0} />
    {listed && !listed.available && <div role="status" style={{ ...noteS, color: 'var(--ink)' }}>{fmt(s.off, { why: listed.why })}</div>}
    {listed?.available && <>
      <div style={rowStyle}>
        <div role="tablist" aria-label={s.rail} style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }} onKeyDown={(e) => {
          const by = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
          if (by && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); step(by); (e.currentTarget as HTMLElement).querySelectorAll<HTMLElement>('[role="tab"]')[(tabs.findIndex((t) => t.id === current?.id) + by + tabs.length) % tabs.length]?.focus(); }
        }}>
          {tabs.map((tab) => <button key={tab.id} role="tab" id={`tab-${tab.id}`} aria-selected={tab.id === current?.id} aria-controls="terminal-shown" tabIndex={tab.id === current?.id ? 0 : -1}
            className={`tool-btn${tab.id === current?.id ? ' on' : ''}`} onClick={() => { setActive(tab.id); setClosing(null); }}>
            <span style={{ textTransform: 'none' }}>{tab.name}</span>
            {tab.t && tab.t.state !== 'idle' && <Tag c={tab.t.state === 'running' ? 'var(--green)' : 'var(--amber)'}>{tab.t.state === 'running' ? s.running : s.waiting}</Tag>}
          </button>)}
        </div>
        {listed.folders.length > 1 && <label style={{ ...noteS, display: 'flex', gap: 4, alignItems: 'center' }}>{s.folder}
          <select value={folder} style={inpS} onChange={(e) => setFolder(e.target.value)}>
            {listed.folders.map((path, i) => <option key={path} value={i ? path : ''}>{path}</option>)}</select></label>}
        <button className="tool-btn" onClick={() => { void create(); }}>{s.create}</button>
        {current && <button className="tool-btn" style={{ marginLeft: 'auto' }} aria-label={fmt(current.t ? s.close : `${s.forget} {name}`, { name: current.name })}
          onClick={() => { if (current.t) void close(current.t); else forget(current.id); }}>{current.t ? s.closeShort : s.forget}</button>}
      </div>
      {said && <div role={said.bad ? 'alert' : 'status'} style={{ ...noteS, color: said.bad ? 'var(--red)' : 'var(--ink)' }}>{said.text}</div>}
      {closing && <div role="alertdialog" aria-label={fmt(s.close, { name: folderName(closing.cwd) })} style={{ ...rowStyle, border: '1px solid var(--amber)', borderRadius: 'var(--radius)', padding: 8 }}>
        <span style={{ ...noteS, overflowWrap: 'anywhere' }}>{fmt(s.leaving, { command: closing.line?.command ?? '' })}</span>
        <button className="tool-btn" autoFocus onClick={() => setClosing(null)}>{s.stay}</button>
        <button className="tool-btn" onClick={() => { void close(closing, 'stop'); }}>{s.stopIt}</button>
        <button className="tool-btn" onClick={() => { void close(closing, 'leave'); }}>{s.leaveIt}</button>
      </div>}
      {!current && <div style={{ ...noteS, color: 'var(--ink-2)' }}>{s.empty}</div>}
      {current && <div role="tabpanel" id="terminal-shown" aria-labelledby={`tab-${current.id}`}>
        {current.t ? <TerminalView key={current.id} first={current.t} name={current.name} s={s} onState={change} onEnded={() => end(current.id, current.name)} />
          : <div role="status" style={{ ...noteS, color: 'var(--ink)' }}>{s.ended}</div>}
      </div>}
    </>}
  </Card>;
}
