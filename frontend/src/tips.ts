/* H663 — Nerva points at a part of itself that is easy to miss, one short note at a time.

   What may be shown is a fixed catalogue: every tip has a list of named places (pointer.tsx,
   POINTER_ANCHORS) and stands beside the first one that is on the screen; without one it is passed
   over. The walk goes round the whole catalogue from the tip shown last, so what is on the screen
   changes which tips can be shown, never their order. At most one tip every six hours; a tip that the
   owner closed never comes back in this browser. The record is kept in the browser: losing it only
   shows a tip again. pointer.tsx draws the tip and decides when nobody is disturbed. */
import { basePath } from './base-path';
import { fmt, type Lang } from './frame/strings';
import type { PointerAnchor } from './pointer';
import { chordOf, displayChord, loadOverrides } from './shortcuts';

export interface Tip { readonly id: string; readonly anchors: readonly PointerAnchor[]; readonly text: { readonly en: string; readonly ro: string } }

export const TIPS: readonly Tip[] = [
  { id: 'find', anchors: ['console'], text: {
    en: '{find} finds any page, command, conversation or project. Type a few letters.',
    ro: '{find} găsește orice pagină, comandă, conversație sau proiect. Scrie câteva litere.' } },
  { id: 'decisions', anchors: ['decisions', 'mode.autonomy'], text: {
    en: 'What Nerva may not do alone waits for your yes under Work → Decisions.',
    ro: 'Ce nu poate face Nerva singură așteaptă acordul tău la Lucru → Decizii.' } },
  { id: 'steer', anchors: ['composer'], text: {
    en: 'While an answer is being made, you can type a correction here and press Steer, or stop it.',
    ro: 'Cât se scrie un răspuns, poți scrie aici o corectură și apeși Ghidează, sau îl poți opri.' } },
  { id: 'memory', anchors: ['mode.memory'], text: {
    en: 'Memory shows what Nerva keeps about you. You can correct or remove it there.',
    ro: 'Memorie arată ce păstrează Nerva despre tine. Acolo poți corecta sau elimina.' } },
  { id: 'jobs', anchors: ['mode.autonomy'], text: {
    en: 'Work → Scheduled jobs: Nerva can do something at a set time and bring you the result.',
    ro: 'Lucru → Sarcini programate: Nerva poate face ceva la o oră fixă și îți aduce rezultatul.' } },
  { id: 'aside', anchors: ['composer'], text: {
    en: 'Start with /btw to ask a side question that does not become part of the conversation.',
    ro: 'Începe cu /btw ca să pui o întrebare separată, care nu intră în conversație.' } },
  { id: 'agents', anchors: ['mode.agents'], text: {
    en: 'Every agent has a page of its own, with its model and what it did lately.',
    ro: 'Fiecare agent are pagina lui, cu modelul și cu ce a făcut în ultima vreme.' } },
  { id: 'record', anchors: ['mode.trust'], text: {
    en: 'Trust holds the record of what the agents did, and your permissions.',
    ro: 'Încredere ține registrul a ceea ce au făcut agenții și permisiunile tale.' } },
  { id: 'telegram', anchors: ['mode.interop'], text: {
    en: 'Connect → Channels lets you write to Nerva from Telegram.',
    ro: 'Conexiuni → Canale îți permite să îi scrii Nervei din Telegram.' } },
  { id: 'look', anchors: ['mode.admin'], text: {
    en: 'Settings → Personalisation changes the colours, the letters and the density. It also turns these tips off.',
    ro: 'Setări → Personalizare schimbă culorile, literele și densitatea. Tot acolo se opresc și aceste sfaturi.' } },
  { id: 'backup', anchors: ['mode.admin'], text: {
    en: 'Settings → Backup keeps a copy of Nerva that you can restore later.',
    ro: 'Setări → Copie de rezervă păstrează o copie a Nervei pe care o poți restaura mai târziu.' } },
];

/** The words of a tip, with the key that opens the search in this browser. */
export const tipWords = (tip: Tip, lang: Lang): string => fmt(tip.text[lang], { find: displayChord(chordOf(loadOverrides(), 'session.palette')) });

export const TIP_COOLDOWN_MS = 6 * 60 * 60 * 1000;

interface Ledger { last: string; at: number; closed: string[] }
const keyNow = () => 'hud.tips.v1:' + (basePath() || '/');
let memory: { key: string; ledger: Ledger } | null = null;      // where the browser keeps nothing

function read(): Ledger {
  let kept: Partial<Ledger> | null = null;
  try { kept = JSON.parse(localStorage.getItem(keyNow()) || 'null'); } catch { /* unreadable: as never shown */ }
  if ((!kept || typeof kept !== 'object') && memory?.key === keyNow()) return memory.ledger;
  return { last: typeof kept?.last === 'string' ? kept.last : '', at: Number.isFinite(kept?.at) ? kept!.at! : 0,
    closed: Array.isArray(kept?.closed) ? kept!.closed.filter((id): id is string => typeof id === 'string') : [] };
}
function write(ledger: Ledger): void {
  memory = { key: keyNow(), ledger };
  try { localStorage.setItem(keyNow(), JSON.stringify(ledger)); memory = null; } catch { /* this page remembers */ }
}

/** The tip to show now, noted as shown, or null: too early, all closed, or none has a place on this screen. */
export function takeTip(onScreen: (anchor: PointerAnchor) => boolean, now: number = Date.now()): Tip | null {
  const ledger = read();
  const since = now - ledger.at;
  if (since >= 0 && since < TIP_COOLDOWN_MS) return null;      // a clock set back does not silence the tips for good
  const from = TIPS.findIndex((tip) => tip.id === ledger.last) + 1;
  for (let step = 0; step < TIPS.length; step++) {
    const tip = TIPS[(from + step) % TIPS.length];
    if (ledger.closed.includes(tip.id) || !tip.anchors.some(onScreen)) continue;
    write({ ...ledger, last: tip.id, at: now });
    return tip;
  }
  return null;
}

/** The owner closed the tip: it does not come back in this browser. */
export function closeTip(id: string): void {
  const ledger = read();
  if (!ledger.closed.includes(id)) write({ ...ledger, closed: [...ledger.closed, id] });
}
