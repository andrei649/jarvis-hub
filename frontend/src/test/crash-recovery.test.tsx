/* H210 — a page that cannot start, or that breaks, says so, and reloads by itself at most twice
   in five minutes. The boot script is the one in index.html, read from the file; the app starts
   through main.tsx, as in the browser. "Loading the page again" here is a fresh boot with the
   same tab storage. */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import React, { lazy } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stringProblems } from '../frame/strings';
import { FAILURE_STRINGS } from '../failure-words';
import type { PageRecovery } from '../crash-recovery';

const HTML = readFileSync(resolve(__dirname, '../../index.html'), 'utf-8');
const SCRIPT = /<script id="nerva-recovery">([\s\S]*?)<\/script>/.exec(HTML)![1];

let hubUp = true;
let healthz = 200;
let reload: ReturnType<typeof vi.fn>;
let listening: Array<[string, any, any]> = [];
let roots: Array<{ unmount: () => void }> = [];

const listen = window.addEventListener.bind(window), unlisten = window.removeEventListener.bind(window);
function forget() {
  listening.forEach(([name, fn, how]) => unlisten(name, fn, how));
  listening = [];
}

/** What the browser does with index.html, up to the module script. */
function openPage(): PageRecovery {
  forget();
  document.body.innerHTML = '<div id="root"></div>';
  const add = vi.spyOn(window, 'addEventListener').mockImplementation((name: any, fn: any, how: any) => {
    listening.push([name, fn, how]);
    listen(name, fn, how);
  });
  new Function(SCRIPT)();
  add.mockRestore();
  reload = vi.fn();
  window.__nervaRecovery!.reload = reload as () => void;
  return window.__nervaRecovery!;
}

/** Starts the bundle's own entry with this App. */
async function start(App: () => React.ReactNode) {
  vi.resetModules();
  vi.doMock('../app', () => ({ default: App }));
  vi.doMock('../owner-sign-in', () => ({ OwnerSignIn: () => <div>Sign-in stays</div> }));
  vi.doMock('react-dom/client', async (real) => {
    const client = await real<typeof import('react-dom/client')>();
    return { ...client, createRoot: (at: Element) => { const root = client.createRoot(at); roots.push(root); return root; } };
  });
  await act(async () => { await import('../main'); });
}
async function leavePage() { await act(async () => { roots.forEach((root) => root.unmount()); roots = []; }); }

const root = () => document.getElementById('root')!;
const Broken = () => { throw new TypeError('cannot read the frame'); };

beforeEach(() => {
  hubUp = true; healthz = 200;
  sessionStorage.clear(); localStorage.clear();
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (!hubUp) throw new TypeError('Failed to fetch');
    return String(url).endsWith('/healthz') ? new Response('ok', { status: healthz }) : new Response('{}', { status: 200 });
  }));
});
afterEach(async () => {
  cleanup(); await leavePage(); forget();
  vi.useRealTimers(); vi.unstubAllGlobals(); vi.doUnmock('../app'); vi.doUnmock('../owner-sign-in'); vi.doUnmock('react-dom/client');
  delete window.__nervaRecovery;
  document.body.innerHTML = '';
});

describe('the app breaks while it is open or as it opens', () => {
  it('loads again by itself twice, then stops and says what happened', async () => {
    for (const _ of [1, 2]) {
      openPage();
      await start(Broken);
      await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
      await leavePage();
    }
    openPage();
    await start(Broken);
    const alert = await screen.findByRole('alert');
    expect(reload).not.toHaveBeenCalled();
    expect(within(alert).getByRole('heading').textContent).toBe('Nerva stopped on this screen');
    expect(alert.textContent).toContain('It will not reload by itself again now.');
    expect(alert.textContent).toContain('TypeError: cannot read the frame');
    expect(within(alert).getByRole('button', { name: 'Reload page' })).toBeTruthy();
    expect(screen.getByText('Sign-in stays')).toBeTruthy();
  });

  it('is not reloaded over text that was typed: the screen gives the text back', async () => {
    let breakIt = () => {};
    const Typing = () => {
      const [broken, setBroken] = React.useState(false);
      breakIt = () => setBroken(true);
      if (broken) throw new Error('later');
      return <textarea defaultValue="Ask Ana about Tuesday" />;
    };
    openPage();
    await start(Typing);
    await act(async () => breakIt());
    const alert = await screen.findByRole('alert');
    expect(reload).not.toHaveBeenCalled();
    const kept = within(alert).getByLabelText('Text to keep 1') as HTMLTextAreaElement;
    expect(kept.value).toBe('Ask Ana about Tuesday');
    const write = vi.fn(async () => {});
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: write } });
    fireEvent.click(within(alert).getByRole('button', { name: 'Copy text' }));
    await waitFor(() => expect(write).toHaveBeenCalledWith('Ask Ana about Tuesday'));
  });

  it('is not reloaded while the hub is away, and the button asks the hub first', async () => {
    hubUp = false;
    openPage();
    await start(Broken);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('The hub does not answer.');
    fireEvent.click(within(alert).getByRole('button', { name: 'Reload page' }));
    await within(alert).findByRole('button', { name: 'Reload anyway' });
    expect(reload).not.toHaveBeenCalled();
    hubUp = true;
    fireEvent.click(within(alert).getByRole('button', { name: 'Reload anyway' }));
    expect(reload).toHaveBeenCalledTimes(1);
    expect(sessionStorage.getItem('nerva:auto-reloads')).toBeNull();   // the owner's own reload costs nothing
  });

  it('gives back what was typed in a single line too, but never shows a secret', async () => {
    let breakIt = () => {};
    const Form = () => {
      const [broken, setBroken] = React.useState(false);
      breakIt = () => setBroken(true);
      if (broken) throw new Error('later');
      return <><input defaultValue="Dentist on Friday" /><input type="password" defaultValue="hush-hush" /></>;
    };
    openPage();
    await start(Form);
    await act(async () => breakIt());
    const alert = await screen.findByRole('alert');
    expect(reload).not.toHaveBeenCalled();
    expect((within(alert).getByLabelText('Text to keep 1') as HTMLTextAreaElement).value).toBe('Dentist on Friday');
    expect(within(alert).queryByLabelText('Text to keep 2')).toBeNull();
    expect(alert.innerHTML).not.toContain('hush-hush');
  });

  it('can be asked to reload again after the browser was told to stay', async () => {
    hubUp = false;
    openPage();
    await start(Broken);
    const alert = await screen.findByRole('alert');
    hubUp = true;
    for (const times of [1, 2]) {   // the stand-in for reload leaves the page open, as "Stay" does
      const button = await within(alert).findByRole('button', { name: 'Reload page' });
      await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
      fireEvent.click(button);
      await waitFor(() => expect(reload).toHaveBeenCalledTimes(times));
    }
  });

  it('never reloads by itself where the count cannot be kept', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError'); });
    openPage();
    await start(Broken);
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(reload).not.toHaveBeenCalled();
  });

  it('speaks Romanian to an owner who chose it', async () => {
    hubUp = false;
    localStorage.setItem('hud.appearance.v1:/', JSON.stringify({ version: 2, preferences: { lang: 'ro' } }));
    openPage();
    await start(Broken);
    expect((await screen.findByRole('alert')).textContent).toContain('Hubul nu răspunde.');
  });

  it('says once, after it loaded again, that it did', async () => {
    openPage();
    await start(Broken);
    await waitFor(() => expect(reload).toHaveBeenCalled());
    await leavePage();
    openPage();
    await start(() => <main>Works again</main>);
    const note = screen.getByTestId('reloaded-note');
    expect(note.textContent).toMatch(/The page broke at \d\d:\d\d and loaded again by itself\./);
    expect(note.textContent).toContain('cannot read the frame');
    await leavePage();
    openPage();
    await start(() => <main>Works again</main>);
    expect(screen.queryByTestId('reloaded-note')).toBeNull();
  });
});

describe('one page file does not load', () => {
  const missing = () => new TypeError('Failed to fetch dynamically imported module: http://hub/v2/assets/gap-old.js');

  it('reloads within the same budget, then shows the page with a way on', async () => {
    const boundary = await import('../route-boundary');
    const show = () => {
      const Gone = lazy(() => Promise.reject(missing()));
      return render(<boundary.RouteBoundary><Gone /></boundary.RouteBoundary>);
    };
    for (const _ of [1, 2]) {
      openPage(); show();
      await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
      cleanup();
    }
    openPage(); show();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('This page could not load.');
    expect(alert.textContent).toContain('It will not reload by itself again now.');
    expect(reload).not.toHaveBeenCalled();
  });

  it('two parts that fail together cost one reload', async () => {
    const { RouteBoundary } = await import('../route-boundary');
    openPage();
    const One = lazy(() => Promise.reject(missing())), Two = lazy(() => Promise.reject(missing()));
    render(<><RouteBoundary><One /></RouteBoundary><RouteBoundary overlay><Two /></RouteBoundary></>);
    await waitFor(() => expect(reload).toHaveBeenCalled());
    await act(async () => {});
    expect(reload).toHaveBeenCalledTimes(1);
    expect(JSON.parse(sessionStorage.getItem('nerva:auto-reloads')!)).toHaveLength(1);
  });

  it('does not reload over a message being written', async () => {
    const { RouteBoundary } = await import('../route-boundary');
    openPage();
    const Gone = lazy(() => Promise.reject(missing()));
    render(<><textarea defaultValue="half a message" /><RouteBoundary><Gone /></RouteBoundary></>);
    expect((await screen.findByRole('alert')).textContent).toContain('text on this page may not be saved');
    expect(reload).not.toHaveBeenCalled();
  });

  it.each([['text', 'Dentist on Friday'], ['password', 'hush-hush']])('does not reload over a %s field that went away with the page', async (type, typed) => {
    const { RouteBoundary } = await import('../route-boundary');
    openPage();
    let breakIt = () => {};
    const Page = () => {
      const [broken, setBroken] = React.useState(false);
      breakIt = () => setBroken(true);
      if (broken) throw missing();
      return <input type={type} defaultValue={typed} />;
    };
    render(<RouteBoundary><Page /></RouteBoundary>);
    await act(async () => breakIt());
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('text on this page may not be saved');
    expect(reload).not.toHaveBeenCalled();
    const kept = within(alert).queryByLabelText('Text to keep 1') as HTMLTextAreaElement | null;
    expect(kept?.value).toBe(type === 'password' ? undefined : typed);
    expect(alert.innerHTML).not.toContain('hush-hush');
  });

  it('gives back the text typed on the page that broke, and only that', async () => {
    const { RouteBoundary } = await import('../route-boundary');
    openPage();
    let breakIt = () => {};
    const Page = () => {
      const [broken, setBroken] = React.useState(false);
      breakIt = () => setBroken(true);
      if (broken) throw new Error('bad row');
      return <textarea defaultValue="half a message" />;
    };
    render(<><textarea defaultValue="still on screen" /><RouteBoundary><Page /></RouteBoundary></>);
    act(() => breakIt());
    const alert = await screen.findByRole('alert');
    expect((within(alert).getByLabelText('Text to keep 1') as HTMLTextAreaElement).value).toBe('half a message');
    expect(within(alert).queryByLabelText('Text to keep 2')).toBeNull();
  });

  it('an ordinary error on one page reloads nothing and can be tried again', async () => {
    const { RouteBoundary } = await import('../route-boundary');
    openPage();
    let broken = true;
    const Page = () => { if (broken) throw new Error('bad row'); return <div>Rows</div>; };
    render(<RouteBoundary><Page /></RouteBoundary>);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Error: bad row');
    broken = false;
    fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }));
    expect(screen.getByText('Rows')).toBeTruthy();
    expect(reload).not.toHaveBeenCalled();
  });
});

describe('the page never starts', () => {
  const scriptFails = async () => {
    const script = document.createElement('script');
    script.type = 'module';
    Object.defineProperty(script, 'src', { value: 'http://hub/v2/assets/index-Old.js' });
    document.body.append(script);
    await act(async () => { script.dispatchEvent(new Event('error')); await new Promise((done) => setTimeout(done, 0)); });
  };

  it('reloads at most twice for a missing bundle, then says it in both languages', async () => {
    for (const _ of [1, 2]) {
      openPage();
      await scriptFails();
      await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
      expect(root().textContent).toBe('');
    }
    openPage();
    await scriptFails();
    const alert = await screen.findByRole('alert');
    expect(reload).not.toHaveBeenCalled();
    expect(alert.textContent).toContain('Nerva could not start');
    expect(alert.textContent).toContain('Nerva nu a putut porni');
    expect(alert.textContent).toContain('Did not load: index-Old.js');
    fireEvent.click(within(alert).getByRole('button'));
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('says that the hub does not answer instead of reloading into nothing', async () => {
    hubUp = false;
    openPage();
    await scriptFails();
    expect((await screen.findByRole('alert')).textContent).toContain('The hub does not answer. Start Nerva on its machine');
    expect(reload).not.toHaveBeenCalled();
  });

  it('does not take a proxy in front of a stopped hub for the hub', async () => {
    healthz = 502;
    openPage();
    await scriptFails();
    expect((await screen.findByRole('alert')).textContent).toContain('The hub does not answer. Start Nerva on its machine');
    expect(reload).not.toHaveBeenCalled();
  });

  it('notices a bundle that stopped before it drew anything, but not an error in a page that works', async () => {
    vi.useFakeTimers();
    hubUp = false;
    openPage();
    window.dispatchEvent(new ErrorEvent('error', { message: 'x is not defined' }));
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    expect(screen.getByRole('alert').textContent).toContain('x is not defined');

    const page = openPage();
    window.dispatchEvent(new ErrorEvent('error', { message: 'an extension failed' }));
    root().append('the app');
    page.mounted();
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(root().textContent).toBe('the app');
  });

  it('says that it is still loading after twenty silent seconds, and the app replaces it', async () => {
    vi.useFakeTimers();
    openPage();
    await act(async () => { await vi.advanceTimersByTimeAsync(20_100); });
    expect(screen.getByRole('alert').textContent).toContain('Nerva is still loading');
    expect(reload).not.toHaveBeenCalled();
    vi.useRealTimers();
    await start(() => <main>Here now</main>);
    expect(root().textContent).toContain('Here now');
    expect(document.getElementById('nerva-boot-failure')).toBeNull();
  });

  it('has its budget back five minutes later', async () => {
    const long = Date.now() - 5 * 60 * 1000 - 1;
    sessionStorage.setItem('nerva:auto-reloads', JSON.stringify([long, long]));
    openPage();
    await scriptFails();
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    sessionStorage.setItem('nerva:auto-reloads', 'not a list');
    openPage();
    await scriptFails();
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(reload).not.toHaveBeenCalled();
  });

  it('is asked before any file of the bundle loads', () => {
    expect(HTML.indexOf('id="nerva-recovery"')).toBeLessThan(HTML.indexOf('type="module"'));
  });
});

it('has every sentence in both languages', async () => {
  const { CRASH_STRINGS } = await import('../crash-recovery');
  expect(stringProblems(CRASH_STRINGS)).toEqual([]);
  expect(stringProblems(FAILURE_STRINGS)).toEqual([]);
});
