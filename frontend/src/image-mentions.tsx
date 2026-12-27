/* H522: the pictures a message names. A path or a web address written in the message is offered as
   a button. The page finds them by itself and tells nobody; only the click asks the hub to open that
   one, and the picture then goes through the same review as a chosen file. */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { apiFetchOnce } from './api/client';
import type { useComposerImages } from './composer-images';
import { defineStrings, pick } from './frame/strings';

export type ImageMention = { reference: string; kind: 'path' | 'url' };
const MAX_SCAN = 8192, MAX_OFFERED = 8;
const ENDING = /\.(?:png|jpe?g|gif|webp|bmp|tiff?|avif)$/i;
const isPlace = (text: string) => /[\\/]/.test(text) && ENDING.test(text);

/** An address without the sentence's own full stop or closing bracket; a bracket it opened stays. */
function withoutEnd(address: string): string {
  const open: Record<string, string> = { ')': '(', ']': '[', '}': '{' };
  const left: Record<string, number> = {};
  for (const letter of address) left[letter] = (left[letter] || 0) + 1;
  let end = address.length;
  for (; end; end--) {
    const last = address[end - 1];
    if (!/[.,;:!?]/.test(last) && !(open[last] && left[last] > (left[open[last]] || 0))) break;
    left[last]--;
  }
  return address.slice(0, end);
}

/** The picture files and picture addresses *text* names, in its order. Code blocks are left out. */
export function imageMentions(text: string): ImageMention[] {
  let rest = text.slice(0, MAX_SCAN).replace(/```[\s\S]*?(?:```|$)/g, block => ' '.repeat(block.length));
  const found: Array<ImageMention & { at: number }> = [];
  const take = (at: number, reference: string, kind: ImageMention['kind']) => {
    if (!found.some(item => item.reference === reference)) found.push({ at, reference, kind });
  };
  const blank = (at: number, length: number) => { rest = rest.slice(0, at) + ' '.repeat(length) + rest.slice(at + length); };
  // What `@file:` and `@url:` name is attached by the hub already.
  for (const match of [...rest.matchAll(/@(?:file|url|diff):(?:"[^"\n]*"|\S*)/g)]) blank(match.index, match[0].length);
  for (const match of [...rest.matchAll(/https?:\/\/[^\s<>"'`“”„]+/gi)]) {
    blank(match.index, match[0].length);
    const address = withoutEnd(match[0]);
    try { if (ENDING.test(new URL(address).pathname)) take(match.index, address, 'url'); } catch { /* no address */ }
  }
  for (const match of [...rest.matchAll(/"([^"\n]{3,1024})"|'([^'\n]{3,1024})'|`([^`\n]{3,1024})`|[“„]([^“”„\n]{3,1024})[”“]/g)]) {
    const quoted = (match[1] || match[2] || match[3] || match[4]).trim();
    if (!isPlace(quoted) || /^\w+:\/\/(?!\/)/.test(quoted)) continue;
    blank(match.index, match[0].length);
    take(match.index, quoted, 'path');
  }
  for (const match of [...rest.matchAll(/[^\s<>"'`|*?]+/g)]) {
    const word = match[0].replace(/^[([{,;]+/, '').replace(/[)\]},.;:!?]+$/, '');
    if (isPlace(word) && !/^(?!file:\/\/\/)[a-z][\w+.-]+:\/\//i.test(word) && word.length <= 1024) take(match.index, word, 'path');
  }
  return found.sort((a, b) => a.at - b.at).slice(0, MAX_OFFERED).map(({ reference, kind }) => ({ reference, kind }));
}

const MENTION_STRINGS = defineStrings({
  en: {
    title: 'Your message names images. None was opened.', attach: 'Attach', path: 'a file on Nerva’s computer',
    url: 'Nerva downloads it from this address', busy: 'Opening…', failed: 'The image could not be opened.',
  },
  ro: {
    title: 'Mesajul numește imagini. Nu s-a deschis niciuna.', attach: 'Atașează', path: 'un fișier de pe calculatorul Nervei',
    url: 'Nerva o descarcă de la această adresă', busy: 'Se deschide…', failed: 'Imaginea nu a putut fi deschisă.',
  },
});
const strings = (ro: boolean) => pick(MENTION_STRINGS, ro ? 'ro' : 'en');

/** The picture as a file, the same one each time, so it is never attached twice. */
function asFile(name: string, dataUri: string): File {
  const [head, body] = dataUri.split(',', 2);
  const type = /^data:(image\/(?:png|jpeg|gif|webp));base64$/.exec(head)?.[1];
  if (!type || !body) throw new Error('invalid image');
  return new File([Uint8Array.from(atob(body), letter => letter.charCodeAt(0))], name, { type, lastModified: 0 });
}

export function ImageMentions({ text, draft, scope, disabled, ro }: {
  text: string; draft: ReturnType<typeof useComposerImages>; scope: string; disabled: boolean; ro: boolean;
}) {
  const s = strings(ro);
  const mentions = useMemo(() => imageMentions(text), [text]);
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState<Record<string, string>>({});
  /** Which staged image each reference became: the button is back once that image is removed. */
  const [became, setBecame] = useState<Record<string, string>>({});
  const now = useRef(scope); now.current = scope;
  useEffect(() => { setBusy(null); setFailed({}); setBecame({}); }, [scope]);
  const offered = mentions.filter(item => !draft.images.some(image => image.identity === became[item.reference]));
  if (!offered.length || disabled) return null;
  const open = async (reference: string) => {
    if (busy !== null) return;
    setBusy(reference); setFailed(current => ({ ...current, [reference]: '' }));
    let why = '';
    try {
      const response = await apiFetchOnce('/api/chat/attachments/named-image', { method: 'POST', admin: true, body: { reference } });
      const answer = await response.json() as { name?: unknown; image?: unknown; detail?: unknown };
      if (!response.ok) { why = typeof answer.detail === 'string' ? answer.detail.slice(0, 300) : s.failed; throw new Error(why); }
      const file = asFile(String(answer.name).slice(0, 200), String(answer.image));
      if (now.current !== scope) return;      // another chat or agent was opened meanwhile
      draft.addFiles([file]);
      setBecame(current => ({ ...current, [reference]: draft.identityOf(file) }));
    } catch { if (now.current === scope) setFailed(current => ({ ...current, [reference]: why || s.failed })); }
    finally { if (now.current === scope) setBusy(null); }
  };
  return <div className="n-composer__staged" data-staged="image-mentions" role="group" aria-label={s.title}>
    <p>{s.title}</p>
    {offered.map(({ reference, kind }) => <div key={reference} style={{ overflowWrap: 'anywhere' }}>
      <button type="button" className="tool-btn" disabled={busy !== null} onClick={() => { void open(reference); }}>{s.attach} {reference}</button>
      {' '}<small>{busy === reference ? s.busy : s[kind]}</small>
      {failed[reference] && <p role="alert">{failed[reference]}</p>}
    </div>)}
  </div>;
}
