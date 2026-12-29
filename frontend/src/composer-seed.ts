/* H139: a link can open the chat with a learning request written (`/v2/chat?learn=how we file
   invoices`, or `#learn=…`, which no server log sees). Whoever made the link chose the words, so
   they become a draft of `/learn …` that says where it came from. Nothing is sent, no recipient is
   chosen and nothing already written is replaced. */

import { defineStrings, pick } from './frame/strings';

export type LearnSeed = { text: string; cut: boolean };
const MAX_SEED = 2000;

/** The words as one visible line: no line break, and nothing that is there but cannot be seen. */
function visible(raw: string): string {
  return raw.normalize('NFC').replace(/[\p{Cc}\p{Zl}\p{Zp}]/gu, ' ').replace(/[\p{Cf}\p{Co}\p{Cn}\p{Cs}\u115f\u1160\u3164\uffa0\u034f\ufe00-\ufe0f]/gu, '')
    .replace(/\s+/g, ' ').trim();
}

/** The learning request in the page's address, which is taken out of it; null when there is none. */
export function takeLearnSeed(): LearnSeed | null {
  let url: URL;
  try { url = new URL(window.location.href); } catch { return null; }
  const hash = new URLSearchParams(/^#(?:.*&)?learn=/.test(url.hash) ? url.hash.slice(1) : '');
  const raw = url.searchParams.get('learn') ?? hash.get('learn');
  if (raw === null) return null;
  url.searchParams.delete('learn');
  if (hash.has('learn')) { hash.delete('learn'); url.hash = hash.toString(); }
  window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
  const words = visible(raw.slice(0, 20_000)).replace(/^\/learn\b\s*/i, '');
  if (!words) return null;
  const letters = Array.from(words);
  return { text: `/learn ${letters.slice(0, MAX_SEED).join('').trimEnd()}`, cut: letters.length > MAX_SEED };
}

const SEED_STRINGS = defineStrings({
  en: {
    from: 'A learning request came from a link. Read it before you send it; nothing was sent.',
    waits: 'A learning request came from a link. Your message below stays; empty the field to use it.',
    cut: 'It was longer: the first 2,000 characters were kept.', use: 'Put it in the message', drop: 'Discard the request',
  },
  ro: {
    from: 'O cerere de învățare a venit dintr-un link. Citește-o înainte să o trimiți; nimic nu s-a trimis.',
    waits: 'O cerere de învățare a venit dintr-un link. Mesajul tău de mai jos rămâne; golește câmpul ca să o folosești.',
    cut: 'Era mai lungă: s-au păstrat primele 2.000 de caractere.', use: 'Pune-o în mesaj', drop: 'Renunță la cerere',
  },
});
export const seedWords = (lang: string) => pick(SEED_STRINGS, lang);
