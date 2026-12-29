// @ts-nocheck
/* H647 — what a skill may do or needs, in words: an update starts with what is new, an answer the
   hub could not give is said, and a chosen ZIP is read before it can be installed. */
import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react';
import { SkillAsks } from './skill-asks';
import { MarketplaceAdminPanel } from './marketplace-admin';

beforeEach(() => { cleanup(); try { localStorage.clear(); localStorage.setItem('hud.admin_token', 'adm'); } catch { /* ignore */ } });

describe('SkillAsks', () => {
  it('names each kind and leaves out what the package does not ask for', () => {
    render(<SkillAsks asks={{ code: ['main.py'], secrets: ['SOIL_KEY'], agents: ['*'], programs: ['a.sh'], more: { programs: 12 } }} />);
    const text = screen.getByTestId('skill-asks').textContent;
    expect(text).toContain('Nerva runs it inside itself after you approve the skill: main.py');
    expect(text).toContain('Asks you for these values, and its own code receives them: SOIL_KEY');
    expect(text).toContain('Offered to: every agent');
    expect(text).toContain('a.sh and 12 more');
    expect(text).not.toContain('packages');
    expect(screen.queryByTestId('skill-asks-new')).toBeNull();
  });

  it('starts an update with what is new and the code that changes', () => {
    const view = render(<SkillAsks update asks={{ code: ['main.py'], agents: ['friday'] }} added={{ code: ['main.py'] }} changedCode={['scripts/a.sh']} />);
    expect(screen.getByTestId('skill-asks-new').textContent).toContain('New in this version');
    expect(screen.getByTestId('skill-asks').textContent).toContain('Its code changes: scripts/a.sh');
    view.rerender(<SkillAsks update asks={{ agents: ['friday'] }} added={{}} />);
    expect(screen.queryByTestId('skill-asks-new')).toBeNull();
    expect(screen.getByTestId('skill-asks').textContent).toContain('asks for nothing the installed one did not');
  });

  it('says so when the hub could not read it, and speaks Romanian on a Romanian page', () => {
    render(<SkillAsks asks={null} />);
    expect(screen.getByTestId('skill-asks').textContent).toContain('could not be read');
    cleanup();
    localStorage.setItem('nerva-lang', 'ro');
    document.documentElement.lang = 'ro';
    render(<SkillAsks asks={{ commands: ['sol'] }} />);
    const text = screen.getByTestId('skill-asks').textContent;
    document.documentElement.lang = 'en';
    expect(text).toMatch(/Answers a message that starts with|Răspunde la un mesaj care începe cu/);
  });
});

describe('a ZIP from elsewhere', () => {
  const PREVIEW = '/api/skills/marketplace/zip-preview';
  const INSTALL = '/api/skills/marketplace/install-zip';
  let posts, preview;
  beforeEach(() => {
    posts = [];
    preview = [200, { name: 'litres', installed: true, added: ['scripts/more.sh'], changed: ['main.py'], removed: [], unchanged: 1,
      privileges: { code: ['main.py'], programs: ['scripts/more.sh'] }, added_privileges: { programs: ['scripts/more.sh'] },
      changed_code: ['main.py'], scan: { verdict: 'safe', decision: 'allow', findings: [] } }];
    global.fetch = vi.fn(async (url, init = {}) => {
      const path = String(url).replace(/^https?:\/\/[^/]+/, '');
      if ((init.method || 'GET') === 'POST') posts.push(path);
      const [status, body] = path === PREVIEW ? await preview : path === INSTALL ? [200, { ok: true }] : path === '/skills' ? [200, { skills: {} }] : [200, {}];
      return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) };
    });
  });
  const choose = () => fireEvent.change(screen.getByLabelText('skill package zip'), { target: { files: [new File([new Uint8Array([1])], 'l.zip')] } });
  const button = () => screen.getByRole('button', { name: 'install package' });

  it('is read by the hub first, and what is new is on the page before the button works', async () => {
    let answer;
    const later = preview;
    preview = new Promise((settle) => { answer = () => settle(later); });
    render(<MarketplaceAdminPanel />);
    choose();
    await screen.findByText('reading the package…');
    expect(button().disabled).toBe(true);
    answer();
    const shown = await screen.findByLabelText('what this package would install');
    expect(shown.textContent).toContain('replaces the installed files');
    expect(shown.textContent).toContain('New in this version');
    expect(shown.textContent).toContain('Its code changes: main.py');
    expect(posts).toEqual([PREVIEW]);
    fireEvent.click(button());
    await waitFor(() => expect(posts).toEqual([PREVIEW, INSTALL]));
  });

  it('cannot be installed when the check refuses it, and an unreadable one is said', async () => {
    preview[1].scan = { verdict: 'dangerous', decision: 'refuse', findings: [] };
    render(<MarketplaceAdminPanel />);
    choose();
    await screen.findByText(/Package check: dangerous/);
    expect(button().disabled).toBe(true);
    preview = [422, { error: 'this is not a skill package that can be installed' }];
    choose();
    await screen.findByText(/could not be read before installing: this is not a skill package/);
    expect(button().disabled).toBe(false);
  });
});
