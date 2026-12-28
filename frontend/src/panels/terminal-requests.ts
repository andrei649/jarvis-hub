/* What a key asks of the terminals (H185). A key can be pressed before their page is there: opening a new one then
   waits for the page. The keys that need an open page do nothing without one, so the browser keeps them. */
import { navigateHud } from '../hud-routing';

export type TerminalAsk = 'new' | 'close' | 'previous' | 'next';
export const TERMINAL_PATH = '/v2/console/terminal';

let page: ((ask: TerminalAsk) => void) | null = null;
let waiting = false;
let before = '';

/** The page is here and answers. Call the result when it goes. */
export function answerTerminalAsks(answer: (ask: TerminalAsk) => void): () => void {
  page = answer;
  if (waiting) { waiting = false; answer('new'); }
  return () => { if (page === answer) page = null; };
}

/** Do what the shortcut `terminal.<what>` means. False when it means nothing here, and the key is somebody else's. */
export function askTerminal(what: string): boolean {
  if (what === 'toggle') {
    if (page) navigateHud(before || '/v2');
    else { before = window.location.pathname + window.location.search; navigateHud(TERMINAL_PATH); }
    return true;
  }
  if (what === 'new' && !page) {
    waiting = true;
    before = window.location.pathname + window.location.search;
    navigateHud(TERMINAL_PATH);
    return true;
  }
  if (!page) return false;
  page(what as TerminalAsk);
  return true;
}
