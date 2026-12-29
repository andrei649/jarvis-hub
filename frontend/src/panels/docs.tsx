/* H165, H575 — in-app documentation.

   The manual and the guides, read-only from the hub's list of pages (GET /api/help/docs),
   with a search over all of them. Rendered by the shared React-only Markdown renderer, so
   a document can never inject markup into the HUD. ?doc=<slug> picks the document, which
   makes every doc a standalone deep link (/v2/console/docs?doc=flags). A link from one
   document to another opens in place. */
import React, { useEffect, useState } from 'react';
import { internalLink } from '../base-path';
import { Markdown } from '../markdown';
import { Card, State, arr, asLive, note, useApi } from '../panel-kit';

const DEFAULT_DOC = 'user-guide';

export function docHref(slug: string, anchor = ''): string {
  return internalLink(`/v2/console/docs?doc=${encodeURIComponent(slug)}${anchor ? `#${encodeURIComponent(anchor)}` : ''}`);
}

/** name → section anchor for one document, from GET /api/help/docs (e.g. a setting key → its FLAGS.md section). */
export function sectionIndex(list: any, slug: string): Record<string, string> {
  const doc = (list && Array.isArray(list.docs) ? list.docs : []).find((d: any) => d.slug === slug);
  const index: Record<string, string> = {};
  for (const section of (doc && Array.isArray(doc.sections) ? doc.sections : [])) {
    for (const name of section.names || []) if (!(name in index)) index[name] = section.anchor;
  }
  return index;
}

function initialDoc(): string {
  try {
    return new URLSearchParams(window.location.search).get('doc') || DEFAULT_DOC;
  } catch {
    return DEFAULT_DOC;
  }
}

/** The document and the section that an address of this page names, or null for any other address. */
export function docOf(href: string): { slug: string; anchor: string } | null {
  try {
    const url = new URL(href, window.location.origin);
    if (url.origin !== window.location.origin || !url.pathname.endsWith('/console/docs')) return null;
    const slug = url.searchParams.get('doc');
    return slug ? { slug, anchor: decodeURIComponent(url.hash.slice(1)) } : null;
  } catch {
    return null;
  }
}

/** What a search found, each with the page, the section and the words around it. */
function Found({ query, open }: { query: string; open: (slug: string, anchor: string) => void }) {
  const hits = useApi(`/api/help/search?q=${encodeURIComponent(query)}`);
  const rows = hits.d && hits.d.query === query ? arr(hits.d, 'results') : null;
  return (
    <div data-docs-found="">
      <State e={hits.e} loading={!rows} n={rows ? 1 : 0} />
      {rows && rows.length === 0 && <p role="status">{`Nothing in the documentation has all of these words: ${query}`}</p>}
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {(rows || []).map((row: any) => (
          <li key={`${row.slug}#${row.anchor}`} style={{ padding: '6px 0' }}>
            <a href={docHref(row.slug, row.anchor)}
              onClick={(event) => { if (inPlace(event)) { event.preventDefault(); open(row.slug, row.anchor); } }}>
              {row.title === row.page ? row.page : `${row.page} › ${row.title}`}
            </a>
            <div style={note}>{row.snippet}</div>
          </li>
        ))}
      </ul>
    </div>
  );
}

const inPlace = (event: React.MouseEvent): boolean =>
  event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;

export function DocsPanel() {
  const list = useApi('/api/help/docs');
  const docs = arr(list.d, 'docs');
  const [slug, setSlug] = useState(initialDoc);
  const [typed, setTyped] = useState('');
  const [query, setQuery] = useState('');
  const doc = useApi(`/api/help/docs/${encodeURIComponent(slug)}`);
  const current = doc.d && doc.d.slug === slug ? doc.d : null;
  const groups: string[] = list.d && Array.isArray(list.d.groups) ? list.d.groups : [];
  // An address may name a section (#anchor): bring it into view once the document is in.
  const [place, setPlace] = useState(() => { try { return decodeURIComponent(window.location.hash.slice(1)); } catch { return ''; } });
  useEffect(() => {
    if (!current || !place) return;
    const target = document.getElementById(place);
    if (target && typeof target.scrollIntoView === 'function') target.scrollIntoView({ block: 'start' });
  }, [current, place]);
  useEffect(() => {
    const later = window.setTimeout(() => setQuery(typed.trim()), 250);
    return () => window.clearTimeout(later);
  }, [typed]);
  const open = (next: string, anchor = '') => {
    setTyped('');
    setQuery('');
    setSlug(next);
    setPlace(anchor);
    window.history.replaceState(window.history.state, '', docHref(next, anchor));
  };
  const follow = (event: React.MouseEvent) => {
    const link = (event.target as HTMLElement).closest('a[href]');
    const to = link && inPlace(event) ? docOf(link.getAttribute('href') || '') : null;
    if (to) { event.preventDefault(); open(to.slug, to.anchor); }
  };
  return (
    <Card title="DOCUMENTATION" live={asLive(list.d)} sub={current ? current.title : null}
      onReload={() => { list.reload(); doc.reload(); }}>
      <form role="search" onSubmit={(event) => { event.preventDefault(); setQuery(typed.trim()); }} style={{ marginBottom: 10 }}>
        <input type="search" aria-label="Search the documentation" placeholder="Search the documentation" value={typed}
          onChange={(event) => setTyped(event.target.value)} style={{ width: '100%', maxWidth: 420 }} />
      </form>
      {(groups.length ? groups : ['']).map((group) => (
        <div key={group} style={{ marginBottom: 8 }}>
          {group && <h3 style={{ ...note, margin: '0 0 4px' }}>{group}</h3>}
          <div role="tablist" aria-label={group || 'documents'} style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {docs.filter((d: any) => !group || d.group === group).map((d: any) => (
              <button key={d.slug} role="tab" className="tool-btn" aria-selected={d.slug === slug && !query}
                disabled={!d.available} title={d.available ? d.summary || d.title : 'not shipped with this install'}
                onClick={() => open(d.slug)}>
                {d.title}
              </button>
            ))}
          </div>
        </div>
      ))}
      {query ? <Found query={query} open={open} /> : (
        <>
          <State e={list.e || doc.e} loading={doc.loading} n={current ? 1 : 0} />
          {current && (
            <div onClick={follow}>
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', marginBottom: 6 }}>
                <a href={docHref(slug)} target="_blank" rel="noopener noreferrer" style={note}
                  onClick={(event) => event.stopPropagation()}>open in a new tab ↗</a>
                {current.truncated && <span style={{ ...note, color: 'var(--amber)' }}>shown in part — the file is longer</span>}
              </div>
              <Markdown text={current.markdown} className="md docs-md" />
            </div>
          )}
        </>
      )}
    </Card>
  );
}
