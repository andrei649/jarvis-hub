import React from 'react';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { READ_LIMIT_MS } from '../api/read-limit';
import { _resetOwnerSessionForTests, requireSignIn } from '../api/owner-session';
import { ProfilePicker } from '../frame/ProfilePicker';
import { HermesRuntimePanel } from '../hermes-runtime-panel';
import { ObsidianChatNote } from '../obsidian-chat-note';
import { OwnerSignIn } from '../owner-sign-in';
import { BinaryArtifacts, BinaryCard } from '../panels/binary-artifacts';
import { ProfilesPanel } from '../panels/profiles';
import { GalaxySource } from '../workshop-studio/GalaxySource';
import { WorkshopPublicationOwner } from '../workshop-studio/WorkshopPublication';
import { I18nProvider } from '../workspace/i18n';
import { WorkshopPublicationsPage } from '../workspace/pages/WorkshopPublications';

/* AUD-15, from the person's side: the hub stops answering while a page is read. The page says so after 30
   seconds and offers a way to ask again, which works once the hub is back. */

const stopped = (signal?: AbortSignal | null) => new Promise<never>((_, reject) => {
  signal?.addEventListener('abort', () => reject(new DOMException('BodyStreamBuffer was aborted', 'AbortError')));
});
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
type Answer = (url: string, init: RequestInit) => unknown;
let answer: Answer;
const silent: Answer = (_url, init) => stopped(init.signal);
/** The answer begins, and its body never ends. */
const half: Answer = async (_url, init) => new Response(new ReadableStream({
  start(out) { init.signal?.addEventListener('abort', () => out.error(new DOMException('BodyStreamBuffer was aborted', 'AbortError'))); },
}), { headers: { 'Content-Type': 'application/json' } });
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const press = async (name: string | RegExp) => { fireEvent.click(screen.getByRole('button', { name })); await pass(0); };
const said = () => screen.queryAllByRole('alert').map((node) => node.textContent).join(' | ');

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };
});
beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  _resetOwnerSessionForTests();
  answer = silent;
  vi.stubGlobal('fetch', vi.fn((url: string, init: RequestInit = {}) => answer(String(url), init)));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); _resetOwnerSessionForTests(); history.replaceState(null, '', '/'); });

describe.each([['gives no answer', silent], ['begins an answer and stops', half]])('when the hub %s', (_, mute) => {
  const goesAndComesBack = async (error: RegExp, again: string | RegExp, back: Answer, shown: () => unknown) => {
    await pass(READ_LIMIT_MS - 1);
    expect(said()).toBe('');
    await pass(1);
    expect(said()).toMatch(error);
    answer = back;
    await press(again);
    await pass(0);
    expect(said()).toBe('');
    expect(shown()).toBeTruthy();
  };
  beforeEach(() => { answer = mute; });

  it('the profile picker says so and asks again', async () => {
    render(<ProfilePicker lang="en" demo={false} />);
    await press('Profiles');
    await goesAndComesBack(/Could not load profiles\. Refresh to try again\./, 'Refresh profiles', async () => json({ active: 'default', profiles: [{ name: 'default', origin: null }], truncated: false }),
      () => screen.getByText('default'));
  });

  it('the Profiles page says so and asks again', async () => {
    render(<ProfilesPanel />);
    await goesAndComesBack(/could not be loaded\. Refresh/, /reload|refresh/i, async (url) => (url.endsWith('/local-profiles')
      ? json({ active: 'work', profiles: [{ name: 'work', origin: null }], truncated: false }) : json({ jobs: [], skills: {}, sessions: [] })),
    () => screen.getByRole('option', { name: /work/ }));
  });

  it('a note for the vault says that its place is not known and asks again', async () => {
    const opener = document.body.appendChild(document.createElement('button'));
    render(<ObsidianChatNote text="A reply" lang="en" opener={opener} onClose={() => {}} onSaved={() => {}} />);
    await goesAndComesBack(/could not be verified/, 'Check again', async () => json({ ok: true, captureTarget: { id: 't', vault: 'Demo Vault', inbox: 'Inbox' } }),
      () => screen.getByText('Demo Vault'));
    expect((screen.getByRole('button', { name: 'Save note' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('a note from Galaxy asks again', async () => {
    location.hash = '#galaxy-note=' + 'a'.repeat(64);
    render(<GalaxySource board={null} busy={false} ro={false} attach={async () => true} />);
    await goesAndComesBack(/unavailable/, 'Try again', async () => json({ ok: true, relPath: 'a.md', title: 'A', body: 'text' }), () => screen.getByText('a.md'));
  });

  it('the Hermes panel asks again', async () => {
    render(<HermesRuntimePanel />);
    await goesAndComesBack(/did not answer within 30 seconds/, 'Try again', async (url) => json(url.endsWith('/catalog') ? { methods: [{ name: 'm' }] }
      : url.endsWith('/approvals') ? { tasks: [], total: 0 } : { enabled: false, ready: false, reason: 'off' }), () => screen.getByText(/Disabled/));
  });

  it('the attachments ask again, and are not called switched off', async () => {
    render(<BinaryArtifacts />);
    await pass(READ_LIMIT_MS);
    expect(screen.queryByText(/are disabled/)).toBeNull();
    answer = async () => json({ enabled: true, items: [] });
    await press('Retry attachments');
    expect(said()).toBe('');
    expect(screen.getByText('No binary attachments yet.')).toBeTruthy();
  });

  it('the publications of a board say so, claim nothing, and ask again', async () => {
    render(<WorkshopPublicationOwner boardId="b" frozen={null} lang="en" />);
    await pass(READ_LIMIT_MS);
    expect(said()).toMatch(/did not answer in time/);
    expect(screen.queryByText(/No Workspace publications/)).toBeNull();
    answer = async (url) => json(url.endsWith('/session') ? { authenticated: true } : url.endsWith('/recipients') ? { users: [{ id: 1, name: 'Ana', email: 'a@example.test' }] } : { items: [] });
    await press('Refresh publications');
    expect(said()).toBe('');
    expect(screen.getByLabelText('Ana (a@example.test)')).toBeTruthy();
  });

  it('the publications in the Workspace say so and ask again', async () => {
    render(<I18nProvider initialLocale="en"><WorkshopPublicationsPage /></I18nProvider>);
    await goesAndComesBack(/The server did not answer in time\. Try again\./, 'Try again',
      async () => json({ items: [{ id: 3, title: 'Reviewed board', current_revision_id: 5, sha256: 'a'.repeat(64), preview: null }] }), () => screen.getByText('Reviewed board'));
    answer = silent;
    await press('Download approved copy');
    await pass(READ_LIMIT_MS);
    expect(said()).toMatch(/did not answer in time/);
  });
});

describe('an attachment card', () => {
  const item = { id: 'ba-1', mime: 'image/png', size: 6, agent: 'jarvis', pinned: false };
  const URLs = () => vi.stubGlobal('URL', class extends URL { static createObjectURL = () => 'blob:shown'; static revokeObjectURL = () => {}; });
  let send!: (text: string) => void;
  let finish!: () => void;
  const slowly: Answer = async (_url, init) => new Response(new ReadableStream({
    start(out) {
      send = (text) => out.enqueue(new TextEncoder().encode(text)); finish = () => out.close();
      init.signal?.addEventListener('abort', () => out.error(new DOMException('BodyStreamBuffer was aborted', 'AbortError')));
    },
  }), { headers: { 'Content-Type': 'image/png' } });

  it.each([['without an answer', silent], ['whose answer never ends', slowly]])('%s says so after 30 seconds and can be loaded again', async (_, mute) => {
    URLs();
    answer = mute;
    render(<BinaryCard item={item} refresh={() => {}} />);
    await press('Load attachment');
    await pass(READ_LIMIT_MS - 1);
    expect(said()).toBe('');
    await pass(1);
    expect(said()).toMatch(/did not answer within 30 seconds/);
    answer = async () => new Response('abcdef', { headers: { 'Content-Type': 'image/png' } });
    await press('Load attachment');
    expect(said()).toBe('');
    expect(screen.getByAltText('Attached image')).toBeTruthy();
  });

  it('keeps on while the file still arrives over a slow line, and stops when it stops', async () => {
    URLs();
    answer = slowly;
    render(<BinaryCard item={item} refresh={() => {}} />);
    await press('Load attachment');
    for (const part of ['ab', 'cd', 'ef']) { await pass(READ_LIMIT_MS - 1); send(part); await pass(0); }
    expect(said()).toBe('');
    finish();
    await pass(0);
    expect(screen.getByAltText('Attached image')).toBeTruthy();
    cleanup();
    render(<BinaryCard item={item} refresh={() => {}} />);
    await press('Load attachment');
    await pass(READ_LIMIT_MS - 1); send('ab');
    await pass(READ_LIMIT_MS);
    expect(said()).toMatch(/did not answer/);
  });
});

describe('the sign-in screen of a networked hub', () => {
  beforeEach(() => { vi.stubGlobal('location', { hostname: 'nerva.lan', origin: 'http://nerva.lan', protocol: 'http:' }); });

  it('says that the hub did not tell who is signed in, and asks again', async () => {
    render(<OwnerSignIn />);
    await pass(READ_LIMIT_MS - 1);
    expect(said()).toBe('');
    await pass(1);
    expect(said()).toMatch(/did not say whether you are signed in/);
    answer = async () => json({ signed_in: true, csrf: 'c' });
    await press('TRY AGAIN');
    expect(said()).toBe('');
    expect(screen.getByRole('button', { name: 'OWNER · SIGNED IN' })).toBeTruthy();
  });

  it('asks again from the open screen too', async () => {
    render(<OwnerSignIn />);
    await pass(READ_LIMIT_MS);
    act(() => requireSignIn());
    await press('Ask it again');
    expect((screen.getByRole('button', { name: 'Asking…' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByLabelText('Owner secret')).toBeTruthy();
    answer = async (url) => json(url.endsWith('/session') ? { signed_in: true, csrf: 'c' } : {});
    await pass(READ_LIMIT_MS);
    await press('Ask it again');
    expect(screen.getByRole('button', { name: 'OWNER · SIGNED IN' })).toBeTruthy();
  });

  it('says that the other ways to sign in did not arrive, and lists them when asked again', async () => {
    answer = (url, init) => (url.endsWith('/providers') ? silent(url, init) : json({ signed_in: false, sign_in_available: true }));
    vi.mocked(fetch).mockImplementation((async (url: string, init: RequestInit = {}) => answer(String(url), init)) as typeof fetch);
    render(<OwnerSignIn />);
    await pass(0);
    await pass(READ_LIMIT_MS);
    expect(said()).toMatch(/did not say whether you can sign in with another account/);
    answer = async () => json({ providers: [{ id: 'oidc', name: 'Example ID' }] });
    await press('Try again');
    expect(said()).toBe('');
    expect(screen.getByRole('button', { name: 'Sign in with Example ID' })).toBeTruthy();
  });
});
