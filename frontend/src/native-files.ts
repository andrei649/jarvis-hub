/* The save dialog of the owner's own system, and reading a chosen or pasted file into the page (H184).

   `saveAs` asks where first, while the click still counts, and streams the file there: what arrives
   short, or breaks off, is thrown away and the file that was there stays. A browser without that
   dialog (Firefox, Safari, an address without HTTPS) keeps its own download. `readDataUrl` is how a
   file becomes base64: one larger than the limit is refused before a byte of it is read. */

export type Saved = 'saved' | 'handed_over' | 'cancelled';
type Writer = { write(data: Blob | BufferSource): Promise<void>; close(): Promise<void>; abort?(): Promise<void> };
type Picker = (options: { suggestedName: string; types?: { description: string; accept: Record<string, string[]> }[] }) => Promise<{ createWritable(): Promise<Writer> }>;

/** A name for a file of the owner's computer: no path, no invisible or direction-changing sign, and
 *  none of the names Windows keeps for devices. The ending is kept. */
export function safeFileName(name: string): string {
  // eslint-disable-next-line no-control-regex
  const flat = String(name || '').replace(/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]/g, '')
    .replace(/[\\/:*?"<>|]/g, '_').replace(/^[. ]+|[. ]+$/g, '');
  const named = /^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(flat) ? `_${flat}` : flat;
  const ending = /\.[A-Za-z0-9]{1,12}$/.exec(named)?.[0] || '';
  return (named.length > 180 ? named.slice(0, 180 - ending.length) + ending : named) || 'file';
}

function handOver(blob: Blob, name: string): Saved {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url; link.download = name; link.rel = 'noopener';
  document.body.appendChild(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return 'handed_over';
}

async function pour(source: Response | Blob, writer: Writer): Promise<void> {
  if (source instanceof Blob || !source.body?.getReader) {
    await writer.write(source instanceof Blob ? source : await source.blob());
    return;
  }
  const said = source.headers.get('Content-Encoding') ? null : source.headers.get('Content-Length');
  const reader = source.body.getReader();
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    await writer.write(value as Uint8Array<ArrayBuffer>);
  }
  if (said !== null && Number(said) !== size) throw new Error('the file did not arrive whole');
}

/** Ask where to save, then load and write. `load` runs only when the owner chose a place. */
export async function saveAs(name: string, load: () => Promise<Response | Blob>,
  types?: { description: string; accept: Record<string, string[]> }[]): Promise<Saved> {
  const suggestedName = safeFileName(name);
  const picker = (globalThis as { showSaveFilePicker?: Picker }).showSaveFilePicker;
  let place: { createWritable(): Promise<Writer> } | null = null;
  if (typeof picker === 'function') {
    try { place = await picker({ suggestedName, ...(types && { types }) }); } catch (error) {
      if ((error as DOMException)?.name === 'AbortError') return 'cancelled';
      // Not allowed here (a frame, a click too long ago): the browser's own download is still there.
    }
  }
  const source = await load();
  if (!place) return handOver(source instanceof Blob ? source : await source.blob(), suggestedName);
  const writer = await place.createWritable();
  try { await pour(source, writer); } catch (error) {
    await writer.abort?.().catch(() => {});
    throw error;
  }
  await writer.close();
  return 'saved';
}

/** The largest file the page turns into base64 by itself; a caller whose route takes less says so. */
export const MAX_DATA_URL_BYTES = 64 * 1024 * 1024;

export class FileTooLarge extends Error {
  constructor(limit: number) { super(`the file is larger than ${Math.floor(limit / (1024 * 1024)) || '<1'} MiB`); this.name = 'FileTooLarge'; }
}

export function readDataUrl(file: Blob, limit = MAX_DATA_URL_BYTES): Promise<string> {
  if (file.size > limit) return Promise.reject(new FileTooLarge(limit));
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => (typeof reader.result === 'string' && reader.result.startsWith('data:')
      ? resolve(reader.result) : reject(new Error('the file could not be read')));
    reader.onerror = () => reject(new Error('the file could not be read'));
    reader.readAsDataURL(file);
  });
}

/** The bytes alone, without the `data:` in front. */
export const readBase64 = (file: Blob, limit?: number): Promise<string> =>
  readDataUrl(file, limit).then((url) => url.slice(url.indexOf(',') + 1));

const ENDINGS: Record<string, string> = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'image/webp': 'webp' };

/** The files of a paste. A copied picture comes without a name of its own ("image.png"): it gets the time. */
export function pastedFiles(data: DataTransfer | null, now = new Date()): File[] {
  const two = (n: number) => String(n).padStart(2, '0');
  const at = `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())} ${two(now.getHours())}.${two(now.getMinutes())}.${two(now.getSeconds())}`;
  return Array.from(data?.files || []).map((file) => (ENDINGS[file.type] && (!file.name || /^image\.\w+$/i.test(file.name))
    ? new File([file], `pasted ${at}.${ENDINGS[file.type]}`, { type: file.type }) : file));
}

