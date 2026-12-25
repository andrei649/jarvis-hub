// @ts-nocheck
/* T-0.53 — the Console DesignManifestPanel reads the design-system manifest
   (GET /api/design-manifest, open) and renders token/component counts + the
   variant chips, then the default look in full: each token's dark and light value and
   the kit's classes. fetch is mocked (like model-info-panel.test.tsx). Asserts the
   wiring, the summary counts, and the honest offline state when the stylesheet
   is missing (mirrors the core module's own honest-error contract). */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { DesignManifestPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

describe('DesignManifestPanel — the design-token read surface is live', () => {
  it('GETs /api/design-manifest and renders source + counts + variant chips', async () => {
    const fn = mockFetch({
      source: 'styles.css',
      tokens: {
        base: { '--accent': '#2bb8f0', '--font-ui': 'X' },
        variants: { 'data-accent=amber': { '--accent': '#ffb23f' }, 'data-look=graphite': {} },
      },
      components: ['panel', 'topbar', 'bubble'],
      counts: { base_tokens: 2, variants: 2, components: 3 },
    });
    render(<DesignManifestPanel />);
    await waitFor(() => expect(screen.getByText('styles.css')).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/design-manifest'))).toBe(true);
    expect(screen.getByText('2 tokens · 3 components')).toBeTruthy();
    expect(screen.getByText('data-accent=amber')).toBeTruthy();
    expect(screen.getByText('data-look=graphite')).toBeTruthy();
  });

  it('shows every token of the default look with its dark and light value, and the kit classes', async () => {
    mockFetch({
      source: 'styles.css + theme/index.css',
      default_look: 'ledger',
      tokens: {
        base: { '--accent': '#2bb8f0', '--n-s-1': '4px' },
        variants: {
          'data-look=graphite': { '--accent': '#9cc' },
          'data-look=ledger data-scheme=dark': { '--accent': 'var(--n-emph)', '--n-bg': 'oklch(0.176 0.008 165)' },
          'data-look=ledger data-scheme=light': { '--accent': 'var(--n-emph)', '--n-bg': 'oklch(0.979 0.006 150)' },
        },
      },
      components: ['n-card', 'panel'],
      component_sources: { 'styles.css': ['panel'], 'theme/kit.css': ['n-card'] },
      counts: { base_tokens: 2, variants: 3, components: 2 },
    });
    render(<DesignManifestPanel />);
    const table = await screen.findByRole('table', { hidden: true });
    const rows = [...table.querySelectorAll('tbody tr')].map((tr) => [...tr.children].map((c) => c.textContent));
    expect(rows).toEqual([
      ['--accent', 'var(--n-emph)', 'var(--n-emph)'],
      ['--n-bg', 'oklch(0.176 0.008 165)', 'oklch(0.979 0.006 150)'],
      ['--n-s-1', '4px', '4px'],
    ]);
    expect(screen.getByText('ledger (default look): 3 tokens, dark and light')).toBeTruthy();
    expect(screen.getByText('theme/kit.css: component classes (1)')).toBeTruthy();
    expect(screen.getByText('.n-card')).toBeTruthy();
    expect(screen.queryByText('.panel')).toBeNull();
  });

  it('shows an honest offline state when the stylesheet is missing', async () => {
    mockFetch({ error: 'stylesheet not found: /nope/styles.css' });
    render(<DesignManifestPanel />);
    await waitFor(() => expect(screen.getByText(/stylesheet not found/)).toBeTruthy());
  });
});
