/* A refusal can repeat what was sent. These say whether it repeats a secret, so that no page and no
   list of failures keeps one. */

/** *secret* as it stands and as a refusal could carry it: JSON-escaped, URL-encoded, hex, and
    base64 at each of the three places it can start inside a longer encoded text. */
function writtenAs(secret: string): string[] {
  const json = JSON.stringify(secret).slice(1, -1);
  const out = [secret, json, json.replace(/[^\x20-\x7e]/g, (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'))];
  try { out.push(encodeURIComponent(secret)); } catch { /* half a character: it has no URL form */ }
  const bytes = Array.from(new TextEncoder().encode(secret));
  const encoded = [bytes.map((b) => b.toString(16).padStart(2, '0')).join('')];
  const raw = bytes.map((b) => String.fromCharCode(b)).join('');
  for (const pad of [0, 1, 2]) encoded.push(btoa('\0'.repeat(pad) + raw).slice(pad && pad + 1).replace(/=+$/, ''));
  // An encoding of one or two characters would match any sentence.
  return [...out, ...encoded.filter((e) => e.length >= 4)];
}

/** True when *text* repeats a piece of *secret*: six characters in a row, or all of a shorter
    one, in any letter case and in any form `writtenAs` lists. A copy in another form (reversed,
    hashed) is not recognised; the hub's secret route answers with fixed texts and sends none. */
export function repeats(text: string, secret: string): boolean {
  if (!secret) return false;
  const said = text.toLowerCase();
  const plain = said.replace(/-/g, '+').replace(/_/g, '/');      // base64 in its URL alphabet
  return writtenAs(secret).some((form) => {
    const shape = form.toLowerCase();
    const n = Math.min(6, shape.length);
    for (let i = 0; i + n <= said.length; i++) {
      if (shape.includes(said.slice(i, i + n)) || shape.includes(plain.slice(i, i + n))) return true;
    }
    return false;
  });
}

const SECRET_FIELD = /value|secret|passw|passphrase|token|credential|cookie|authorization|(api|access|private|signing)[_-]?key|(^|_)(otp|pin|seed)($|_)/i;

/** The texts a request sent under a field that can hold a secret, at any depth. */
export function secretsIn(sent: unknown, hidden = false): string[] {
  if (typeof sent === 'string') return hidden && sent ? [sent] : [];
  if (!sent || typeof sent !== 'object') return [];
  return Object.entries(sent).flatMap(([name, value]) => secretsIn(value, hidden || SECRET_FIELD.test(name)));
}
