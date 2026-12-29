/* What this tab's preview shows, kept for the tab: a refresh, another page of the app or a restart of the hub does
   not lose it. Only where to look, never what was seen. */
export interface RememberedPage { id: string; hubRun: string; title: string; address: string; addressCut: boolean }
export interface RememberedFile { root: string; path: string; label: string }
export interface Remembered { open: boolean; page: RememberedPage | null; file: RememberedFile | null; asked: number | null }

const KEY = 'nerva.preview';
const NOTHING: Remembered = { open: false, page: null, file: null, asked: null };
const text = (v: unknown, limit: number) => (typeof v === 'string' ? v.slice(0, limit) : '');

export function remembered(): Remembered {
  try {
    const raw = JSON.parse(sessionStorage.getItem(KEY) || '{}') as Record<string, any>;
    const page = raw.page && typeof raw.page.id === 'string' ? { id: text(raw.page.id, 40), hubRun: text(raw.page.hubRun, 64),
      title: text(raw.page.title, 200), address: text(raw.page.address, 2_000), addressCut: raw.page.addressCut === true } : null;
    const file = raw.file && typeof raw.file.root === 'string' && typeof raw.file.path === 'string'
      ? { root: text(raw.file.root, 32), path: text(raw.file.path, 4_096), label: text(raw.file.label, 200) } : null;
    return { open: raw.open === true, page, file, asked: Number.isSafeInteger(raw.asked) && raw.asked > 0 ? raw.asked : null };
  } catch { return NOTHING; }
}

export function remember(change: Partial<Remembered>): void {
  try { sessionStorage.setItem(KEY, JSON.stringify({ ...remembered(), ...change })); } catch { /* it lasts as long as this page */ }
}
