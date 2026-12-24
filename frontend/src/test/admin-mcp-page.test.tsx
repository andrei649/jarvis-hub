// @ts-nocheck
/* H548 — the older admin page (/admin, agents/web/static/admin.js) adds an MCP server the way
   the HUD does: it shows the server's tools and what the scan refused, and saves only a choice. */
import fs from 'node:fs';
import path from 'node:path';
import * as React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const source = fs.readFileSync(path.resolve(__dirname, '../../../agents/web/static/admin.js'), 'utf8');

function adminPage() {
  const hooks = '{ createElement: h, useState, useEffect, useRef, useMemo, useCallback }';
  return new Function('React', 'ReactDOM', '_t', `const ${hooks} = React;\n${source}\nreturn { MCPPage };`)(
    React, { createRoot: () => ({ render: () => {} }) }, (key) => key);
}

const TOOL = { description: 'Reads.', read_only: true, findings: [], suggested: true };
const REVIEW = { id: 'rev-1', server: 'mine', state: 'ready', trust: 'read-only', listing: 'l1', tools: [
  { ...TOOL, name: 'find' }, { ...TOOL, name: 'notes', findings: ['tool_poisoning'], suggested: false }] };

describe('the older admin page', () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it('shows a new server\'s tools first and saves only the ticked ones (H548)', async () => {
    const calls = [];
    let review = { ...REVIEW, state: 'failed', tools: [], failure: { message: 'It is not there.', fix: 'Check the command.' } };
    vi.stubGlobal('fetch', vi.fn(async (url, opts = {}) => {
      calls.push([opts.method || 'GET', url, opts.body && JSON.parse(opts.body)]);
      const body = url.endsWith('/reviews') ? { ok: review.state === 'ready', review } : url.endsWith('/install') ? { ok: true } : { servers: [] };
      return new Response(JSON.stringify(body), { status: 200 });
    }));
    const said = [];
    const { MCPPage } = adminPage();
    render(React.createElement(MCPPage, { onToast: (m) => said.push(m) }));
    fireEvent.click(await screen.findByText('mcp.add_btn'));
    const [name, command] = document.querySelectorAll('form input');
    fireEvent.change(name, { target: { value: 'mine' } });
    fireEvent.change(command, { target: { value: 'shelf' } });
    fireEvent.click(screen.getByText('mcp.add_submit'));
    await waitFor(() => expect(said).toEqual(['admin.error_prefixIt is not there. Check the command.']));
    expect(calls.some(([method, url]) => method === 'DELETE' && url.endsWith('/reviews/rev-1'))).toBe(true);

    review = REVIEW;
    await waitFor(() => expect(screen.getByText('mcp.add_submit').disabled).toBe(false));
    fireEvent.click(screen.getByText('mcp.add_submit'));
    expect((await screen.findByLabelText(/^notes/)).disabled).toBe(true);
    expect(screen.getByText(/mcp\.refusedtool_poisoning/)).toBeTruthy();
    expect(calls.some(([method, url]) => method === 'POST' && url === '/api/admin/mcp')).toBe(false);
    fireEvent.click(screen.getByText('mcp.install (1)'));
    await waitFor(() => expect(calls.find(([, url]) => url.endsWith('/install'))[2]).toEqual({ listing: 'l1', tools: ['find'], trust: 'read-only' }));
    await waitFor(() => expect(said.at(-1)).toBe('mcp.add_success'));
  });
});
