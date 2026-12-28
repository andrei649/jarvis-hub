// @ts-nocheck
/* H147 — the Skills page: find, open, change, configure, update, install and remove a skill,
   and configure a toolset, with forms. The hub's side of each route is tests/test_h147_skill_manager.py. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, cleanup, within } from '@testing-library/react';
import { SkillManagerPanel, skillMatches } from '../panels/skill-manager';
import { skillText } from '../panels/skill-editor';
import { CONSOLE_PANELS } from '../console-routes';

const OLD = 'a'.repeat(40);
const NEW = 'b'.repeat(40);
const MD = '---\nname: tidy-notes\ndescription: sort notes\n---\n\nRead <img src=x onerror=alert(1)> every note.\n';
let calls, routes, skills, detail;

const reply = (status, data) => ({ ok: status < 400, status, headers: new Headers(), json: async () => data, text: async () => JSON.stringify(data) });
const sent = (path, method = 'POST') => calls.filter((c) => c.path === path && c.method === method).map((c) => c.body);

beforeEach(() => {
  cleanup();
  history.replaceState(null, '', '/v2/console/skills');
  calls = [];
  skills = {
    'tidy-notes': { name: 'tidy-notes', description: 'sort notes', category: 'writing', disabled: false, disabled_channels: [], commands: [{ command: 'tidy' }],
      usage: { origin: 'import', source: 'acme/skills', pinnable: true, use_count: 2, view_count: 0, patch_count: 0 } },
    Weather: { name: 'Weather', description: 'the forecast', category: '', essential: true, disabled_channels: [], commands: [] },
  };
  detail = { name: 'tidy-notes', folder: 'tidy-notes', version: '1.0', agents: [], offered: true, not_offered: '', fingerprint: 'fp-1',
    editable: true, removable: true, not_editable: null, more_files: 0, warnings: [],
    files: [{ path: 'SKILL.md', text: MD, size: 90, truncated: false }, { path: 'references/a.md', text: 'one\n', size: 4, truncated: false },
      { path: 'references/logo.bin', text: null, binary: true, size: 4 }] };
  routes = {
    'GET /skills': () => reply(200, { skills }),
    'GET /api/agents': () => reply(200, { agents: [{ id: 'jarvis', name: 'Jarvis' }, { id: 'howard', name: 'Howard' }] }),
    'GET /api/skills/installed': () => reply(200, detail),
    'GET /api/skills/setup/tidy-notes': () => reply(200, { skill: 'tidy-notes', ready: false, missing: ['NOTES_API_KEY'],
      requirements: [{ name: 'NOTES_API_KEY', set: false, settable: true }], credential_files: [{ path: 'notes.json', present: false }], credential_folder: '/hub/notes' }),
    'GET /api/skills/updates': () => reply(200, { behind: [], unchecked: [], pinned: 0, opted_out: [] }),
    'GET /api/skills/taps': () => reply(200, { taps: [{ id: 'acme--skills', status: 'active', trust: 'community', repo: 'acme/skills', commit: NEW }] }),
    'GET /api/tools/toolsets': () => reply(200, { wired: true, toolsets: [] }),
    'POST /api/skills/batch': (body) => reply(200, body.dry_run
      ? { ok: true, applied: false, fingerprints: { 'tidy-notes': 'fp-1' }, bundle_pins: { kit: 'pin' }, skills: [{ name: body.operations[0].name, change: 'changed', files: [{ file: 'SKILL.md', change: 'changed', diff: '-old\n+new' }] }] }
      : { ok: true, applied: true, skills: [] }),
  };
  global.fetch = vi.fn(async (url, init = {}) => {
    const u = new URL(String(url), 'http://hub.test');
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ path: u.pathname, query: u.search, method, body });
    const route = routes[`${method} ${u.pathname}`];
    return route ? route(body, u) : reply(404, { error: 'no route' });
  });
  HTMLDialogElement.prototype.showModal = vi.fn(function () { this.open = true; });
  HTMLDialogElement.prototype.close = vi.fn(function () { this.open = false; });
});
afterEach(() => history.replaceState(null, '', '/'));

const openSkill = async () => {
  render(<SkillManagerPanel />);
  fireEvent.click(await screen.findByLabelText('open tidy-notes'));
  await screen.findByLabelText('skill tidy-notes');
};
const edit = async (value) => {
  fireEvent.click(await screen.findByRole('button', { name: 'edit' }));
  fireEvent.change(screen.getByLabelText('text of SKILL.md'), { target: { value } });
};

describe('Skills page — H147', () => {
  it('is a page of the Console', () => {
    expect(CONSOLE_PANELS.find((p) => p.id === 'skills')).toMatchObject({ label: 'Skills', component: 'SkillManagerPanel' });
  });

  it('finds a skill by any words of it, and by category', async () => {
    render(<SkillManagerPanel />);
    await screen.findByLabelText('open Weather');
    fireEvent.change(screen.getByLabelText('search installed skills'), { target: { value: 'NOTES acme' } });
    expect(screen.queryByLabelText('open Weather')).toBeNull();
    expect(screen.getByLabelText('open tidy-notes')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('search installed skills'), { target: { value: 'nothing here' } });
    expect(screen.getByText('no installed skill matches')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('search installed skills'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('category'), { target: { value: 'writing' } });
    expect(screen.getAllByTestId('skill-row')).toHaveLength(1);
    expect(skillMatches('x', { commands: [{ command: 'tidy' }] }, 'tidy')).toBe(true);
  });

  it('switches one skill off, and an essential one has no switch', async () => {
    routes['POST /api/skills/switch'] = () => reply(200, { ok: true, changed: ['tidy-notes'] });
    render(<SkillManagerPanel />);
    fireEvent.click(await screen.findByLabelText('tidy-notes is on'));
    await screen.findByText('tidy-notes switched off');
    expect(sent('/api/skills/switch')).toEqual([{ skill: 'tidy-notes', enabled: false }]);
    expect(screen.queryByLabelText('Weather is on')).toBeNull();
  });

  it('opens a skill as text, never as markup, with what it still needs', async () => {
    await openSkill();
    expect(screen.getByLabelText('text of SKILL.md').textContent).toBe(MD);
    expect(document.querySelector('img')).toBeNull();
    expect(await screen.findByLabelText('value for NOTES_API_KEY')).toBeTruthy();
    expect(screen.getByText('file missing')).toBeTruthy();
  });

  it('saves an edit only after a check, as exactly what was checked', async () => {
    await openSkill();
    await edit(MD + 'More.\n');
    expect(screen.queryByRole('button', { name: 'save' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'check' }));
    fireEvent.click(await screen.findByRole('button', { name: 'save' }));
    await waitFor(() => expect(sent('/api/skills/batch')).toHaveLength(2));
    const operations = [{ name: 'tidy-notes', action: 'patch', content: MD + 'More.\n' }];
    expect(sent('/api/skills/batch')).toEqual([{ operations, dry_run: true },
      { operations, dry_run: false, expect_fingerprints: { 'tidy-notes': 'fp-1' }, expect_bundles: { kit: 'pin' } }]);
  });

  it('typing after a check takes the save away until it is checked again', async () => {
    await openSkill();
    await edit(MD + 'More.\n');
    fireEvent.click(screen.getByRole('button', { name: 'check' }));
    await screen.findByRole('button', { name: 'save' });
    fireEvent.change(screen.getByLabelText('text of SKILL.md'), { target: { value: MD + 'Other.\n' } });
    expect(screen.queryByRole('button', { name: 'save' })).toBeNull();
  });

  it('a skill changed since it was opened is not offered for saving, and the edit is kept', async () => {
    await openSkill();
    await edit(MD + 'More.\n');
    routes['POST /api/skills/batch'] = () => reply(200, { ok: true, fingerprints: { 'tidy-notes': 'fp-2' }, skills: [] });
    fireEvent.click(screen.getByRole('button', { name: 'check' }));
    await screen.findByText(/changed since you opened it/);
    expect(screen.queryByRole('button', { name: 'save' })).toBeNull();
    detail = { ...detail, fingerprint: 'fp-2' };
    fireEvent.click(screen.getByRole('button', { name: 'open it as it is now' }));
    await waitFor(() => expect(screen.queryByText(/changed since you opened it/)).toBeNull());
    expect(screen.getByLabelText('text of SKILL.md').value).toBe(MD + 'More.\n');
    fireEvent.click(screen.getByRole('button', { name: 'check' }));
    await screen.findByRole('button', { name: 'save' });
  });

  it('adds, changes and removes supporting files, and never edits one it cannot show whole', async () => {
    await openSkill();
    fireEvent.click(screen.getByRole('button', { name: 'edit' }));
    fireEvent.click(screen.getByRole('button', { name: 'references/logo.bin' }));
    expect(screen.getByText(/not text, so it is not edited here/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'references/a.md' }));
    fireEvent.click(screen.getByRole('button', { name: 'remove this file' }));
    fireEvent.change(screen.getByLabelText('new file'), { target: { value: '../b.md' } });
    expect(screen.getByRole('button', { name: 'add file' }).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('new file'), { target: { value: 'references/b.md' } });
    fireEvent.click(screen.getByRole('button', { name: 'add file' }));
    fireEvent.change(screen.getByLabelText('text of references/b.md'), { target: { value: 'two\n' } });
    fireEvent.click(screen.getByRole('button', { name: 'check' }));
    await waitFor(() => expect(sent('/api/skills/batch')[0]?.operations).toEqual([
      { name: 'tidy-notes', action: 'remove_file', file_path: 'references/a.md' },
      { name: 'tidy-notes', action: 'write_file', file_path: 'references/b.md', file_content: 'two\n' }]));
  });

  it('writes the frontmatter of a new skill itself, and typed text cannot add a field to it', async () => {
    render(<SkillManagerPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'new skill' }));
    const form = within(screen.getByLabelText('new skill', { selector: 'section' }));
    fireEvent.change(form.getByLabelText('Name'), { target: { value: 'Bad Name' } });
    expect(form.getByRole('alert').textContent).toContain('lower-case');
    fireEvent.change(form.getByLabelText('Name'), { target: { value: 'fresh' } });
    fireEvent.change(form.getByLabelText(/^Description/), { target: { value: 'Use when: "x"' } });
    fireEvent.change(form.getByLabelText('Instructions'), { target: { value: '1. Do it.' } });
    fireEvent.click(form.getByRole('button', { name: 'check' }));
    fireEvent.click(await form.findByRole('button', { name: 'create the skill' }));
    await screen.findByText('fresh created');
    expect(sent('/api/skills/batch')[1].operations).toEqual([{ name: 'fresh', action: 'create',
      content: '---\nname: "fresh"\ndescription: "Use when: \\"x\\""\n---\n\n1. Do it.\n' }]);
    expect(skillText('n', 'a\nagents: [all]', 'b')).not.toContain('\nagents:');
  });

  it('uninstalls after showing what still names the skill', async () => {
    const references = [{ skill: 'tidy-notes', left: [{ holder: 'job', name: 'Nightly', id: 'j1', field: 'skills' }] }];
    routes['POST /api/skills/batch'] = (body) => (body.dry_run ? reply(200, { ok: true, fingerprints: { 'tidy-notes': 'fp-1' },
      references_pin: 'refs-1', skills: [], references }) : reply(200, { ok: true, applied: true, skills: [], references }));
    await openSkill();
    fireEvent.click(screen.getByRole('button', { name: 'uninstall' }));
    fireEvent.click(screen.getByRole('button', { name: 'check what names it' }));
    await screen.findByText(/job Nightly/);
    const [trigger] = screen.getAllByRole('button', { name: 'uninstall' });
    fireEvent.click(trigger);
    expect(sent('/api/skills/batch')).toHaveLength(1);      // one click removes nothing
    const again = screen.getAllByRole('button').filter((b) => /confirm|uninstall/i.test(b.textContent || ''));
    fireEvent.click(again[again.length - 1]);
    await screen.findByText(/tidy-notes uninstalled/);
    expect(sent('/api/skills/batch')[1]).toMatchObject({ operations: [{ name: 'tidy-notes', action: 'delete' }], expect_references: 'refs-1' });
    // The skill is gone; what still names it stays on the page, for the owner to change.
    expect(screen.queryByLabelText('skill tidy-notes')).toBeNull();
    expect(screen.getByText(/job Nightly/)).toBeTruthy();
  });

  it('says why a skill cannot be edited and leads to its review', async () => {
    detail = { ...detail, editable: false, removable: false, not_editable: { reason: 'skill_batch_pending_review', detail: "'tidy-notes' awaits the owner's review" } };
    await openSkill();
    expect(screen.queryByRole('button', { name: 'edit' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'uninstall' })).toBeNull();
    expect(screen.getByRole('link', { name: 'review it' }).getAttribute('href')).toBe('/v2/console/pending-skills#skill=tidy-notes');
  });

  it('a skill whose name stops an edit is explained, configured and uninstalled under that name', async () => {
    skills = { 'a/b (v2)': skills['tidy-notes'] };
    detail = { ...detail, name: 'a/b (v2)', editable: false, not_editable: { reason: 'skill_batch_invalid_skill_md', detail: 'its name cannot name a skill folder' } };
    routes[`GET /api/skills/setup/${encodeURIComponent('a/b (v2)')}`] = () => reply(200, { skill: 'a/b (v2)', ready: false, missing: ['K'], requirements: [{ name: 'K', set: false, settable: true }],
      credential_files: [{ path: 'notes.json', present: false, refused: 'invalid_skill' }] });
    render(<SkillManagerPanel />);
    fireEvent.click(await screen.findByLabelText('open a/b (v2)'));
    expect((await screen.findByText(/not editable here/)).textContent).toContain('cannot name a skill folder');
    expect(await screen.findByLabelText('value for K')).toBeTruthy();
    expect(screen.getByText(/cannot name the folder its files go in/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'edit' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'uninstall' }));
    expect(screen.getByRole('button', { name: 'check what names it' }).disabled).toBe(false);
  });

  it('starts "learn a skill" from the page, for the chosen agent', async () => {
    render(<SkillManagerPanel />);
    await screen.findByRole('option', { name: 'Howard' });
    fireEvent.change(screen.getByLabelText('agent that learns it'), { target: { value: 'howard' } });
    routes['POST /api/skills/procedures'] = () => reply(202, { ok: true, pending: true, skill: 'sort' });
    fireEvent.click(screen.getByRole('button', { name: 'learn a skill' }));
    const dialog = within(document.querySelector('dialog'));
    fireEvent.change(document.querySelector('dialog input'), { target: { value: 'sort the notes' } });
    fireEvent.change(dialog.getByLabelText(/^Steps from/), { target: { value: 'open\nsort' } });
    fireEvent.submit(document.querySelector('dialog form'));
    await waitFor(() => expect(sent('/api/skills/procedures')[0]).toMatchObject({ agent: 'howard', description: 'sort the notes', steps: ['open', 'sort'] }));
    expect(dialog).toBeTruthy();
  });

  it('updates all but the held skills, and replaces edits only when asked for that skill', async () => {
    const tap = { kind: 'tap', source: 'acme--skills', installed_commit: OLD, source_commit: NEW, opted_out: false, identifier: null, read_source_first: true };
    const behind = [{ ...tap, skill: 'lint' }, { ...tap, skill: 'held', opted_out: true },
      { ...tap, skill: 'notion', kind: 'catalog', identifier: 'skills/notion', read_source_first: false }];
    routes['GET /api/skills/updates'] = () => reply(200, { behind, unchecked: [{ skill: 'loose', reason: 'no_source', repository: 'acme/other', installed_commit: OLD }], pinned: 4, opted_out: ['held'] });
    routes['POST /api/skills/taps/acme--skills/refresh'] = () => reply(200, { ok: true });
    routes['POST /api/skills/taps/install'] = () => reply(200, { ok: true, quarantined: true });
    routes['POST /api/skills/catalog/install'] = (body) => (body.force ? reply(200, { ok: true, status: 'updated' })
      : reply(409, { ok: false, reason: 'local_edits', files: ['SKILL.md'], error: 'edited' }));
    routes['POST /api/skills/imported/update'] = () => reply(200, { ok: true, quarantined: true });
    render(<SkillManagerPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'update all (2)' }));
    await screen.findByText(/you changed, added or deleted SKILL.md/);
    expect(screen.getByText(/waiting for your review$/)).toBeTruthy();
    expect(sent('/api/skills/taps/install')).toEqual([{ tap: 'acme--skills', skill: 'lint', update: true, expected_commit: OLD, force: false }]);
    expect(calls.findIndex((c) => c.path.endsWith('/refresh'))).toBeLessThan(calls.findIndex((c) => c.path === '/api/skills/taps/install'));
    expect(sent('/api/skills/catalog/install')).toEqual([{ skill: 'skills/notion', repair: true, update: true, force: false }]);
    await waitFor(() => expect(screen.getByRole('button', { name: 'replace my changes to notion' }).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'replace my changes to notion' }));
    const armed = screen.getAllByRole('button').filter((b) => /replace my changes|confirm/i.test(b.textContent || ''));
    fireEvent.click(armed[armed.length - 1]);
    await waitFor(() => expect(sent('/api/skills/catalog/install')[1]?.force).toBe(true));
    await waitFor(() => expect(screen.getByRole('button', { name: 'update all (2)' }).disabled).toBe(false));
    fireEvent.change(screen.getByLabelText('commit for loose'), { target: { value: NEW } });
    fireEvent.click(screen.getByRole('button', { name: 'move loose to that commit' }));
    await waitFor(() => expect(sent('/api/skills/imported/update')).toEqual([{ skill: 'loose', commit: NEW, expected_commit: OLD, force: false }]));
  });

  it('offers no replacement where the hub says that none can work', async () => {
    const row = { kind: 'catalog', source: 'hermes-catalog', skill: 'notion', installed_commit: OLD, source_commit: NEW, opted_out: false, identifier: 'skills/notion', read_source_first: false };
    routes['GET /api/skills/updates'] = () => reply(200, { behind: [row], unchecked: [], pinned: 1, opted_out: [] });
    routes['POST /api/skills/catalog/install'] = () => reply(409, { ok: false, reason: 'not_plain', files: ['references'], error: 'references is a file where it has a folder. Move it out' });
    render(<SkillManagerPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'update notion' }));
    await screen.findByText(/references is a file where it has a folder. Move it out/);
    expect(screen.queryByRole('button', { name: /replace my changes/ })).toBeNull();
  });

  it('asks before it updates a skill whose origin the hub cannot vouch for, and never offers that for a changed record', async () => {
    const row = { kind: 'tap', source: 'acme--skills', installed_commit: OLD, source_commit: NEW, opted_out: false, identifier: null, read_source_first: false };
    routes['GET /api/skills/updates'] = () => reply(200, { behind: [{ ...row, skill: 'lint' }, { ...row, skill: 'odd' }],
      unchecked: [{ skill: 'site', reason: 'no_source', repository: null, address: 'https://docs.example.com/x', installed_commit: OLD }], pinned: 3, opted_out: [] });
    const locked = { from: 'acme/skills', revision: OLD, files: [{ path: 'SKILL.md', sha256: 'c' }], differs: [] };
    routes['GET /api/skills/lock'] = () => reply(200, { skills: [{ ...locked, skill: 'fine', state: 'verified' },
      { ...locked, skill: 'lint', state: 'not_locked' }, { ...locked, skill: 'odd', state: 'mismatch', differs: ['source_repository'] }] });
    routes['POST /api/skills/taps/install'] = (body) => (body.skill === 'odd' ? reply(409, { ok: false, reason: 'lock_mismatch', error: 'another program changed the install record' })
      : body.force ? reply(200, { ok: true, quarantined: true }) : reply(409, { ok: false, reason: 'not_locked', error: 'the folder says it came from acme/skills' }));
    render(<SkillManagerPanel />);
    await screen.findByText(/1 of 3 skills are locked to their source · 2 to look at/);
    expect(screen.getByText(/changed its install record \(source_repository\)/)).toBeTruthy();
    expect(screen.getByText(/its source https:\/\/docs.example.com\/x is not on your list/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'update all (2)' }));
    const sure = await screen.findByRole('button', { name: 'update lint from the source it names' });
    await screen.findByText(/another program changed the install record/);
    expect(screen.queryByRole('button', { name: 'update odd from the source it names' })).toBeNull();
    expect(sent('/api/skills/taps/install').every((b) => b.force === false)).toBe(true);
    await waitFor(() => expect(sure.disabled).toBe(false));
    fireEvent.click(sure);
    const armed = screen.getAllByRole('button').filter((b) => /it is right|confirm/i.test(b.textContent || ''));
    fireEvent.click(armed[armed.length - 1]);
    await waitFor(() => expect(sent('/api/skills/taps/install').at(-1)).toMatchObject({ skill: 'lint', force: true }));
  });

  it('asks to add a website source by its address, and a registry find by what the hub names', async () => {
    routes['POST /api/skills/taps'] = (body) => (body.kind === 'clawhub' ? reply(409, { error: 'exists', detail: 'on your list already' })
      : reply(202, { ok: true, task_id: 9, tap: { address: body.address, skills: 2, revision: 'ab'.repeat(32) } }));
    routes['POST /api/skills/registries/search'] = () => reply(200, { results: [{ registry: 'clawhub', name: 'lint', from: 'acme', description: '<b>x</b>', installs: 5, add: { kind: 'clawhub', address: 'acme/lint' } }] });
    render(<SkillManagerPanel />);
    fireEvent.change(await screen.findByLabelText('address of the source'), { target: { value: ' https://docs.example.com ' } });
    fireEvent.click(screen.getByRole('button', { name: 'ask to add source' }));
    await screen.findByText(/approval card #9 queued for https:\/\/docs.example.com · 2 skills · sha256 abababababab/);
    fireEvent.change(screen.getByLabelText('registry'), { target: { value: 'clawhub' } });
    fireEvent.change(screen.getByLabelText('search a public registry'), { target: { value: 'lint' } });
    fireEvent.click(screen.getByRole('button', { name: 'search registry' }));
    fireEvent.click(await screen.findByRole('button', { name: 'ask to add lint from acme' }));
    await screen.findByText(/not asked · on your list already/);
    expect(sent('/api/skills/registries/search')).toEqual([{ registry: 'clawhub', q: 'lint' }]);
    expect(sent('/api/skills/taps')).toEqual([{ kind: 'well-known', address: 'https://docs.example.com', trust: 'community' },
      { kind: 'clawhub', address: 'acme/lint', trust: 'community' }]);
  });

  it('previews and scans a skill of one source before it installs it', async () => {
    const found = { tap: 'acme--skills', slug: 'lint', trust: 'community', commit: NEW, installable: true, install: 'import', description: 'checks' };
    routes['GET /api/skills/taps/search'] = () => reply(200, { matched: 60, results: [found] });
    routes['POST /api/skills/taps/preview'] = () => reply(200, { ...found, skill: 'lint', repository: 'acme/skills', folder: 'skills/lint', access: { required_env: ['KEY'] },
      scan: { findings: 2, complete: true, injection: [{ path: 'SKILL.md', flags: ['override'] }], code: [{ path: 'references/x.sh', line: 3, rule: 'r', message: 'pipes to a shell' }], problems: [], not_scanned: ['references/a.rb'] },
      files: [{ path: 'SKILL.md', text: '<script>x</script>', size: 9 }], more_files: 0 });
    routes['POST /api/skills/taps/install'] = () => reply(200, { ok: true, quarantined: true });
    render(<SkillManagerPanel />);
    await screen.findByRole('option', { name: 'acme--skills' });
    fireEvent.change(screen.getByLabelText('skill source'), { target: { value: 'acme--skills' } });
    fireEvent.change(screen.getByLabelText('search all skill sources'), { target: { value: 'lint' } });
    fireEvent.click(screen.getByRole('button', { name: 'search' }));
    fireEvent.click(await screen.findByLabelText('preview lint from acme--skills'));
    const pane = within(await screen.findByTestId('source-preview'));
    expect(pane.getByText('2 finding(s)')).toBeTruthy();
    expect(pane.getByText(/reads like an instruction to the model/)).toBeTruthy();
    expect(pane.getByText(/pipes to a shell/)).toBeTruthy();
    expect(pane.getByText('references/a.rb').parentElement.textContent).toContain('not scanned whole');
    expect(pane.getByLabelText('text of SKILL.md').textContent).toBe('<script>x</script>');
    expect(sent('/api/skills/taps/install')).toEqual([]);
    expect(calls.find((c) => c.path === '/api/skills/taps/search').query).toBe('?q=lint&limit=40&tap=acme--skills');
    fireEvent.click(screen.getByRole('button', { name: 'show more' }));
    await waitFor(() => expect(calls.filter((c) => c.path === '/api/skills/taps/search')[1].query).toContain('limit=100'));
    fireEvent.click(await screen.findByLabelText('install lint from acme--skills'));
    await screen.findByText(/quarantined, pending your review/);
  });

  it('configures a toolset with controls and the provider card, and shows an unset variable by name', async () => {
    routes['GET /api/tools/toolsets'] = () => reply(200, { wired: true, toolsets: [{ id: 'web', label: 'Web', about: 'search', available: true, integrations: 'search',
      tools: [{ name: 'web_search', available: true, approval: false }], settings: [{ category: 'llm', key: 'cap' }, { category: 'llm', key: 'pinned' }],
      env: [{ name: 'NERVA_WEB_BACKEND', set: false }], pages: ['sandbox'] }] });
    routes['GET /api/admin/settings/llm'] = () => reply(200, { llm: [{ key: 'cap', kind: 'number', label: 'Searches per turn', value: 3 },
      { key: 'pinned', kind: 'toggle', label: 'Pinned', value: true, managed: { source: 'file' } }, { key: 'other', kind: 'text', label: 'Not this one', value: '' }] });
    routes['PUT /api/admin/settings/llm'] = () => reply(422, { error: 'invalid settings', details: ['cap must be at least 0'] });
    routes['GET /api/admin/integrations'] = () => reply(200, { integrations: ['search', 'model'].map((kind) => ({ id: `${kind}-one`, kind, name: kind, display_name: `${kind} one`,
      status: 'not_set_up', selected: false, selectable: true, choice_editable: true, models: [], key: { names: ['K'], name: 'K', set: false, editable: true, own: false, shared_with: [] },
      facts: { host: 'example.com', data_policy: 'unknown', price_known: 'no', price_note: '', receives: 'queries' } })) });
    render(<SkillManagerPanel />);
    fireEvent.click(await screen.findByRole('tab', { name: 'Tools' }));
    fireEvent.click(await screen.findByLabelText('configure toolset Web'));
    const drawer = within(await screen.findByLabelText('configure Web'));
    fireEvent.change(await drawer.findByLabelText('Searches per turn'), { target: { value: '-1' } });
    expect(drawer.getByText(/managed by your administrator/)).toBeTruthy();
    expect(drawer.queryByText('Not this one')).toBeNull();
    expect(drawer.getByText('NERVA_WEB_BACKEND').parentElement.textContent).toContain('not set');
    fireEvent.click(drawer.getByLabelText('save llm settings'));
    await drawer.findByText(/cap must be at least 0/);
    expect(sent('/api/admin/settings/llm', 'PUT')).toEqual([{ values: { cap: -1 } }]);
    expect(drawer.queryByText('model one')).toBeNull();
    fireEvent.click(await drawer.findByLabelText('configure search one'));
    expect(drawer.getByLabelText('API key for search one')).toBeTruthy();
  });

  it('changes nothing while the demo sample is on', async () => {
    history.replaceState(null, '', '/v2/console/skills?demo=1');
    render(<SkillManagerPanel />);
    const row = await screen.findByLabelText('tidy-notes is on');
    expect(row.disabled).toBe(true);
    for (const name of ['new skill', 'learn a skill']) expect(screen.getByRole('button', { name }).disabled).toBe(true);
    fireEvent.click(screen.getByLabelText('open tidy-notes'));
    await screen.findByLabelText('skill tidy-notes');
    fireEvent.click(screen.getByRole('button', { name: 'uninstall' }));
    expect(screen.getByRole('button', { name: 'check what names it' }).disabled).toBe(true);
    expect((await screen.findByLabelText('remove acme--skills')).disabled).toBe(true);
    expect(calls.every((c) => c.method === 'GET')).toBe(true);
  });
});
