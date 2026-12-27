/* H653 — the search of the documentation site (scripts/docs_site/docs.js) finds what the search of the app finds.
   tests/test_h653_docs_site.py asks the app's rule the same questions from the same file. */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';

const ROOT = resolve(__dirname, '../../..');
const { parts, asked } = JSON.parse(readFileSync(resolve(ROOT, 'tests/fixtures/docs_search.json'), 'utf8'));
const SCRIPT = readFileSync(resolve(ROOT, 'scripts/docs_site/docs.js'), 'utf8');

function open(answers: Record<string, unknown>) {
  document.documentElement.dataset.root = '../';
  document.documentElement.dataset.version = '1.10.0';
  document.documentElement.dataset.slug = 'voice/';
  document.body.innerHTML = '<span id="versions">version 1.10.0</span><form><input id="q" type="search"><ul id="found"></ul></form>';
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (!(url in answers)) throw new Error('not there');
    return { json: async () => answers[url] };
  }));
  new Function(SCRIPT)();
}

const type = (query: string) => {
  const box = document.getElementById('q') as HTMLInputElement;
  box.value = query;
  box.dispatchEvent(new Event('input'));
};
const links = () => Array.from(document.querySelectorAll<HTMLAnchorElement>('#found a')).map((link) => link.getAttribute('href'));

afterEach(() => { vi.unstubAllGlobals(); document.body.innerHTML = ''; });

describe('the search of the documentation site', () => {
  it.each(asked as { query: string; found: string[] }[])('finds for "$query" what the app finds', async ({ query, found }) => {
    open({ '../search.json': { parts } });
    type(query);
    if (query.trim() && !found.length) {
      await vi.waitFor(() => expect(document.getElementById('found')!.textContent).toBe('Nothing in this documentation has these words.'));
    }
    await vi.waitFor(() => expect(links()).toEqual(found.map((at) => `../${at.replace('#', '/#')}`)));
  });

  it('shows the words around the hit as text, never as markup, and says when the index is missing', async () => {
    open({ '../search.json': { parts: [{ ...parts[0], text: 'before <img src=x onerror=alert(1)> after' }] } });
    type('after');
    await vi.waitFor(() => expect(document.querySelector('#found small')?.textContent).toContain('<img src=x'));
    expect(document.querySelector('#found img')).toBeNull();
    open({});
    type('after');
    await vi.waitFor(() => expect(document.getElementById('found')!.textContent).toBe('The search index could not be loaded.'));
  });

  it('offers the other versions once there are two, and marks the open one', async () => {
    open({ '../../versions.json': { latest: '1.10.0', versions: ['1.10.0', '1.9.0'] } });
    const chooser = await vi.waitFor(() => { const found = document.querySelector<HTMLSelectElement>('#versions select'); if (!found) throw new Error('not yet'); return found; });
    expect(Array.from(chooser.options).map((option) => option.value)).toEqual(['1.10.0', '1.9.0']);
    expect(chooser.value).toBe('1.10.0');
  });
});
