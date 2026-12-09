import React, { useEffect, useId, useRef, useState } from 'react';
import { apiFetchOnce } from './api/client';
import { onOwnerSession } from './api/owner-session';
import { appUrl } from './base-path';
import { historyOwnerKey } from './chat-history-search';
import { MAX_PROCEDURE_FILE_BYTES, parseProcedureTransfer, procedureLine, procedureTransferText, type ProcedureRuntimeDependencies, type ProcedureTransfer } from './procedure-transfer';
import { TeachProcedureDialog } from './teach-procedure-dialog';
import './composer-skills.css';

type Shortcut = { kind: 'skill'; name: string; command: string; description: string; editable_procedure?: boolean };
type Catalog = { skills: Shortcut[]; refine: boolean; truncated: boolean; unavailable: boolean };
type Revision = {
  skill: string; command: string; description: string; steps: string[]; original: string[]; base_hash: string; proposal_id?: string;
  prior_hashes?: string[]; source_files?: string[]; runtime_dependencies?: ProcedureRuntimeDependencies;
};
const SAFE_SKILL = /^\/[a-z][a-z0-9_-]{0,63}$/;
const skillSlug = (name: string) => name.trim().toLowerCase().replace(/[\s_]+/g, '-')
  .replace(/[^a-z0-9-]/g, '').replace(/-{2,}/g, '-').replace(/^-|-$/g, '');
const skillTitle = (name: string) => name.replace(/[-_]\d{6}$/, '').replace(/[-_]+/g, ' ')
  .replace(/\b[a-z]/g, letter => letter.toUpperCase());
const procedureTitle = (name: string) => skillTitle(name.replace(/[-_][0-9a-f]{12}$/i, ''));
const searchText = (text: string) => text.toLowerCase().replace(/[-_/\s]+/g, ' ').trim();

async function loadCatalog(agent: string, signal: AbortSignal): Promise<Catalog> {
  const response = await apiFetchOnce('/api/commands?agent=' + encodeURIComponent(agent), { admin: true, signal });
  if (!response.ok) throw new Error('catalog unavailable');
  const body = await response.json();
  if (body?.ok !== true || !Array.isArray(body.commands) || !Array.isArray(body.shortcuts) ||
      body.commands.length > 256 || body.shortcuts.length > 256) throw new Error('invalid catalog');
  const taken = new Set(body.commands.map((item: any) => item?.command));
  const seen = new Set<string>();
  const skills = body.shortcuts.filter((item: any): item is Shortcut =>
    item?.kind === 'skill' && item.tier === 'admin' &&
    typeof item.name === 'string' && typeof item.command === 'string' &&
    SAFE_SKILL.test(item.command) && item.command === '/' + item.name &&
    typeof item.description === 'string' && !taken.has(item.command) &&
    !seen.has(item.command) && !!seen.add(item.command));
  const refine = body.commands.some((item: any) =>
    item?.name === 'refine' && item.command === '/refine' && item.tier === 'admin');
  return { skills, refine, truncated: body.truncated === true,
    unavailable: body.shortcuts_unavailable === true };
}

export function skillDraftWarning(command: string, args: string, lang: string) {
  if (Array.from((command + args).trimEnd()).length <= 4096 && Array.from(args.trim()).length <= 2000) return '';
  return lang === 'ro' ? 'Scurtează instrucțiunile la 2.000 de caractere și mesajul la 4.096 de caractere.'
    : 'Shorten the instructions to 2,000 characters and the full message to 4,096 characters.';
}

export function selectedSkillInstruction(draft: string, commands: string[]): string | null {
  if (!commands.length) return null;
  const prefix = commands.map(command => command.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+');
  const match = new RegExp('^' + prefix + '(?=\\s|$)').exec(draft);
  return match ? draft.slice(match[0].length).replace(/^\s/, '') : null;
}

export function ComposerSkills({ agent, draft, selected, lang, onInsert }: {
  agent: string; draft: string; selected: string[]; lang: string; onInsert: (command: string, isSkill: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [notice, setNotice] = useState('');
  const [query, setQuery] = useState('');
  const [revision, setRevision] = useState<Revision | null>(null);
  const [revisionError, setRevisionError] = useState('');
  const [revisionBusy, setRevisionBusy] = useState(false);
  const [imported, setImported] = useState<{ file: ProcedureTransfer; message: { text: string }; id: number; destination: string; owner: string } | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [transferError, setTransferError] = useState('');
  const [replacement, setReplacement] = useState<ProcedureTransfer | null>(null);
  const [ownerKey, setOwnerKey] = useState(historyOwnerKey);
  const revisionRequest = useRef<AbortController | null>(null);
  const fileGeneration = useRef(0);
  const importInput = useRef<HTMLInputElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const ro = lang === 'ro';
  const title = ro ? 'Abilități' : 'Skills';
  const searchLabel = ro ? 'Caută o abilitate' : 'Search skills';
  const matches = catalog?.skills.filter(skill => searchText(skill.name + ' ' + skill.description).includes(searchText(query)));
  const exportable = revision && procedureLine(revision.description, 300) && procedureLine(revision.skill, 128);

  useEffect(() => {
    const check = () => setOwnerKey(historyOwnerKey());
    const unsubscribe = onOwnerSession(check);
    window.addEventListener('storage', check);
    window.addEventListener('focus', check);
    return () => { unsubscribe(); window.removeEventListener('storage', check); window.removeEventListener('focus', check); };
  }, []);

  useEffect(() => {
    revisionRequest.current?.abort();
    fileGeneration.current++;
    setRevision(null); setRevisionError(''); setRevisionBusy(false);
    setImported(null); setImportOpen(false); setTransferError(''); setReplacement(null);
    setOpen(false); setCatalog(null);
  }, [agent, ownerKey]);
  useEffect(() => () => { revisionRequest.current?.abort(); fileGeneration.current++; }, []);

  async function edit(skill: Shortcut) {
    if (ownerKey !== historyOwnerKey()) { setOwnerKey(historyOwnerKey()); return; }
    revisionRequest.current?.abort();
    fileGeneration.current++; setReplacement(null); setTransferError('');
    const request = new AbortController();
    revisionRequest.current = request;
    setRevision(null); setRevisionError(''); setRevisionBusy(true);
    try {
      const response = await apiFetchOnce('/api/skills/procedures/revision?agent=' + encodeURIComponent(agent)
        + '&command=' + encodeURIComponent(skill.name), { admin: true, signal: request.signal });
      if (!response.ok) throw new Error('load failed');
      const body = await response.json();
      if (typeof body?.skill !== 'string' || skillSlug(body.skill) !== skill.name
          || !Array.isArray(body.steps) || !body.steps.length || body.steps.length > 20
          || !body.steps.every((step: unknown) => procedureLine(step, 300))
          || typeof body.base_hash !== 'string' || !/^[a-f0-9]{64}$/.test(body.base_hash)
          || (body.description !== undefined && typeof body.description !== 'string')) throw new Error('invalid revision');
      if (!request.signal.aborted && ownerKey === historyOwnerKey()) {
        const priorHashes = Array.isArray(body.prior_hashes) && body.prior_hashes.every((h: unknown) => typeof h === 'string' && /^[a-f0-9]{64}$/.test(h))
          ? (body.prior_hashes as string[]).slice(0, 20) : undefined;
        const sourceFiles = Array.isArray(body.source_files) && body.source_files.every((s: unknown) => procedureLine(s, 128) && !(s as string).includes('..') && !(s as string).includes('://'))
          ? (body.source_files as string[]).slice(0, 20) : undefined;
        const rawDeps = body.runtime_dependencies;
        const runtimeDeps: ProcedureRuntimeDependencies | undefined = rawDeps && typeof rawDeps === 'object' && !Array.isArray(rawDeps)
          && Array.isArray(rawDeps.required_tools) && Array.isArray(rawDeps.mcp_servers)
          && rawDeps.required_tools.every((t: unknown) => typeof t === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(t))
          && rawDeps.mcp_servers.every((m: unknown) => typeof m === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(m))
          ? { required_tools: (rawDeps.required_tools as string[]).slice(0, 20), mcp_servers: (rawDeps.mcp_servers as string[]).slice(0, 20) }
          : undefined;
        setRevision({
          skill: body.skill, command: skill.name, description: typeof body.description === 'string' ? body.description : '',
          steps: body.steps, original: body.steps.slice(), base_hash: body.base_hash,
          prior_hashes: priorHashes, source_files: sourceFiles, runtime_dependencies: runtimeDeps,
        });
      }
    } catch {
      if (!request.signal.aborted) setRevisionError(ro ? 'Pașii nu s-au încărcat. Reîncearcă.' : 'Steps could not be loaded. Try again.');
    } finally { if (!request.signal.aborted) setRevisionBusy(false); }
  }

  async function readFile(file: File | undefined, mode: 'import' | 'replace') {
    if (!file) return;
    const generation = ++fileGeneration.current;
    setTransferError(''); setReplacement(null);
    try {
      if (file.size > MAX_PROCEDURE_FILE_BYTES) throw new Error('large file');
      const saved = parseProcedureTransfer(new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()));
      if (generation !== fileGeneration.current || ownerKey !== historyOwnerKey()) return;
      if (mode === 'replace') {
        if (!revision || saved.agent !== agent || skillSlug(saved.original_skill) !== revision.command)
          throw new Error('wrong procedure');
        if (revisionBusy || revision.proposal_id) return;
        // The draft may have changed while the file was being read.
        setReplacement(saved);
      } else {
        setImported({ file: saved, message: { text: saved.steps.join('\n') }, id: generation,
          destination: agent, owner: ownerKey });
        setImportOpen(true);
      }
    } catch {
      if (generation === fileGeneration.current && ownerKey === historyOwnerKey()) setTransferError(mode === 'replace'
        ? (ro ? 'Fișierul nu este o versiune salvată a acestei proceduri și a acestui agent.' : 'This is not a saved version of this procedure for this agent.')
        : (ro ? 'Fișier de procedură invalid. Alege un export JSON aprobat.' : 'Invalid procedure file. Choose an approved JSON export.'));
    }
  }

  function downloadApproved() {
    if (!revision || !exportable || ownerKey !== historyOwnerKey()) return;
    const file: ProcedureTransfer = {
      version: 1, agent, description: revision.description,
      steps: revision.original, original_skill: revision.skill, base_hash: revision.base_hash,
      ...(revision.prior_hashes?.length ? { prior_hashes: revision.prior_hashes } : {}),
      ...(revision.source_files?.length ? { source_files: revision.source_files } : {}),
      ...((revision.runtime_dependencies?.required_tools.length || revision.runtime_dependencies?.mcp_servers.length)
        ? { runtime_dependencies: revision.runtime_dependencies } : {}),
    };
    try {
      const url = URL.createObjectURL(new Blob([procedureTransferText(file)], { type: 'application/json' }));
      const link = document.createElement('a');
      link.href = url; link.download = `${revision.command}.procedure.json`; link.click();
      const revoke = URL.revokeObjectURL.bind(URL);
      setTimeout(() => revoke(url), 0);
    } catch { setTransferError(ro ? 'Descărcarea nu a reușit.' : 'Download failed.'); }
  }

  async function propose() {
    if (!revision || revisionBusy || ownerKey !== historyOwnerKey()) { setOwnerKey(historyOwnerKey()); return; }
    if (!revision.steps.length || revision.steps.some(step => !procedureLine(step, 300))
        || revision.steps.every((step, i) => step === revision.original[i])
        && revision.steps.length === revision.original.length) return;
    const request = new AbortController();
    revisionRequest.current = request;
    fileGeneration.current++; setReplacement(null);
    setRevisionBusy(true); setRevisionError('');
    try {
      const response = await apiFetchOnce('/api/skills/procedures/revision', { method: 'POST', admin: true,
        body: { agent, command: revision.command, steps: revision.steps, base_hash: revision.base_hash }, signal: request.signal });
      if (response.status === 409) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.reason === 'no_change' ? 'no_change' : 'stale');
      }
      if (response.status !== 202) throw new Error('refused');
      const body = await response.json();
      if (body?.skill !== revision.skill || typeof body.proposal_id !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(body.proposal_id))
        throw new Error('invalid response');
      if (!request.signal.aborted && ownerKey === historyOwnerKey()) setRevision({ ...revision, proposal_id: body.proposal_id });
    } catch (err) {
      if (!request.signal.aborted) setRevisionError(err instanceof Error && err.message === 'stale'
        ? (ro ? 'Procedura s-a schimbat. Copiază editările, redeschide pașii actuali și aplică-le din nou.'
          : 'The procedure changed. Copy your edits, reopen current steps, and reapply them.')
        : err instanceof Error && err.message === 'no_change'
          ? (ro ? 'Nu există nicio schimbare de propus.' : 'There is no change to propose.')
        : (ro ? 'Propunerea nu a fost confirmată. Verifică în Consolă înainte să reîncerci.'
          : 'Proposal was not confirmed. Check Console before retrying.'));
    } finally { if (!request.signal.aborted) setRevisionBusy(false); }
  }

  useEffect(() => {
    if (!open) return;
    const request = new AbortController();
    setLoading(true); setError(false); setCatalog(null);
    loadCatalog(agent, request.signal).then(data => {
      if (!request.signal.aborted) setCatalog(data);
    }).catch(() => {
      if (!request.signal.aborted) setError(true);
    }).finally(() => {
      if (!request.signal.aborted) setLoading(false);
    });
    return () => request.abort();
  }, [open, agent]);

  function choose(command: string, review = false) {
    if (review ? !!draft.trim() : selected.length === 0 && /^\/[a-z][a-z0-9_-]{0,63}(?=\s|$)/i.test(draft.trimStart())) {
      setNotice(review
        ? (ro ? 'Trimite sau șterge ciorna înainte să pregătești revizuirea conversației.' : 'Send or clear your draft before preparing a conversation review.')
        : (ro ? 'Ai deja o comandă în ciornă. Trimite-o sau șterge-o înainte să alegi altă abilitate.' : 'A slash command is already drafted. Send or clear it before choosing another skill.'));
      return;
    }
    if (!review && (selected.includes(command) || selected.length >= 5 || !catalog?.skills.some(skill => skill.command === command)
      || selected.some(value => !catalog.skills.some(skill => skill.command === value)))) {
      setNotice(selected.includes(command)
        ? (ro ? 'Abilitatea este deja selectată.' : 'This skill is already selected.')
        : selected.length >= 5 ? (ro ? 'Poți selecta cel mult cinci abilități.' : 'Select up to five skills.')
          : (ro ? 'Lista de abilități s-a schimbat. Redeschide-o.' : 'The skill list changed. Reopen it.'));
      return;
    }
    const instruction = selected.length ? selectedSkillInstruction(draft, selected) : draft;
    if (!review && instruction === null) { setNotice(ro ? 'Ciorna s-a schimbat. Redeschide abilitățile.' : 'Draft changed. Reopen skills.'); return; }
    if (!review && /^\s*\/[a-z][a-z0-9_-]{0,63}(?=\s|$)/i.test(instruction)) {
      setNotice(ro ? 'Ai deja o comandă în instrucțiuni. Trimite-o sau șterge-o înainte să alegi altă abilitate.'
        : 'A slash command is already in the instructions. Send or clear it before choosing another skill.');
      return;
    }
    const warning = !review && skillDraftWarning([...selected, command].join(' '), ' ' + instruction, lang);
    if (warning) { setNotice(warning); return; }
    onInsert(command, !review);
    setOpen(false); setNotice('');
  }

  function close() { setOpen(false); trigger.current?.focus(); }

  return <div className="composer-skills">
    <button ref={trigger} type="button" className="vault-trigger" aria-expanded={open} aria-controls={panelId}
      onClick={() => { setOpen(value => !value); setNotice(''); setQuery(''); }}>{title}</button>
    {open && <section id={panelId} className="composer-skills-panel" aria-label={ro ? 'Abilități disponibile în chat' : 'Available chat skills'}
      onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); close(); } }}>
      <div className="composer-skills-head"><strong>{title} · {agent}</strong>
        <button type="button" className="tool-btn" onClick={close} aria-label={ro ? 'Închide abilitățile' : 'Close skills'}>{ro ? 'Închide' : 'Close'}</button>
      </div>
      {loading && <p role="status">{ro ? 'Se încarcă abilitățile…' : 'Loading available skills…'}</p>}
      {error && <p role="status">{ro ? 'Abilitățile nu s-au încărcat. Verifică conexiunea și reîncearcă.' : 'Skills are unavailable. Check your connection and try again.'}</p>}
      <div className="composer-skills-transfer">
        <label className="tool-btn">{ro ? 'Importă fișier de procedură' : 'Import procedure file'}
          <input ref={importInput} type="file" accept=".json,application/json" aria-label={ro ? 'Importă fișier de procedură' : 'Import procedure file'}
            onChange={event => { void readFile(event.target.files?.[0], 'import'); event.target.value = ''; }} />
        </label>
        {imported && !importOpen && <button type="button" className="tool-btn" onClick={() => setImportOpen(true)}>
          {ro ? 'Continuă copia importată' : 'Continue imported copy'}</button>}
      </div>
      {transferError && <p role="alert">{transferError}</p>}
      {catalog && <>
        {catalog.skills.length > 1 && <input type="search" className="composer-skills-search" value={query}
          aria-label={searchLabel} placeholder={searchLabel} onChange={event => setQuery(event.target.value)} />}
        {matches?.length ? <ul className="composer-skills-list">{matches.map(skill =>
          <li key={skill.command}><button type="button" aria-label={`${skill.editable_procedure ? procedureTitle(skill.name) : skillTitle(skill.name)} — ${skill.command}`}
            onClick={() => choose(skill.command)}>
            <strong>{skill.editable_procedure ? procedureTitle(skill.name) : skillTitle(skill.name)}</strong><code>{skill.command}</code>
            {skill.description !== 'Skill' && <span>{skill.description}</span>}
          </button>{skill.editable_procedure === true && <button type="button" className="composer-skills-edit"
            aria-label={ro ? `Editează pașii pentru ${procedureTitle(skill.name)}` : `Edit steps for ${procedureTitle(skill.name)}`}
            onClick={() => edit(skill)}>{ro ? 'Editează pașii' : 'Edit steps'}</button>}</li>)}</ul> : <p role="status">{catalog.skills.length
            ? (ro ? 'Nicio abilitate nu corespunde căutării.' : 'No skills match your search.')
            : (ro ? 'Acest agent nu are abilități disponibile acum.' : 'No skills are available for this agent right now.')}</p>}
        {catalog.truncated && <p role="status">{ro ? 'Lista este limitată. Este posibil să mai existe abilități.' : 'The skill list is limited; more may be available.'}</p>}
        {catalog.unavailable && <p role="status">{ro ? 'Unele comenzi rapide sunt indisponibile.' : 'Some shortcuts are unavailable right now.'}</p>}
        {revisionBusy && !revision && <p role="status">{ro ? 'Se încarcă pașii…' : 'Loading steps…'}</p>}
        {revision && <div role="region" className="composer-skills-revision" aria-label={ro ? 'Revizuirea procedurii' : 'Procedure revision'}>
          <div className="composer-skills-revision-head">
            <strong>{ro ? `Editează pașii: ${procedureTitle(revision.command)}` : `Edit steps: ${procedureTitle(revision.command)}`}</strong>
            <code>{'/' + revision.command}</code>
          </div>
          <p>{ro ? 'Trimite o propunere pentru aprobare. Procedura rămâne neschimbată până la decizie.'
            : 'Submit a proposal for review. The procedure stays unchanged until a decision.'}</p>
          <p>{ro ? 'Fiecare pas: un rând, maximum 300 de caractere.' : 'Each step: one line, up to 300 characters.'}</p>
          <div className="composer-skills-transfer">
            <button type="button" className="tool-btn" disabled={!exportable} onClick={downloadApproved}>
              {ro ? 'Descarcă versiunea aprobată' : 'Download approved version'}</button>
            <label className="tool-btn">{ro ? 'Încarcă pași salvați' : 'Load saved steps'}
              <input type="file" accept=".json,application/json" aria-label={ro ? 'Încarcă pași salvați' : 'Load saved steps'}
                disabled={revisionBusy || !!revision.proposal_id}
                onChange={event => { void readFile(event.target.files?.[0], 'replace'); event.target.value = ''; }} />
            </label>
          </div>
          <p>{ro ? 'Editările nesalvate nu sunt incluse în descărcare.' : 'Unsaved edits are not included in the download.'}</p>
          {!exportable && <p role="status">{ro ? 'Această versiune nu are datele necesare exportului.' : 'This version lacks the data required for export.'}</p>}
          {replacement && <div role="alert">
            <p>{ro ? 'Înlocuiești ciorna cu acești pași din fișier? Vei pierde editările nesalvate.' : 'Replace the draft with these steps from the file? Any unsaved edits will be lost.'}</p>
            <ol>{replacement.steps.map((step, i) => <li key={i}>{step}</li>)}</ol>
            <button type="button" className="tool-btn" onClick={() => { setRevision(current => current ? { ...current, steps: replacement.steps.slice() } : null); setReplacement(null); }}>
              {ro ? 'Înlocuiește ciorna cu pașii salvați' : 'Replace draft with saved steps'}</button>
            <button type="button" className="tool-btn" onClick={() => setReplacement(null)}>{ro ? 'Păstrează editările' : 'Keep edits'}</button>
          </div>}
          {revision.steps.map((step, i) => <div key={i} className="composer-skills-step">
            <label htmlFor={`${panelId}-step-${i}`}>{ro ? `Pasul ${i + 1}` : `Step ${i + 1}`}</label>
            <textarea id={`${panelId}-step-${i}`} value={step} rows={2} wrap="soft" disabled={!!revision.proposal_id || revisionBusy}
              onKeyDown={event => { if (event.key === 'Enter') event.preventDefault(); }}
              onChange={event => { if (!/[\r\n]/.test(event.target.value)) setRevision(current => current ? { ...current,
                steps: current.steps.map((value, n) => n === i ? event.target.value : value) } : null); }} />
            {!revision.proposal_id && <button type="button" className="tool-btn" disabled={revisionBusy || revision.steps.length === 1}
              onClick={() => setRevision(current => current ? { ...current, steps: current.steps.filter((_, n) => n !== i) } : null)}>
              {ro ? 'Elimină pasul' : 'Remove step'}</button>}
          </div>)}
          {!revision.proposal_id && <div className="composer-skills-revision-actions">
            <button type="button" className="tool-btn" disabled={revisionBusy || revision.steps.length >= 20}
              onClick={() => setRevision(current => current ? { ...current, steps: [...current.steps, ''] } : null)}>
              {ro ? 'Adaugă pas' : 'Add step'}</button>
            <button type="button" className="tool-btn" disabled={revisionBusy || !revision.steps.length
              || revision.steps.some(step => !procedureLine(step, 300))
              || (revision.steps.length === revision.original.length && revision.steps.every((step, i) => step === revision.original[i]))}
              onClick={propose}>{ro ? 'Propune pașii revizuiți' : 'Propose revised steps'}</button>
          </div>}
          {revision.proposal_id && <p role="status">{ro ? 'Propunere trimisă pentru aprobare.' : 'Proposal sent for review.'}
            {' '}<a href={appUrl('/v2/console/pending-skills#proposal=' + encodeURIComponent(revision.proposal_id))}>
              {ro ? `Verifică propunerea ${revision.proposal_id}` : `Review proposal ${revision.proposal_id}`}</a></p>}
        </div>}
        {revisionError && <p role="alert">{revisionError}</p>}
        {catalog.refine && <div className="composer-skills-review">
          <button type="button" className="tool-btn" onClick={() => choose('/refine', true)}>{ro ? 'Revizuiește conversația' : 'Review this conversation'}</button>
          <p>{ro ? 'Revizuirea locală poate propune amintiri și proceduri reutilizabile. Poți indica o temă după /refine.' : 'Recent turns are reviewed locally for memories and reusable skills. After you approve a new procedure, any agent can use it. You can type a focus after /refine.'}</p>
        </div>}
      </>}
      <a href={appUrl('/v2/console/pending-skills')}>{ro ? 'Verifică abilitățile propuse în Consolă' : 'Review pending skills in Console'}</a>
      {notice && <p role="status">{notice}</p>}
    </section>}
    {imported && importOpen && imported.destination === agent && imported.owner === ownerKey && ownerKey === historyOwnerKey()
      && <TeachProcedureDialog key={imported.id} message={imported.message} agent={agent}
      lang={lang} opener={trigger.current!} initialDescription={imported.file.description}
      importedFrom={{
        agent: imported.file.agent,
        skill: imported.file.original_skill,
        priorHashes: imported.file.prior_hashes,
        sourceFiles: imported.file.source_files,
        runtimeDependencies: imported.file.runtime_dependencies,
      }}
      onClose={finished => { setImportOpen(false); if (finished) setImported(null); }} />}
  </div>;
}
