import React, { useRef, useState } from 'react';

const cli = 'python -m agents.cli.nerva import transfer-hermes';
const roots = '--source-root "HERMES_COPY" --destination-root "NERVA_DATA"';
const count = (n: unknown) => Number.isSafeInteger(n) && Number(n) >= 0;
const text = (s: unknown) => typeof s === 'string' ? s.replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g, ' ').slice(0, 120) : '';
const validId = (id: unknown): id is string => typeof id === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(id);
const validHash = (hash: unknown): hash is string => typeof hash === 'string' && /^[a-f0-9]{64}$/.test(hash);

function parse(raw: string) {
  const r = JSON.parse(raw);
  if (r?.mode !== 'review' || !validHash(r.review_sha256)
    || !(r.scope === 'page' ? count(r.page) && r.page >= 1 && r.page <= 100000 : r.scope === 'selected' && r.page === null)
    || !Array.isArray(r.sessions) || r.sessions.length > 50 || r.shown !== r.sessions.length
    || !count(r.total_sessions) || !count(r.total_pages)) throw Error();
  if (r.projects !== undefined && (!Array.isArray(r.projects) || r.projects.length > 50)) throw Error();
  const projectIds = new Set<string>();
  const projects = (r.projects as Record<string, unknown>[] | undefined)?.map(item => {
    if (!item || !validId(item.id) || projectIds.has(item.id)
      || typeof item.title !== 'string' || !text(item.title).trim()
      || !validHash(item.review_sha256)) throw Error();
    projectIds.add(item.id);
    return {id: item.id, title: text(item.title), hash: item.review_sha256};
  });
  const ids = new Set<string>();
  const rows = (r.sessions as Record<string, unknown>[]).map(item => {
    const id = item.id;
    if (item.status === 'unsupported') return {id: '', existingProject: undefined, label: [text(id), 'Skipped', text(item.reason)].join(' · ')};
    if (!validId(id) || ids.has(id)
      || ![item.text_turns, item.omitted_rows, item.redacted_turns, item.rows_with_tool_metadata_removed].every(count)
      || (item.parts !== undefined && (!count(item.parts) || Number(item.parts) < 1
        || Number(item.parts) > 2000 || Number(item.parts) > Number(item.text_turns)))
      || (item.imported_parts !== undefined && (!count(item.imported_parts)
        || Number(item.imported_parts) > Number(item.parts ?? 1)))
      || (item.existing_project_id !== undefined && item.existing_project_id !== null && !validId(item.existing_project_id))
      || !(item.status === 'conflict' ? ['changed_source_conflict', 'project_conflict'].includes(String(item.conflict))
        : item.status === 'selectable' && (item.conflict === null || item.conflict === 'already_imported'))) throw Error();
    ids.add(id);
    const status = item.status === 'conflict' ? item.conflict === 'project_conflict' ? 'Mixed project placement' : 'Changed since import' : item.conflict ? 'Already imported' : '';
    const parts = Number(item.parts ?? 1);
    const imported = Number(item.imported_parts ?? 0);
    return {id: status ? '' : id, existingProject: Number(item.imported_parts ?? 0) > 0 ? item.existing_project_id as string | null | undefined : undefined,
      label: [id, text(item.title), text(item.started_at).slice(0, 10), status,
      item.text_turns + ' text turns', parts > 1 && `${parts} parts · ${imported} imported · ${parts - imported} remaining`,
      item.omitted_rows + ' omitted', item.redacted_turns + ' redacted',
      item.rows_with_tool_metadata_removed + ' stripped of tool metadata'].filter(Boolean).join(' · ')};
  });
  return {rows, projects, hash: String(r.review_sha256), page: r.page as number | null,
    pages: Number(r.total_pages), total: Number(r.total_sessions)};
}

function ReviewFile() {
  const generation = useRef(0);
  const [report, setReport] = useState<ReturnType<typeof parse>>();
  const [chosen, select] = useState<string[]>([]);
  const [project, chooseProject] = useState('');
  const [error, fail] = useState(false);
  function open(file?: File) {
    const current = ++generation.current;
    setReport(undefined);
    select([]);
    chooseProject('');
    fail(false);
    if (!file) return;
    if (file.size > 256 * 1024) { fail(true); return; }
    const reader = new FileReader();
    reader.onloadend = () => {
      if (current !== generation.current) return;
      try {
        const bytes = new Uint8Array(reader.result as ArrayBuffer);
        // Windows PowerShell may redirect JSON as UTF-16LE with a byte order mark.
        const encoding = bytes[0] === 255 && bytes[1] === 254 ? 'utf-16le' : 'utf-8';
        setReport(parse(new TextDecoder(encoding, {fatal: true}).decode(bytes)));
      } catch { fail(true); }
    };
    reader.readAsArrayBuffer(file);
  }
  const subset = report && report.page === null && chosen.length !== report.rows.length;
  const ids = chosen.map(id => '--session=' + id).join(' ');
  const selectedProject = report?.projects?.find(item => item.id === project);
  return <div style={{overflowWrap:'anywhere'}}>
    <p>Use an offline copy. Set JARVIS_HOME to the base home. For a named profile, set JARVIS_PROFILE to the same name for review and import. NERVA_DATA must point to its actual data directory. Replace both placeholders with absolute paths in each command. Run this in the Nerva project. Save the JSON output in a new private file outside the project.</p>
    <code>{cli} review {roots} --with-projects --json</code>
    <p>Keep this report private. Omit <code>--with-projects</code> to leave Workshop project names out of the report.</p>
    <p>Open your own JSON report here. This tab reads it locally. Closing this panel clears the selection. Nothing runs automatically.</p>
    <input aria-label="Local review file" type="file" accept=".json,application/json" style={{maxWidth:'100%'}}
      onChange={event => { open(event.target.files?.[0]); event.target.value = ''; }} />
    {error && <p role="alert">Cannot read this review. Generate a fresh JSON report under 256 KiB with the command above.</p>}
    {report && <>
      <p role="status">{report.rows.length} shown of {report.total} · {chosen.length} selected
        {report.page && report.pages > 1 && <> · Page {report.page} of {report.pages}. Add --page N before --json to review another page.</>}</p>
      <button type="button" className="tool-btn" onClick={() => open()}>Clear review</button>
      {report.projects && <p><label>Workshop project <select aria-label="Workshop project" value={project} style={{maxWidth:'100%'}}
        onChange={event => {
          const next = event.target.value;
          chooseProject(next);
          select(current => current.filter(id => {
            const existing = report.rows.find(row => row.id === id)?.existingProject;
            return existing === undefined || existing === (next || null);
          }));
        }}>
        <option value="">No project</option>
        {report.projects.map(item => <option key={item.id} value={item.id}>{item.title} ({item.id})</option>)}
      </select></label></p>}
      {report.projects?.length === 0 && <p>This profile has no Workshop projects. To file these chats, create a project and generate a new review.</p>}
      {!report.projects && <p>To choose a Workshop project, generate a new report with <code>--with-projects</code>.</p>}
      <p>Long chats become separate numbered conversations of up to 100 visible text messages each. When you continue one, only that part's history carries over. Keep your Hermes copy and check it for private details. You can undo each untouched imported part separately. Reconnect tools and approve access separately. Jobs stay inactive.</p>
      {report.rows.map(({id, label, existingProject}, i) => <div key={i} style={{paddingBlock:6}}>
        {id && (existingProject === undefined || existingProject === (project || null)) ? <label><input type="checkbox" checked={chosen.includes(id)}
          onChange={e => select(e.target.checked ? [...chosen, id] : chosen.filter(v => v !== id))} /> <bdi>{label}</bdi></label>
          : <bdi>{label}{id && existingProject !== undefined && (existingProject
            ? ' · To finish, choose the original project (' + existingProject + ').'
            : ' · To finish, choose No project.')}</bdi>}
      </div>)}
      {chosen.length > 0 && <>
        <p>{subset ? 'This selection needs a new review. Run the command, save the JSON and open the new report. Choose the project again in that review.'
          : 'Check IDs and paths against your own review. Copy the command before stopping the destination hub. Run it with that profile offline. Save the returned IDs and hashes for undo.'}</p>
        <textarea readOnly aria-label="Next command" rows={5} style={{width:'100%',boxSizing:'border-box'}}
          onFocus={e => e.currentTarget.select()} value={subset
            ? `${cli} review ${roots} ${ids}${report.projects ? ' --with-projects' : ''} --json`
            : `${cli} apply ${roots}${report.page ? ' --page ' + report.page : ''} ${ids}${selectedProject ? ' --project=' + selectedProject.id : ''} --confirm ${selectedProject?.hash ?? report.hash}`} />
      </>}
    </>}
  </div>;
}

export function HermesReview() {
  const [open, show] = useState(false);
  return <div style={{marginBlock:8}}>
    <button type="button" className="tool-btn" aria-expanded={open} onClick={() => show(!open)}>Move chats from Hermes</button>
    {open && <ReviewFile />}
  </div>;
}
