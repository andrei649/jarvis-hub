/** Web Locks and BroadcastChannel for jsdom, which has neither: several claims in one test stand
 *  for several windows of one browser. */
interface Held { name: string; steal: (reason: unknown) => void }
interface Waiting { name: string; grant: () => void }

export function fakeWindows() {
  let held: Held[] = [];
  let waiting: Waiting[] = [];
  const next = (name: string) => {
    if (held.some(lock => lock.name === name)) return;
    const index = waiting.findIndex(entry => entry.name === name);
    if (index >= 0) waiting.splice(index, 1)[0].grant();
  };
  const locks = {
    request(name: string, options: LockOptions, callback: (lock: unknown) => unknown) {
      return new Promise((resolve, reject) => {
        const grant = () => {
          const lock: Held = { name, steal: reject };
          held.push(lock);
          void Promise.resolve().then(() => callback({ name })).then(resolve, reject).finally(() => {
            if (!held.includes(lock)) return;
            held = held.filter(other => other !== lock);
            next(name);
          });
        };
        const taken = held.filter(lock => lock.name === name);
        if (options.steal) {
          held = held.filter(lock => lock.name !== name);
          for (const lock of taken) lock.steal(new DOMException('stolen', 'AbortError'));
          grant();
        } else if (!taken.length) grant();
        else if (options.ifAvailable) void Promise.resolve(callback(null)).then(resolve, reject);
        else {
          const entry = { name, grant };
          waiting.push(entry);
          options.signal?.addEventListener('abort', () => {
            waiting = waiting.filter(other => other !== entry);
            reject(new DOMException('aborted', 'AbortError'));
          });
        }
      });
    },
  };
  const channels = new Set<Channel>();
  class Channel {
    onmessage: ((event: { data: unknown }) => void) | null = null;
    constructor(readonly name: string) { channels.add(this); }
    postMessage(data: unknown) {
      const copy = JSON.parse(JSON.stringify(data));
      heard.push({ name: this.name, data: copy });
      for (const other of channels) if (other !== this && other.name === this.name)
        setTimeout(() => { if (channels.has(other)) other.onmessage?.({ data: copy }); }, 0);
    }
    close() { channels.delete(this); }
  }
  const heard: Array<{ name: string; data: any }> = [];
  return { locks, Channel, heard, owners: () => held.length };
}

export function installWindows() {
  const windows = fakeWindows();
  Object.defineProperty(navigator, 'locks', { configurable: true, value: windows.locks });
  const before = globalThis.BroadcastChannel;
  (globalThis as any).BroadcastChannel = windows.Channel;
  return { ...windows, remove: () => {
    delete (navigator as any).locks;
    (globalThis as any).BroadcastChannel = before;
  } };
}
