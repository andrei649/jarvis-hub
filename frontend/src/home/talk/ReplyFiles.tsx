/* H580 — the files a reply handed over, under the reply (and under a scheduled run).

   The hub keeps a copy of each and names it on the end frame (`attachments`), on a reopened chat's
   messages and on a job's run; the bytes come from GET /api/chat/attachments/{id}, to the owner.
   A picture is drawn, a sound and a video play when asked for, and every file can be saved. Only
   the types listed here are ever drawn; anything else is a name, a size and Save. */
import React, { useEffect, useRef, useState } from 'react';
import { apiGetBlob } from '../../api/client';
import { TALK_STRINGS } from './strings';

export interface ReplyFile { readonly id: string; readonly name: string; readonly mime: string; readonly size: number }

const IMAGES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
const SOUNDS = ['audio/mpeg', 'audio/wav', 'audio/x-wav', 'audio/ogg', 'audio/mp4', 'audio/webm', 'audio/flac'];
const VIDEOS = ['video/mp4', 'video/webm', 'video/ogg'];
/** A larger picture waits for a click, so a chat full of them does not load at once. */
const DRAWN_AT_ONCE = 5 * 1024 * 1024;

/** The files of an end frame, a stored message or a run; anything malformed is left out. */
export function replyFiles(value: unknown): ReplyFile[] {
  return (Array.isArray(value) ? value : []).filter((file): file is ReplyFile => !!file && typeof file === 'object'
    && typeof file.id === 'string' && /^at-[0-9a-f]{32}$/.test(file.id) && typeof file.name === 'string' && !!file.name
    && typeof file.mime === 'string' && Number.isInteger(file.size) && file.size >= 0)
    .map(({ id, name, mime, size }) => ({ id, name, mime, size }));
}

export function fileNotes(value: unknown): string[] {
  return (Array.isArray(value) ? value : []).filter((note): note is string => typeof note === 'string' && !!note.trim());
}

export const sizeWords = (size: number): string => size < 1024 ? `${size} B`
  : size < 1024 * 1024 ? `${Math.round(size / 1024)} KB` : `${(size / (1024 * 1024)).toFixed(1)} MB`;

type Words = { readonly [key in 'fileSave' | 'fileShow' | 'fileGone' | 'fileFailed' | 'fileUndrawable']: string };

const kindOf = (mime: string) => IMAGES.includes(mime) ? 'image' : SOUNDS.includes(mime) ? 'sound' : VIDEOS.includes(mime) ? 'video' : 'file';

function File({ file, words }: { file: ReplyFile; words: Words }) {
  const [url, setUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');
  const held = useRef<{ blob: Blob; url: string } | null>(null);
  const mounted = useRef(true);
  const kind = kindOf(file.mime);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; if (held.current) URL.revokeObjectURL(held.current.url); held.current = null; };
  }, []);
  const load = async (): Promise<string | null> => {
    if (held.current) return held.current.url;
    setBusy(true); setProblem('');
    try {
      const bytes = await apiGetBlob(`/api/chat/attachments/${encodeURIComponent(file.id)}`, { admin: true });
      if (!mounted.current) return null;
      // The type is one of the lists above, never what the file's content would be sniffed as.
      const blob = new Blob([bytes], { type: kind === 'file' ? 'application/octet-stream' : file.mime });
      held.current = { blob, url: URL.createObjectURL(blob) };
      return held.current.url;
    } catch (error) {
      if (mounted.current) setProblem((error as { status?: number })?.status === 404 ? words.fileGone : words.fileFailed);
      return null;
    } finally { if (mounted.current) setBusy(false); }
  };
  const show = async () => { const loaded = await load(); if (loaded) setUrl(loaded); };
  const save = async () => {
    const loaded = await load();
    if (!loaded) return;
    const link = document.createElement('a');
    link.href = loaded; link.download = file.name; link.rel = 'noopener';
    document.body.appendChild(link); link.click(); link.remove();
  };
  const atOnce = kind === 'image' && file.size <= DRAWN_AT_ONCE;
  useEffect(() => { if (atOnce) void show(); }, [file.id]);  // eslint-disable-line react-hooks/exhaustive-deps
  const undrawable = () => { setUrl(null); setProblem(words.fileUndrawable); };
  return <li className="n-file" data-file={kind}>
    {url && kind === 'image' && <img src={url} alt={file.name} onError={undrawable} />}
    {url && kind === 'sound' && <audio src={url} controls aria-label={file.name} onError={undrawable} />}
    {url && kind === 'video' && <video src={url} controls aria-label={file.name} onError={undrawable} />}
    <div className="n-file__line">
      <span className="n-file__name">{file.name}</span><span>{sizeWords(file.size)}</span>
      {kind !== 'file' && !url && !problem && !(atOnce && busy) && <button type="button" className="n-btn" disabled={busy} aria-label={`${words.fileShow} ${file.name}`}
        onClick={() => void show()}>{words.fileShow}</button>}
      <button type="button" className="n-btn" disabled={busy} aria-label={`${words.fileSave} ${file.name}`} onClick={() => void save()}>{words.fileSave}</button>
    </div>
    {problem && <p role="status">{problem}</p>}
  </li>;
}

export function ReplyFiles({ files, notes = [], lang }: { files?: readonly ReplyFile[]; notes?: readonly string[]; lang?: string }) {
  if (!files?.length && !notes.length) return null;
  const words = TALK_STRINGS[lang === 'ro' ? 'ro' : 'en'];
  return <div className="n-files" role="group" aria-label={words.filesTitle}>
    {!!files?.length && <ul>{files.map(file => <File key={file.id} file={file} words={words} />)}</ul>}
    {notes.map(note => <p key={note} className="n-turn__warn">{note}</p>)}
  </div>;
}
