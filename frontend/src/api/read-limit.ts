/* AUD-15: a read is given up after this long, the end of its answer included, so that a hub which stops
   answering shows as an error and not as a page that loads for ever. A write has no limit of its own: it may
   be done already, and a worried owner would send it again. An event stream has none either. */

export const READ_LIMIT_MS = 30_000;
/** Reads the hub may honestly work on for longer: it asks other programs, goes through a whole log, takes the
    text out of a document or packs a file. */
const SLOW_READ = /\/api\/(?:[a-z-]+\/)*(?:doctor|export)\b|\/api\/(?:[a-z-]+\/)*audit\/verify\b|\/api\/models\/local\b|\/api\/artifacts\/[^/?]+\/text\b|[?&]include_models=true\b/;
const SLOW_READ_LIMIT_MS = 180_000;
export const readLimit = (path: string): number => (SLOW_READ.test(path) ? SLOW_READ_LIMIT_MS : READ_LIMIT_MS);

/** Whether *error* says that the time of a read was over. */
export const isLate = (error: unknown): boolean => (error as { name?: unknown } | null)?.name === 'TimeoutError';

/** One time limit. `signal` stops the request when the time is over or when the caller's own signal stops. */
function clock(limit: number, own?: AbortSignal | null) {
  const control = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let giveUp!: (reason: unknown) => void;
  // Raced with the work: what a browser says of a body it stopped reading is an abort, not that time was over.
  const late = new Promise<never>((_, reject) => { giveUp = reject; });
  late.catch(() => {});
  const stop = () => clearTimeout(timer);
  const byCaller = () => { stop(); control.abort(own!.reason); };
  if (own?.aborted) byCaller();
  else own?.addEventListener('abort', byCaller, { once: true });
  return {
    signal: control.signal,
    late,
    start() {
      stop();
      if (control.signal.aborted) return;
      timer = setTimeout(() => {
        const reason = new DOMException(`The hub did not answer within ${Math.round(limit / 1000)} seconds`, 'TimeoutError');
        giveUp(reason);
        control.abort(reason);
      }, limit);
    },
    stop,
    /** Nothing more is read: the caller's signal is let go too. */
    end() { stop(); own?.removeEventListener('abort', byCaller); },
  };
}

/** Do a whole read, the use of its answer included, within *limit*. */
export async function inTime<T>(work: (signal: AbortSignal) => Promise<T>, limit = READ_LIMIT_MS, own?: AbortSignal | null): Promise<T> {
  const time = clock(limit, own);
  time.start();
  try { return await Promise.race([work(time.signal), time.late]); }
  finally { time.end(); }
}

const BODY = new Set<PropertyKey>(['json', 'text', 'blob', 'arrayBuffer', 'bytes', 'formData']);

/** The bytes of an answer; each part that arrives begins the time again. */
async function parts(response: Response, arrived: () => void): Promise<Blob> {
  if (!response.body?.getReader) return response.blob();
  const reader = response.body.getReader();
  const chunks: Uint8Array<ArrayBuffer>[] = [];
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return new Blob(chunks, { type: response.headers.get('Content-Type') || '' });
    chunks.push(value as Uint8Array<ArrayBuffer>);
    arrived();
  }
}

/** `fetch` for a read whose answer its caller uses later. How long the limit counts:
    - `end`: until the caller has read the answer to its end;
    - `start`: until the answer begins, for a file on its way to disk. A refusal counts to its end;
    - `quiet`: until the end too, but the parts of a `blob()` that still arrive begin the time again. */
export function fetchInTime(url: string, init: RequestInit = {}, limit = READ_LIMIT_MS, until: 'end' | 'start' | 'quiet' = 'end'): Promise<Response> {
  const time = clock(limit, init.signal);
  const sent = fetch(url, { ...init, signal: time.signal });
  time.start();
  const answer = Promise.resolve(sent).then((response) => {
    if (!response || (until === 'start' && response.ok)) { time.stop(); return response; }
    return new Proxy(response, {
      get(target, key) {
        const value = Reflect.get(target, key, target) as unknown;
        if (typeof value !== 'function') return value;
        if (!BODY.has(key)) return value.bind(target);
        return (...given: unknown[]) => {
          const read = key === 'blob' && until === 'quiet' ? parts(target, time.start) : value.apply(target, given);
          return Promise.race([read, time.late]).finally(time.end);
        };
      },
    });
  }, (error) => { time.end(); throw error; });
  return Promise.race([answer, time.late]);
}
