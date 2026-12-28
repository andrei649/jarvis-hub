import React, { useEffect, useState } from 'react';
import { appUrl } from '../base-path';
import { imageOrigin, type ImageOrigin } from '../api/images';
import { showDateTime } from '../clock';

const small = { fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere' } as const;
const plain = (value: unknown) => typeof value === 'object' ? JSON.stringify(value) : String(value);

/** How a picture was made, read when it is opened: the words, the service, the sources, the approval. */
export function ImageOriginDetails({ task, artifact, onSource }: { task?: number; artifact?: string; onSource?: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const [followed, setFollowed] = useState<string | null>(null);
  const [origin, setOrigin] = useState<ImageOrigin | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => { setFollowed(null); }, [task, artifact]);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setOrigin(null); setFailed(false);
    imageOrigin(followed ? { artifact: followed } : artifact ? { artifact } : { task: task! }, controller.signal)
      .then(value => { if (!controller.signal.aborted) setOrigin(value); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [open, followed, task, artifact]);
  const rows: [string, React.ReactNode][] = origin ? [
    ['Words', origin.prompt], ['Made', origin.where && `${origin.where === 'local' ? 'on this computer' : 'by a service'}${origin.provider ? ` · ${origin.provider}` : ''}`],
    ['Model', origin.model],
    ['Settings', Object.entries(origin.options).map(([name, value]) => `${name} ${plain(value)}`).join(' · ')],
    ['Made from', origin.sources.length > 0 && origin.sources.map((source, index) => <div key={source.id || source.url || index}>
      {source.id ? <button className="tool-btn" type="button" onClick={() => { setFollowed(source.id!); onSource?.(source.id!); }}>{source.id}</button> : source.url}
      {source.sha256 && ` · SHA-256 ${source.sha256}`}</div>)],
    ['Asked for', origin.asked_at && `${showDateTime(origin.asked_at)}${origin.asked_by ? ` · ${origin.asked_by}` : ''}`],
    ['Approved', origin.approved_at && `${showDateTime(origin.approved_at)} · ${origin.approved_by}`],
    ['Finished', origin.made_at && showDateTime(origin.made_at)],
    ['Picture', origin.artifact_id && `${origin.artifact_id} · SHA-256 ${origin.sha256}`],
  ] : [];
  return <details open={open} onToggle={event => setOpen((event.target as HTMLDetailsElement).open)} style={small}>
    <summary>How this was made</summary>
    {failed && <p role="alert">This could not be read. Close it and open it again.</p>}
    {open && !origin && !failed && <p>Reading…</p>}
    {origin && <>
      {followed && <p>Source picture {followed} · <button className="tool-btn" type="button" onClick={() => setFollowed(null)}>Back</button></p>}
      {origin.note && <p>{origin.note}</p>}
      <dl>{rows.filter(([, value]) => value).map(([name, value]) => <React.Fragment key={name}>
        <dt style={{ color: 'var(--ink-2)' }}>{name}</dt><dd style={{ margin: '0 0 6px', whiteSpace: 'pre-wrap' }}>{value}</dd></React.Fragment>)}</dl>
      {origin.task_id && <a href={appUrl('/v2/console/images?image_task=' + origin.task_id)}>Open task {origin.task_id}</a>}
    </>}
  </details>;
}
