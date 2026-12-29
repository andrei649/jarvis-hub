/* H284 — whether the page is in Romanian, for a panel that writes its words in two languages. app.tsx puts
   the owner's language on the document; a panel draws again when it changes. */
import { useSyncExternalStore } from 'react';

export const pageIsRomanian = (): boolean => typeof document !== 'undefined' && document.documentElement.lang === 'ro';

function onChange(told: () => void): () => void {
  const seen = new MutationObserver(told);
  seen.observe(document.documentElement, { attributes: true, attributeFilter: ['lang'] });
  return () => seen.disconnect();
}

export const useRomanian = (): boolean => useSyncExternalStore(onChange, pageIsRomanian, () => false);

/** One of two wordings: `const t = inTwo(ro); t('approve once', 'aprobă o dată')`. */
export const inTwo = (ro: boolean) => (english: string, romanian: string): string => (ro ? romanian : english);
