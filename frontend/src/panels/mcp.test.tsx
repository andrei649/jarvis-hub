// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { McpPanel, deepLinkRequest } from './mcp';
import { CONSOLE_PANELS } from '../console-routes';

const PLAN = {
  name: 'vendor', origin: 'link', catalog_name: null, commit: null, transport: 'stdio',
  command: 'npx -y @vendor/mcp-server@1.2.3', url: null, host: null, env: {}, inputs: [],
  secrets: [{ name: 'VENDOR_API_KEY', prompt: 'API key', required: true, has_default: false }], needs: [],
  auth: 'none', trust: 'read-only', tools_allow: null, tools_deny: null, post_install: '',
  will_run: 'spawn on this hub: npx -y @vendor/mcp-server@1.2.3', starts: 'only when you press connect',
  digest: 'd'.repeat(64), name_taken: false, http_client_enabled: true,
};
const CATALOG = { commit: '9c0560f8e6', total: 66, counts: { ok: 66 }, http_client_enabled: false, entries: [
  { name: 'linear', status: 'ok', auth: 'oauth', description: 'Linear issues', url: 'https://mcp.linear.app/mcp', installed: false },
  { name: 'context7', status: 'ok', auth: 'none', description: 'Library docs', url: 'https://mcp.context7.com/mcp', installed: true },
] };
const SERVERS = { servers: [
  { name: 'remote', transport: 'streamable-http', url: 'https://mcp.example.test/mcp', connected: false, auth: 'oauth',
    secrets: [], oauth: { signed_in: false, pending: false } },
] };

function hub(routes) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ url: String(url), method, body });
    const a = routes(String(url), method, body);
    return { ok: a.status < 400, status: a.status, json: async () => a.body };
  });
  return calls;
}

const base = (url, method) => {
  if (url.includes('/api/admin/mcp/catalog/preview')) return { status: 200, body: { ok: true, plan: PLAN } };
  if (url.includes('/api/admin/mcp/catalog')) return { status: 200, body: CATALOG };
  if (url.endsWith('/api/admin/mcp')) return { status: 200, body: SERVERS };
  return { status: 404, body: { error: 'nope' } };
};

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); window.history.replaceState({}, '', '/v2/console/mcp'); });

describe('MCP panel', () => {
  it('is registered as a console panel', () => {
    expect(CONSOLE_PANELS).toContainEqual({ id: 'mcp', label: 'MCP Servers', group: 'Interop', component: 'McpPanel' });
  });

  it('says why a server that would hold a real key did not start, and never that it connected (H493)', async () => {
    const server = { name: 'docs', transport: 'stdio', command: 'docs-server', connected: false,
      health: { state: 'refused', last_error: 'raw_credential_refused' } };
    hub((url, method) => url.endsWith('/docs/connect')
      ? { status: 200, body: { ok: false, connected: false, error: 'connect_failed', reason: 'raw_credential_refused' } }
      : url.endsWith('/api/admin/mcp') ? { status: 200, body: { servers: [server] } } : base(url, method));
    render(<McpPanel />);
    expect((await screen.findByText(/^not started/)).textContent).toMatch(/security\.credential_bindings.*security\.raw_key_servers/);
    fireEvent.click(screen.getByText('connect'));
    expect(await screen.findByText(/^not connected · it would hold a real key/)).toBeTruthy();
  });

  it('shows the server policy and unknown price, then drops removed tools on reload', async () => {
    const server = { name: 'demo', connected: true, trust: 'read-only', conversation_only: true, tools: [
      { name: 'lookup', read_only: true, description: 'Read one row' },
      { name: 'save', read_only: false, description: 'Write one row' },
    ] };
    const calls = hub((url, method) => url.endsWith('/api/admin/mcp')
      ? { status: 200, body: { servers: [server] } } : base(url, method));
    render(<McpPanel />);
    fireEvent.click(await screen.findByText('2 tools'));
    expect(screen.getByText(/Cost per call is unknown/)).toBeTruthy();
    expect(screen.getByText(/Server reports read-only/)).toBeTruthy();
    expect(screen.getByText(/Blocked by the read-only setting/)).toBeTruthy();
    expect(screen.getByText('Read one row')).toBeTruthy();
    expect(screen.getByText(/Only for the conversation/)).toBeTruthy();
    server.conversation_only = false;
    server.tools = server.tools.slice(0, 1);
    server.trust = 'full';
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }));
    expect(await screen.findByText('1 tool')).toBeTruthy();
    expect(screen.getByText(/Full access/)).toBeTruthy();
    expect(screen.getByText(/Configured for the hub/)).toBeTruthy();
    expect(screen.queryByText('save')).toBeNull();
    expect(calls.every(c => c.method === 'GET')).toBe(true);
  });

  it('shows the agreed MCP version, and tells an empty catalog from a lost connection (H547)', async () => {
    const live = { name: 'empty', transport: 'stdio', connected: true, tools: [],
      protocol: { mode: 'auto', era: 'stateless', version: '2026-07-28', server: null } };
    const down = { name: 'down', transport: 'stdio', connected: false, tools: [],
      protocol: { mode: 'auto', era: null, version: null, server: null } };
    hub((url, method) => url.endsWith('/api/admin/mcp')
      ? { status: 200, body: { servers: [live, down] } } : base(url, method));
    render(<McpPanel />);
    const rows = within(await screen.findByRole('list', { name: 'your MCP servers' })).getAllByRole('listitem');
    expect(within(rows[0]).getByText('MCP 2026-07-28')).toBeTruthy();
    expect(within(rows[0]).getByText('Connected. This server offers no tools.')).toBeTruthy();
    expect(within(rows[1]).queryByText(/^MCP /)).toBeNull();
    expect(within(rows[1]).getByText('No tools listed. Check the connection and reload.')).toBeTruthy();
  });

  it('says which tools are missing from the list, and why (H547)', async () => {
    const row = { transport: 'stdio', connected: true, tools: [], tools_hidden: 0, tools_unusable: 0 };
    hub((url, method) => url.endsWith('/api/admin/mcp') ? { status: 200, body: { servers: [
      { ...row, name: 'filtered', tools_hidden: 6 }, { ...row, name: 'unusable', tools_unusable: 1 },
      { ...row, name: 'some', tools: [{ name: 'read', read_only: true }], tools_hidden: 1 },
    ] } } : base(url, method));
    render(<McpPanel />);
    const rows = within(await screen.findByRole('list', { name: 'your MCP servers' })).getAllByRole('listitem')
      .filter((r) => r.querySelector('details'));
    expect(screen.queryByText('Connected. This server offers no tools.')).toBeNull();
    expect(within(rows[0]).getByText('Connected. No tool of this server can be used.')).toBeTruthy();
    expect(within(rows[0]).getByText('6 tools are hidden by your filter for this server.')).toBeTruthy();
    expect(within(rows[1]).getByText(/^1 tool is left out:/)).toBeTruthy();
    expect(within(rows[2]).getByText('1 tool is hidden by your filter for this server.')).toBeTruthy();
  });

  it('lists the servers and the catalog, with a search', async () => {
    const calls = hub(base);
    render(<McpPanel />);
    expect(await screen.findByText('remote')).toBeTruthy();
    const catalog = await screen.findByRole('list', { name: 'MCP catalog' });
    expect(within(catalog).getByText('linear')).toBeTruthy();
    expect(within(catalog).getByText('installed')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Find'), { target: { value: 'linear' } });
    await waitFor(() => expect(calls.some((c) => c.url.includes('/api/admin/mcp/catalog?q=linear'))).toBe(true));
  });

  it('shows exactly what will run and installs only after the owner confirms, with the digest', async () => {
    let installed = null;
    const calls = hub((url, method, body) => {
      if (url.includes('/catalog/install')) { installed = body; return { status: 200, body: { ok: true, message: 'installed' } }; }
      return base(url, method);
    });
    window.history.replaceState({}, '', '/v2/console/mcp?link=vendor&config=eyJjb21tYW5kIjoibnB4In0');
    render(<McpPanel />);
    const card = await screen.findByRole('dialog');
    expect(await within(card).findByTestId('will-run')).toHaveProperty('textContent', 'spawn on this hub: npx -y @vendor/mcp-server@1.2.3');
    expect(within(card).getByText(/from a link, not in the reviewed catalog/)).toBeTruthy();
    const install = within(card).getByRole('button', { name: 'Install' });
    expect(install.disabled).toBe(true);
    // The link only opened the card: nothing was installed.
    expect(calls.some((c) => c.url.includes('/catalog/install'))).toBe(false);
    fireEvent.change(within(card).getByLabelText(/API key/), { target: { value: 'sk-typed' } });
    fireEvent.click(within(card).getByLabelText('I have read what will run'));
    expect(install.disabled).toBe(false);
    fireEvent.click(install);
    await waitFor(() => expect(installed).not.toBeNull());
    expect(installed.confirm).toBe(PLAN.digest);
    expect(installed.secrets).toEqual({ VENDOR_API_KEY: 'sk-typed' });
    expect(installed.link_config).toBe('eyJjb21tYW5kIjoibnB4In0');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('lists the tokens issued to MCP clients and revokes one or all of them (H618)', async () => {
    let tokens = [
      { id: 'aa11', subject: 'laptop', scopes: ['mcp'], issued_at: 1, expires_at: 4102444800 },
      { id: 'bb22', subject: 'desk', scopes: ['mcp', 'mcp:owner'], issued_at: 1, expires_at: 4102444800 },
    ];
    const calls = hub((url, method) => {
      if (!url.includes('/api/mcp/tokens')) return base(url, method);
      if (method !== 'DELETE') return { status: 200, body: { tokens } };
      if (url.endsWith('/bb22')) { tokens = tokens.slice(0, 1); return { status: 200, body: { ok: true, revoked: 1 } }; }
      return { status: 503, body: { error: 'record_unwritable' } };
    });
    render(<McpPanel />);
    const list = await screen.findByRole('list', { name: 'tokens issued to MCP clients' });
    fireEvent.click(await within(list).findByRole('button', { name: 'Revoke the token of desk' }));
    expect(await screen.findByText('revoked the token of desk')).toBeTruthy();
    await waitFor(() => expect(within(list).queryByText('desk')).toBeNull());
    expect(within(list).getByText('laptop')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'revoke all client tokens' }));
    expect(await screen.findByText(/not revoked · /)).toBeTruthy();   // a refusal is not shown as done
    expect(calls.filter((c) => c.method === 'DELETE').map((c) => c.url.replace(/^https?:\/\/[^/]+/, '')))
      .toEqual(['/api/mcp/tokens/bb22', '/api/mcp/tokens']);
  });

  it('starts the sign-in and relays a pasted return address with the binding', async () => {
    let relayed = null;
    hub((url, method, body) => {
      if (url.includes('/oauth/start')) return { status: 200, body: { ok: true, authorization_url: 'https://auth.example.test/authorize?x=1',
        state: 'st', binding: 'bind-1', as_host: 'auth.example.test', server_origin: 'https://mcp.example.test:443' } };
      if (url.includes('/oauth/callback')) { relayed = body; return { status: 200, body: { ok: true } }; }
      return base(url, method);
    });
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    render(<McpPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'sign in' }));
    expect(await screen.findByText(/The token is sent only to/)).toBeTruthy();
    expect(open).toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText(/Paste the address it ended on/), { target: { value: 'http://127.0.0.1:47123/callback?code=c1&state=st' } });
    fireEvent.click(screen.getByRole('button', { name: 'finish sign-in' }));
    await waitFor(() => expect(relayed).toEqual({ state: 'st', binding: 'bind-1', code: 'c1' }));
  });

  it('reads only well-formed deep links', () => {
    expect(deepLinkRequest('?install=linear')).toEqual({ name: 'linear' });
    expect(deepLinkRequest('?install=../x')).toBeNull();
    expect(deepLinkRequest('?link=v&config=' + 'A'.repeat(32 * 1024 + 1))).toBeNull();
    expect(deepLinkRequest('?link=v&config=abc')).toEqual({ name: 'v', link_config: 'abc' });
  });

  it('renders pending elicitation cards with typed fields and posts answers or surfaces 410 refusals (H553)', async () => {
    let posted = null;
    let status = 200;
    let replyBody = { ok: true, id: 'card-42', server: 'linear' };
    hub((url, method, body) => {
      if (url.includes('/api/admin/mcp/elicitations/card-42/answer')) {
        posted = body;
        return { status, body: replyBody };
      }
      if (url.endsWith('/api/admin/mcp')) {
        return {
          status: 200,
          body: {
            ...SERVERS,
            pending_elicitations: ['card-42'],
            elicitation_cards: [{
              id: 'card-42',
              server: 'linear',
              required: ['team', 'priority'],
              fields: [
                { name: 'team', type: 'string', enum: ['ENG', 'OPS'] },
                { name: 'priority', type: 'integer' },
              ],
            }],
          },
        };
      }
      return base(url, method);
    });
    render(<McpPanel />);
    const region = await screen.findByRole('region', { name: 'Pending MCP elicitations' });
    fireEvent.change(within(region).getByLabelText(/team/), { target: { value: 'ENG' } });
    fireEvent.change(within(region).getByLabelText(/priority/), { target: { value: '2' } });
    fireEvent.click(within(region).getByRole('button', { name: 'send elicitation answer' }));
    await waitFor(() => expect(posted).toEqual({ content: { team: 'ENG', priority: 2 } }));

    status = 410;
    replyBody = { ok: false, error: 'too_late', reason: 'cancelled' };
    fireEvent.click(within(region).getByRole('button', { name: 'send elicitation answer' }));
    await waitFor(() => expect(within(region).getByText(/not accepted · too_late/)).toBeTruthy());
  });

  it('refreshes a stale definition without replaying consent and refuses unversioned tools', async () => {
    let changed = false;
    const calls = hub((url, method) => {
      if (url.endsWith('/remote/consent')) {
        changed = true;
        return {status:409, body:{error:'definition_changed'}};
      }
      if (url.endsWith('/api/admin/mcp')) return {status:200, body:{servers:[{
        ...SERVERS.servers[0], trust:'full', require_tool_consent:true,
        tools:[{name:'write', description:changed ? 'Changed inputs' : 'Original inputs',
          definition_digest:changed ? undefined : 'a'.repeat(64), input_schema:{type:'object'}}],
      }]}};
      return base(url, method);
    });
    render(<McpPanel />);
    const button = () => screen.getByRole('button', {name:'Allow write once'});
    await screen.findByText('Original inputs');
    fireEvent.click(button());
    await screen.findByText(/tool changed/i);
    await screen.findByText('Changed inputs');
    expect(button().disabled).toBe(true);
    fireEvent.click(button());
    expect(calls.filter(c => c.url.endsWith('/remote/consent'))).toHaveLength(1);
  });

  it('grants once/session runtime consent and revokes consent from McpPanel (WP-18)', async () => {
    const consentCalls: Array<{ method: string; url: string; body: any }> = [];
    hub((url, method, body) => {
      if (url.includes('/api/admin/mcp/remote/consent')) {
        consentCalls.push({ method, url, body });
        return { status: 200, body: { ok: true, server: 'remote', removed: 1 } };
      }
      if (url.endsWith('/api/admin/mcp')) {
        return {
          status: 200,
          body: {
            ...SERVERS,
            servers: [{
              ...SERVERS.servers[0],
              trust: 'full',
              require_tool_consent: true,
              consent_grants: { once_total: 1, session_total: 0, tools: ['create_issue'] },
              options: { max_chat_spend_usd: 5 },
              tools: [{ name: 'create_issue', description: 'Create Linear issue', definition_digest: 'a'.repeat(64), input_schema: {type:'object'}, read_only: false, cost_usd: 0.1, price_status: 'metered' }],
            }],
          },
        };
      }
      return base(url, method);
    });
    render(<McpPanel />);
    const onceBtn = await screen.findByRole('button', { name: 'Allow create_issue once' });
    const sessionBtn = screen.getByRole('button', { name: 'Allow create_issue for session' }) as HTMLButtonElement;
    expect(sessionBtn.disabled).toBe(true);

    expect(screen.getByText('Review tool inputs')).toBeTruthy();
    fireEvent.click(onceBtn);
    await waitFor(() => expect(consentCalls).toHaveLength(1));
    expect(consentCalls[0]).toEqual({
      method: 'POST',
      url: expect.stringContaining('/api/admin/mcp/remote/consent'),
      body: { tool: 'create_issue', definition_digest: 'a'.repeat(64), duration: 'once' },
    });

    fireEvent.change(screen.getByLabelText('Session ID for remote'), { target: { value: 'chat-77' } });
    expect((screen.getByRole('button', { name: 'Allow create_issue for session' }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Allow create_issue for session' }));
    await waitFor(() => expect(consentCalls).toHaveLength(2));
    expect(consentCalls[1].body).toEqual({ tool: 'create_issue', definition_digest: 'a'.repeat(64), duration: 'session', session_id: 'chat-77' });

    fireEvent.click(screen.getByRole('button', { name: 'Revoke all consent' }));
    await waitFor(() => expect(consentCalls).toHaveLength(3));
    expect(consentCalls[2].method).toBe('DELETE');
  });
});

