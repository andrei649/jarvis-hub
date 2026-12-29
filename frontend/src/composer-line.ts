/* H231: a chat command chosen somewhere else goes into the message box, and nowhere further: the
   owner reads it there and sends it, with everything the chat does before a command runs. */
const EVENT = 'nerva:composer-line';

/** Puts *line* in the empty message box and shows it. False when nobody took it: the box holds
 *  something the line would have been added to. */
export function putInComposer(line: string): boolean {
  return !window.dispatchEvent(new CustomEvent(EVENT, { cancelable: true, detail: { line } }));
}

/** App's side: *take* answers whether the line went into the box. */
export function onComposerLine(take: (line: string) => boolean): () => void {
  const listen = (event: Event) => {
    const line = (event as CustomEvent<{ line?: unknown }>).detail?.line;
    if (typeof line === 'string' && line.trim() && take(line)) event.preventDefault();
  };
  window.addEventListener(EVENT, listen);
  return () => window.removeEventListener(EVENT, listen);
}
