import React from 'react';
import { readNote, type GalaxyNote } from './GalaxySource';
import { type SourceRange, type WorkshopContextRef, type WorkshopVersion } from './types';
import { defineStrings, pick } from '../frame/strings';

export type GalaxyRefreshRequest = {
  boardId: string; expectedBoardUpdatedAt: number; sourceId: string; sourceSha256: string;
  galaxyId: string; refPath: string; previousExcerpt: string; newExcerpt: string;
};

const textLength = (text: string) => Array.from(text).length;

function GalaxyRefresh({ source, refs, boardId, boardUpdatedAt, busy, ro, onRefresh }: {
  source: WorkshopContextRef; refs: WorkshopContextRef[]; boardId: string; boardUpdatedAt: number;
  busy: boolean; ro: boolean; onRefresh: (request: GalaxyRefreshRequest) => Promise<boolean>;
}) {
  const [note, setNote] = React.useState<GalaxyNote | null>(null);
  const [selection, setSelection] = React.useState('');
  const [phase, setPhase] = React.useState<'idle'|'loading'|'ready'|'saving'|'changed'|'unavailable'>('idle');
  const [problem, setProblem] = React.useState('');
  const alive = React.useRef(true);
  const controller = React.useRef<AbortController | null>(null);
  React.useEffect(() => {
    alive.current = true;
    return () => {alive.current = false;controller.current?.abort();};
  }, []);
  const galaxyId = source.galaxy_id;
  if (!galaxyId || !/^[0-9a-f]{64}$/.test(galaxyId)) return <p role="status">{ro
    ? 'Această sursă nu are o identitate Galaxy verificabilă. Reatașeaz-o din Galaxy pentru a compara și actualiza pasajul.'
    : 'This source has no verifiable Galaxy identity. Reattach it from Galaxy to compare and refresh its excerpt.'}</p>;

  async function compare() {
    if (busy || phase === 'loading' || phase === 'saving') return;
    controller.current?.abort();
    const request = new AbortController(); controller.current = request;
    setNote(null);setSelection('');setProblem('');setPhase('loading');
    try {
      const current = await readNote(galaxyId!, request.signal);
      if (!alive.current || request.signal.aborted) return;
      if (current.relPath !== source.ref) {
        setProblem(ro ? 'Calea notei s-a schimbat. Reatașeaz-o din Galaxy.' : 'The note path changed. Reattach it from Galaxy.');
        setPhase('changed');return;
      }
      setNote(current);setPhase('ready');
    } catch {
      if (alive.current && !request.signal.aborted) {
        setProblem(ro ? 'Nota nu este disponibilă sau este privată. Nu s-a schimbat nimic.' : 'The note is unavailable or private. Nothing was changed.');
        setPhase('unavailable');
      }
    }
  }

  const otherLength = refs.reduce((sum, ref) => sum + (ref.source_id === source.source_id ? 0 : textLength(ref.excerpt || '')), 0);
  const selectionProblem = selection && (!selection.trim() || textLength(selection) > 8000 || otherLength + textLength(selection) > 24000)
    ? (ro ? 'Pasajul trebuie să aibă cel mult 8.000 de caractere, iar planșa cel mult 24.000.'
      : 'The excerpt must be at most 8,000 characters and the board at most 24,000.') : '';

  async function confirm() {
    if (!note || !selection || selectionProblem || busy || phase !== 'ready') return;
    controller.current?.abort();
    const request = new AbortController();controller.current=request;
    setPhase('saving');setProblem('');
    try {
      const current = await readNote(galaxyId!,request.signal);
      if (!alive.current || request.signal.aborted) return;
      if (current.relPath !== note.relPath || current.title !== note.title || current.body !== note.body) {
        setNote(null);setSelection('');setPhase('changed');
        setProblem(ro ? 'Nota s-a modificat. Compar-o din nou înainte de actualizare.' : 'The note changed. Compare it again before refreshing.');
        return;
      }
      const saved = await onRefresh({boardId,expectedBoardUpdatedAt:boardUpdatedAt,sourceId:source.source_id!,
        sourceSha256:source.sha256!,galaxyId:galaxyId!,refPath:source.ref,
        previousExcerpt:source.excerpt!,newExcerpt:selection});
      if (!alive.current || request.signal.aborted) return;
      if (!saved) {
        setNote(null);setSelection('');setPhase('changed');
        setProblem(ro ? 'Planșa sau sursa s-a schimbat. Reîncarcă planșa și compară din nou.'
          : 'The board or source changed. Reload the board and compare again.');
      } else setPhase('idle');
    } catch {
      if (alive.current && !request.signal.aborted) {
        setNote(null);setSelection('');setPhase('unavailable');
        setProblem(ro ? 'Nota nu este disponibilă sau este privată. Nu s-a schimbat nimic.' : 'The note is unavailable or private. Nothing was changed.');
      }
    }
  }

  return <section className="n-ws-review n-ws-review--source" aria-label={ro ? 'Compară sursa Galaxy' : 'Compare Galaxy source'}>
    <button className="n-btn" type="button" disabled={busy || phase === 'loading' || phase === 'saving'} onClick={() => void compare()}>
      {ro ? 'Compară și actualizează din Galaxy' : 'Compare and refresh from Galaxy'}
    </button>
    {phase === 'loading' && <p role="status">{ro ? 'Citesc nota curentă…' : 'Reading current note…'}</p>}
    {problem && <p role="alert">{problem}</p>}
    {note && <>
      <p>{ro ? 'Verifică pasajul salvat și selectează textul nou din nota curentă. Cardurile și citatele anterioare rămân păstrate.'
        : 'Review the saved excerpt and select new text from the current note. Earlier cards and quotes remain preserved.'}</p>
      <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(min(100%, 240px),1fr))',gap:12}}>
        <div><strong>{ro ? 'Pasaj salvat' : 'Saved excerpt'}</strong>
          <pre className="n-ws-pre" aria-label={ro ? 'Pasaj salvat' : 'Saved excerpt'}>{source.excerpt}</pre></div>
        <div><strong>{ro ? 'Nota curentă din Galaxy' : 'Current Galaxy note'}</strong>
          <p style={{overflowWrap:'anywhere'}}>{note.relPath}</p>
          <textarea className="n-field" style={{width:'100%',boxSizing:'border-box'}} rows={7} readOnly
            aria-label={ro ? 'Textul notei curente' : 'Current note text'} value={note.body}
            onSelect={event => {
              if (phase !== 'ready') return;
              const {selectionStart,selectionEnd}=event.currentTarget;
              if (selectionEnd > selectionStart) setSelection(note.body.slice(selectionStart,selectionEnd));
            }} /></div>
      </div>
      <button className="n-btn" type="button" disabled={busy || phase !== 'ready' || textLength(note.body) > 8000}
        onClick={() => setSelection(note.body)}>{ro ? 'Selectează nota întreagă' : 'Select whole current note'}</button>
      {selection && <><strong>{ro ? 'Pasaj nou selectat' : 'Selected new excerpt'}</strong>
        <pre className="n-ws-pre" aria-label={ro ? 'Pasaj nou selectat' : 'Selected new excerpt'}>{selection}</pre></>}
      {selectionProblem && <p role="alert">{selectionProblem}</p>}
      <button className="n-btn n-btn--primary" type="button" disabled={busy || phase !== 'ready' || !selection || !!selectionProblem}
        onClick={() => void confirm()}>{ro ? 'Confirmă înlocuirea pasajului salvat' : 'Confirm replacing saved excerpt'}</button>
    </>}
  </section>;
}

// Keep line numbers and quote bytes aligned with Python's splitlines(keepends=True).
export function sourceLines(text: string): string[] {
  return text ? text.split(/(?<=\n)|(?<=\r)(?!\n)|(?<=[\v\f\u001c-\u001e\u0085\u2028\u2029])/u) : [];
}

export function WorkshopSources({ refs, range, onChange, onReplace, onRefresh, boardId, boardUpdatedAt, busy, ro }: {
  refs: WorkshopContextRef[]; range?: SourceRange; onChange: (range?: SourceRange) => void;
  onReplace: (file: File, id: string) => Promise<void>; onRefresh?: (request: GalaxyRefreshRequest) => Promise<boolean>;
  boardId?: string; boardUpdatedAt?: number; busy: boolean; ro: boolean;
}) {
  const sources = refs.filter(ref => ref.excerpt && ref.source_id && ref.sha256);
  if (!sources.length && !range) return null;
  const source = sources.find(item => item.source_id === range?.source_id);
  const lines = sourceLines(source?.excerpt || '');
  const stale = range && (!source || range.sha256 !== source.sha256);
  function choose(id: string) {
    const next = sources.find(item => item.source_id === id);
    onChange(next ? { source_id: id, sha256: next.sha256!, start_line: 1, end_line: 1 } : undefined);
  }
  return <fieldset className="n-ws-sources" disabled={busy}>
    <legend>{ro ? 'Surse pentru AI' : 'Sources for AI'}</legend>
    <label>{ro ? 'Pasaj sursă' : 'Source passage'}{' '}
      <select className="n-field" value={range?.source_id || ''} onChange={event => choose(event.target.value)}>
        <option value="">{ro ? 'Toate sursele atașate' : 'All attached sources'}</option>
        {range && !source && <option value={range.source_id}>{ro ? 'Sursă detașată' : 'Detached source'}</option>}
        {sources.map((item, index) => <option key={item.source_id} value={item.source_id}>{index + 1}. {item.label || item.ref}</option>)}
      </select>
    </label>
    {range && source && !stale && <>
      <label>{ro ? 'Prima linie sursă' : 'First source line'}{' '}
        <input type="number" min={1} max={lines.length} value={range.start_line || ''} onChange={event => {
          const start = Number(event.target.value);
          onChange({ ...range, start_line: start, end_line: Math.max(start, range.end_line),
            include_first_line: start > 1 && range.include_first_line });
        }} /></label>
      <label>{ro ? 'Ultima linie sursă' : 'Last source line'}{' '}
        <input type="number" min={range.start_line} max={lines.length} value={range.end_line || ''}
          onChange={event => onChange({ ...range, end_line: Number(event.target.value) })} /></label>
      {range.start_line > 1 && <label>
        <input type="checkbox" checked={Boolean(range.include_first_line)}
          onChange={event => onChange({ ...range, include_first_line: event.target.checked })} />
        {ro ? 'Include și linia 1' : 'Also include line 1'}
      </label>}
      {range.start_line > 1 && range.include_first_line && <pre className="n-ws-pre">{lines[0]}</pre>}
      <pre className="n-ws-pre">{lines.slice(Math.max(0, range.start_line - 1), range.end_line).join('')}</pre>
    </>}
    {stale && <p role="status">{ro ? 'Sursa selectată s-a schimbat sau a fost detașată.' : 'The selected source changed or was detached.'}
      {source && <button className="n-btn" type="button" onClick={() => choose(range.source_id)}>
        {ro ? 'Folosește sursa actualizată' : 'Use updated source'}</button>}</p>}
    {source && <label>{ro ? 'Înlocuiește fișierul sursă' : 'Replace source file'}{' '}
      <input type="file" accept=".txt,.csv,.md" onChange={event => {
        const file = event.target.files?.[0];
        event.target.value = '';
        if (file) void onReplace(file, source.source_id!);
      }} /></label>}
    {source?.kind === 'vault' && onRefresh && boardId && boardUpdatedAt != null && <GalaxyRefresh
      key={`${boardId}/${boardUpdatedAt}/${source.source_id}/${source.sha256}/${source.galaxy_id || ''}`}
      source={source} refs={refs} boardId={boardId} boardUpdatedAt={boardUpdatedAt}
      busy={busy} ro={ro} onRefresh={onRefresh} />}
  </fieldset>;
}

function AttachedPassage({ source, cite, ro }: {
  source: WorkshopContextRef; cite: SourceRange & { quote: string }; ro: boolean;
}) {
  const [open, setOpen] = React.useState(false);
  const mark = React.useRef<HTMLElement>(null);
  const current = source.sha256 === cite.sha256;
  React.useEffect(() => { if (open) mark.current?.scrollIntoView?.({ block: 'nearest' }); }, [open]);
  const lines = open && current ? sourceLines(source.excerpt || '') : [];
  const selected = lines.slice(cite.start_line - 1, cite.end_line).join('');
  const label = current
    ? (ro ? 'Citește sursa atașată' : 'Read attached source')
    : (ro ? 'Citește atașamentul actual' : 'Read current attachment');
  return <div>
    <button className="n-btn" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>{label}</button>
    {open && <pre className="n-ws-pre n-ws-source-reader" tabIndex={0}
      aria-label={(ro ? 'Sursă atașată: ' : 'Attached source: ') + (source.label || source.ref)}>
      {current && selected && selected === cite.quote
        ? <>{lines.slice(0, cite.start_line - 1).join('')}<mark ref={mark}>{selected}</mark>{lines.slice(cite.end_line).join('')}</>
        : source.excerpt}
    </pre>}
  </div>;
}

const SOURCE_STATES = defineStrings({
  en: { current: 'current', changed: 'changed', detached: 'detached' },
  ro: { current: 'actuală', changed: 'modificată', detached: 'detașată' },
});

export function RevisionSources({ versions, refs, ro }: { versions: WorkshopVersion[]; refs: WorkshopContextRef[]; ro: boolean }) {
  const receipts = versions.filter(version => version.source_receipt).slice().reverse();
  if (!receipts.length) return null;
  const statuses = pick(SOURCE_STATES, ro ? 'ro' : 'en');
  const latest = receipts[0];
  const needsReview = latest.source_receipt?.sources?.some(cite => cite.status === 'changed' || cite.status === 'detached');
  return <details className="n-ws-receipts"><summary>
    <span>{ro ? 'Sursele și istoricul generării' : 'Sources and generation history'}</span>
    {needsReview && <> · <strong>{ro ? 'Verifică sursele modificate pentru v' : 'Review changed sources for v'}{latest.version}</strong></>}
  </summary>
    {receipts.map(version => {
      const receipt = version.source_receipt!;
      return <section key={version.version}>
        <strong>v{version.version} · {receipt.instruction}{receipt.task_id != null && (' · ' + (ro ? 'Sarcină ' : 'Task ') + receipt.task_id)}</strong>
        <p>{version.author === 'imported:unverified' ? (ro ? 'Istoric importat, neverificat' : 'Imported history, unverified') :
          receipt.models?.map(call => call.provider + ' / ' + call.model).join(', ') || (ro ? 'Model neînregistrat' : 'Model unrecorded')}
          {receipt.base_version != null && (' · ' + (ro ? 'din v' : 'from v') + receipt.base_version)}
          {Boolean(receipt.comment_ids?.length) && (' · ' + receipt.comment_ids.length + (ro ? ' comentarii' : ' comments'))}</p>
        {receipt.sources?.map(cite => {
          const attached = refs.find(ref => ref.source_id === cite.source_id && ref.excerpt);
          return <details key={`${cite.source_id}-${cite.start_line}-${cite.end_line}`}>
            <summary>{cite.label || cite.ref} · L{cite.start_line}–L{cite.end_line} · {statuses[cite.status]}</summary>
            <pre className="n-ws-pre">{cite.quote}</pre><small>SHA-256 {cite.sha256}</small>
            {attached && <AttachedPassage source={attached} cite={cite} ro={ro} />}
          </details>;
        })}
        {receipt.prompt_sha256 && <small>{ro ? 'Amprentă cerere' : 'Prompt SHA-256'} {receipt.prompt_sha256}</small>}
      </section>;
    })}
  </details>;
}
