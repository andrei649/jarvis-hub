export type DraftCopy = {
  draft: string;
  agent: string;
  session: string;
  held: { text: string; agent: string; session: string | null; correction?: true }[];
  /** Names of what was attached to the draft. The contents are not in the copy. */
  attached?: string[];
};

const MAX_BYTES = 1_000_000;
const MAX_SEALED_CHARS = Math.ceil((MAX_BYTES + 16) * 4 / 3) + 60;
const PREFIX = 'NDC1';
const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8', { fatal: true });

const invalidCopy = (): never => { throw new Error('Invalid draft copy.'); };
const invalidSeal = (): never => { throw new Error('Invalid encrypted draft.'); };
const object = (value: unknown, keys: string[]): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
  && Object.keys(value).sort().join(',') === keys.sort().join(',');

function validCopy(value: unknown): DraftCopy {
  const named = object(value, ['draft', 'agent', 'session', 'held', 'attached']);
  if (!named && !object(value, ['draft', 'agent', 'session', 'held'])) return invalidCopy();
  const { attached } = value as { attached?: unknown };
  if (named && (!Array.isArray(attached) || !attached.length || attached.length > 100
    || !attached.every(name => typeof name === 'string'))) return invalidCopy();
  if (typeof value.draft !== 'string' || typeof value.agent !== 'string' || typeof value.session !== 'string'
    || !Array.isArray(value.held) || value.held.length > 1000) return invalidCopy();
  const held = value.held.map((item: unknown) => {
    const correction = object(item, ['text', 'agent', 'session', 'correction']) && item.correction === true;
    if (!object(item, ['text', 'agent', 'session']) && !correction) return invalidCopy();
    if (typeof item.text !== 'string' || typeof item.agent !== 'string'
      || (item.session !== null && typeof item.session !== 'string')) return invalidCopy();
    return { text: item.text, agent: item.agent, session: item.session as string | null,
      ...(correction ? { correction: true as const } : {}) };
  });
  return { draft: value.draft, agent: value.agent, session: value.session, held,
    ...(named ? { attached: attached as string[] } : {}) };
}

function b64url(bytes: Uint8Array): string {
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function bytesOf(text: string, max: number): Uint8Array {
  if (text.length > Math.ceil(max * 4 / 3) || !/^[A-Za-z0-9_-]+$/.test(text)) invalidSeal();
  let bytes: Uint8Array;
  try { bytes = Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - text.length % 4) % 4)), c => c.charCodeAt(0)); }
  catch { return invalidSeal(); }
  if (bytes.length > max || b64url(bytes) !== text) invalidSeal();
  return bytes;
}

async function keyFor(passphrase: string, salt: Uint8Array, usage: KeyUsage): Promise<CryptoKey> {
  const base = await crypto.subtle.importKey('raw', encoder.encode(passphrase), 'PBKDF2', false, ['deriveKey']);
  return crypto.subtle.deriveKey({ name: 'PBKDF2', salt: Uint8Array.from(salt), iterations: 600_000, hash: 'SHA-256' },
    base, { name: 'AES-GCM', length: 256 }, false, [usage]);
}

export async function createDraftCipher(passphrase: string): Promise<(copy: DraftCopy) => Promise<string>> {
  if (typeof passphrase !== 'string' || passphrase.length < 12 || passphrase.length > 1024 || !passphrase.trim()) invalidCopy();
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const key = await keyFor(passphrase, salt, 'encrypt');
  return async (copy: DraftCopy): Promise<string> => {
    const bytes = encoder.encode(JSON.stringify(validCopy(copy)));
    if (bytes.length > MAX_BYTES) invalidCopy();
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const ciphertext = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, bytes));
    return `${PREFIX}.${b64url(salt)}.${b64url(iv)}.${b64url(ciphertext)}`;
  };
}

export async function openDraftCopy(passphrase: string, sealed: string): Promise<DraftCopy> {
  if (typeof passphrase !== 'string' || !passphrase || passphrase.length > 1024
    || typeof sealed !== 'string' || sealed.length > MAX_SEALED_CHARS) invalidSeal();
  const parts = sealed.split('.');
  if (parts.length !== 4 || parts[0] !== PREFIX) invalidSeal();
  const salt = bytesOf(parts[1], 16);
  const iv = bytesOf(parts[2], 12);
  const ciphertext = bytesOf(parts[3], MAX_BYTES + 16);
  if (salt.length !== 16 || iv.length !== 12 || ciphertext.length < 16) invalidSeal();
  try {
    const key = await keyFor(passphrase, salt, 'decrypt');
    const plaintext = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: Uint8Array.from(iv) }, key, Uint8Array.from(ciphertext));
    if (plaintext.byteLength > MAX_BYTES) invalidSeal();
    return validCopy(JSON.parse(decoder.decode(plaintext)));
  } catch { return invalidSeal(); }
}
