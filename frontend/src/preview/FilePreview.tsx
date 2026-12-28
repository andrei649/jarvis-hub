/* A file of an approved folder, shown in the page (H216): text as text, a picture, sound or video as itself. The hub
   decides what may be read and tells the kind by the content (agents/core/file_browser.py). The file is looked at
   again every few seconds: a changed one is shown anew, and one that was open while the hub stopped comes back by
   itself when the hub does. */
import React, { useEffect, useRef, useState } from 'react';
import { apiGetBlob } from '../api/client';
import { usePolled } from '../signals/poll';
import './preview.css';

export const FILE_MS = 5_000;
export interface FileTarget { root: string; path: string; label: string }
interface FileView { path: string; size: number; modified: number; text: string | null; truncated: boolean; media: string }

const MEDIA = /^(?:image\/(?:png|jpeg|gif|webp|avif)|audio\/(?:wav|mpeg|mp4|ogg|flac)|video\/(?:mp4|webm))$/;
const query = (target: FileTarget) => new URLSearchParams({ root: target.root, path: target.path }).toString();

function parseFile(raw: unknown): FileView {
  const file = raw as Record<string, unknown> | null;
  if (!file || typeof file.path !== 'string') throw new Error('malformed');
  return { path: file.path, size: Number(file.size) || 0, modified: Number(file.modified) || 0,
    text: typeof file.text === 'string' ? file.text : null, truncated: file.truncated === true,
    media: typeof file.media === 'string' && MEDIA.test(file.media) ? file.media : '' };
}

export function humanSize(n: number | undefined): string {
  if (n == null) return '';
  if (n < 1024) return `${n} B`;
  const units = ['KiB', 'MiB', 'GiB'];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
  return `${v.toFixed(1)} ${units[i]}`;
}

/** The bytes as an object URL (an <img> cannot send the owner's credential), one for each version of the file. */
function Media({ target, file, answering, checkedAt }: { target: FileTarget; file: FileView; answering: boolean; checkedAt: number | null }) {
  const version = `${target.root} ${file.path} ${file.size} ${file.modified}`;
  const [shown, setShown] = useState({ url: '', version: '' });
  const [failed, setFailed] = useState(false);
  const [unplayable, setUnplayable] = useState('');
  const url = useRef('');
  const again = failed ? checkedAt : 0;
  useEffect(() => {
    if (!answering || shown.version === version) return undefined;
    let live = true;
    apiGetBlob(`/api/files/media?${query(target)}`, { admin: true }).then((blob) => {
      if (!live) return;
      if (url.current) URL.revokeObjectURL(url.current);
      url.current = URL.createObjectURL(new Blob([blob], { type: file.media }));
      setFailed(false);
      setShown({ url: url.current, version });
    }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [version, answering, again]);  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { if (url.current) URL.revokeObjectURL(url.current); url.current = ''; }, []);
  if (failed && shown.version !== version) return <p role="status" className="n-preview__note">The file could not be loaded. It is asked for again.</p>;
  if (!shown.url) return <p role="status">Loading…</p>;
  if (unplayable === shown.version) return <p role="status" className="n-preview__note">This browser cannot show the file. Download it to open it.</p>;
  const broken = () => setUnplayable(shown.version);
  const kind = file.media.split('/')[0];
  return (
    <div className="n-preview__media">
      {kind === 'image' ? <img src={shown.url} alt={file.path} onError={broken} />
        : kind === 'audio' ? <audio key={shown.url} src={shown.url} controls aria-label={file.path} onError={broken} />
          : <video key={shown.url} src={shown.url} controls aria-label={file.path} onError={broken} />}
    </div>
  );
}

export function FilePreview({ target }: { target: FileTarget }) {
  const reading = usePolled<FileView>(`/api/files/read?${query(target)}`, { admin: true, intervalMs: FILE_MS, parse: parseFile });
  const file = reading.value;
  const answering = reading.state === 'live' || reading.state === 'stale';
  const refused = reading.state === 'refused' || (reading.state === 'unknown' && reading.reason === 'http' && (reading.status ?? 599) <= 500);
  if (refused) {
    return (
      <p role="status" className="n-preview__note n-preview__note--warn" data-file-state="refused">
        {reading.status === 404 ? 'The file is not there any more.' : 'The hub does not show this file.'}</p>
    );
  }
  if (!file) return <p role="status" data-file-state={reading.reason === 'checking' ? 'loading' : 'hub-silent'}>{reading.reason === 'checking' ? 'Loading…' : 'Nerva does not answer. The preview asks again by itself.'}</p>;
  return (
    <div className="n-preview__page" data-file-state={answering ? 'shown' : 'hub-silent'}>
      {!answering && <p role="status" className="n-preview__note n-preview__note--warn">Nerva does not answer. The preview asks again by itself. This is the file as it was last.</p>}
      <p className="n-preview__address">{file.path} · {humanSize(file.size)}{file.truncated && file.text !== null ? ' · first 256 KiB' : ''}</p>
      {file.media ? <Media target={target} file={file} answering={answering} checkedAt={reading.checkedAt} />
        : file.text === null ? <p>binary file · download it to open</p>
          : <pre className="n-preview__file" tabIndex={0} aria-label={file.path}>{file.text}</pre>}
    </div>
  );
}
