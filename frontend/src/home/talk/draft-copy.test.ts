import { webcrypto } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createDraftCipher, openDraftCopy, type DraftCopy } from './draft-copy';

const passphrase = 'a local passphrase with length';
const copy: DraftCopy = {
  draft: 'Salut 👋 — 你好\nsecond line', agent: 'frigga', session: 'session-1',
  held: [{ text: 'Încă un mesaj 🔒', agent: 'ultron', session: null }],
};

beforeEach(() => vi.stubGlobal('crypto', webcrypto));
afterEach(() => vi.unstubAllGlobals());

describe('encrypted draft copies', () => {
  it('round trips Unicode and keeps each write unique within one activation', async () => {
    const seal = await createDraftCipher(passphrase);
    const first = await seal(copy);
    const second = await seal(copy);
    const third = await (await createDraftCipher(passphrase))(copy);
    expect(await openDraftCopy(passphrase, first)).toEqual(copy);
    expect(await openDraftCopy(passphrase, second)).toEqual(copy);
    expect(first).not.toBe(second);
    expect(first.split('.')[1]).toBe(second.split('.')[1]); // salt for one activation
    expect(first.split('.')[2]).not.toBe(second.split('.')[2]); // IV per write
    expect(first.split('.')[1]).not.toBe(third.split('.')[1]); // salt per activation
    expect(first).not.toContain(copy.draft);
  });

  it('refuses wrong passphrases, damaged ciphertext and malformed sealed values', async () => {
    const sealed = await (await createDraftCipher(passphrase))(copy);
    await expect(openDraftCopy('a different passphrase', sealed)).rejects.toThrow();
    const parts = sealed.split('.');
    parts[3] = (parts[3][0] === 'A' ? 'B' : 'A') + parts[3].slice(1);
    await expect(openDraftCopy(passphrase, parts.join('.'))).rejects.toThrow();
    for (const bad of [null, 42, '', 'NDC2.a.b.c', 'NDC1.a.b.c', 'NDC1.!.' + sealed, 'x'.repeat(1_500_000)]) {
      await expect(openDraftCopy(passphrase, bad as string)).rejects.toThrow();
    }
  });

  it('round trips a correction label and refuses live receipt metadata', async () => {
    const seal = await createDraftCipher(passphrase);
    const row = {text:'check the date', agent:'local', session:'one', correction:true as const};
    const saved = {...copy, held:[row]};
    expect(await openDraftCopy(passphrase, await seal(saved))).toEqual(saved);
    const live = {...row, queue:'private'};
    await expect(seal({...copy, held:[live]})).rejects.toThrow();
  });

  it('keeps the names of attachments and refuses anything else about them', async () => {
    const seal = await createDraftCipher(passphrase);
    const saved = { ...copy, attached: ['costuri.txt', 'photo.png'] };
    expect(await openDraftCopy(passphrase, await seal(saved))).toEqual(saved);
    for (const attached of [[], 'costuri.txt', [{ name: 'costuri.txt', text: 'rent: 1200' }], Array(101).fill('x')]) {
      await expect(seal({ ...copy, attached } as DraftCopy)).rejects.toThrow();
    }
  });

  it('validates primitive types and sizes before sealing', async () => {
    const seal = await createDraftCipher(passphrase);
    for (const bad of [null, 42, { ...copy, draft: null }, { ...copy, held: 'not an array' },
      { ...copy, held: [{ text: 1, agent: 'frigga', session: null }] },
      { ...copy, held: [{ text: 'ok', agent: 'frigga', session: 0 }] },
      { ...copy, draft: 'x'.repeat(1_000_001) }]) {
      await expect(seal(bad as DraftCopy)).rejects.toThrow();
    }
    await expect(createDraftCipher(123 as unknown as string)).rejects.toThrow();
  });

  it('rejects a decrypted payload with the wrong shape', async () => {
    const salt = webcrypto.getRandomValues(new Uint8Array(16));
    const iv = webcrypto.getRandomValues(new Uint8Array(12));
    const base = await webcrypto.subtle.importKey('raw', new TextEncoder().encode(passphrase), 'PBKDF2', false, ['deriveKey']);
    const key = await webcrypto.subtle.deriveKey({ name: 'PBKDF2', salt, iterations: 600_000, hash: 'SHA-256' },
      base, { name: 'AES-GCM', length: 256 }, false, ['encrypt']);
    const ciphertext = new Uint8Array(await webcrypto.subtle.encrypt({ name: 'AES-GCM', iv }, key,
      new TextEncoder().encode('{"draft":null,"agent":"frigga","session":"s","held":[]}')));
    const b64 = (bytes: Uint8Array) => Buffer.from(bytes).toString('base64url');
    await expect(openDraftCopy(passphrase, `NDC1.${b64(salt)}.${b64(iv)}.${b64(ciphertext)}`)).rejects.toThrow();
  });
});
