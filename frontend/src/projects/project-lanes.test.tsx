import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { V2 } from '../data';
import { initialHubSnapshot } from '../frame/types';
import { ChatPage } from '../home/ChatPage';
import type { TalkInput } from '../home/talk/types';
import { pageForRoute } from '../nav/routes';
import { ProjectLanes } from './ProjectLanes';

const talk = { messages: [], thinking: null, onStop: () => {}, onProv: () => {}, onSubmit: () => true, lang: 'en', t: (V2 as any).I18N.en,
  agents: [], agent: 'jarvis', onSelectAgent: () => {}, sessionId: 'chat_here' } as unknown as TalkInput;
const REPO = '/work/shop';
type Answer = [number, unknown];
let calls: { method: string; path: string; body: any }[];
let answers: Record<string, (body: any) => Answer>;

const project = (more: object = {}) => ({ id: 'p_1', name: 'Shop', stored: true, refused: '', folders: [{ path: REPO, label: '', primary: true, git: true }], ...more });
const lane = (more: object = {}) => ({ name: 'login', path: `${REPO}/.worktrees/login`, branch: 'nerva/login', kind: 'lane', gone: false, begun: 'main at 1a2b3c4d5e6f',
  changed: 2, commits: 0, chats: [], ...more });
const repo = (more: object = {}) => ({ path: REPO, name: 'shop', refused: '', current: 'work', base: 'origin/main', lanes: [lane()], branches: [
  { name: 'work', remote: false, current: true, at: 1766900000 }, { name: 'release', remote: false, current: false, at: 1766000000 },
  { name: 'origin/main', remote: true, current: false, at: 1766800000 }], ...more });
let repos: object[];

beforeEach(() => {
  localStorage.setItem('hud.admin_token', 'owner');
  localStorage.setItem('nerva.projects.open', '1');
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute('open'); };
  calls = [];
  repos = [repo()];
  answers = {
    'GET /api/projects': () => [200, { projects: [project()], board: true }],
    'GET /api/projects/p_1': () => [200, { project: project(), repos, without: [] }],
    'GET /api/git/repos': () => [200, { repos: [{ path: '/work/other' }], more: false }],
    'POST /api/projects/p_1/lanes': (body) => [200, { ok: true, name: body.name, branch: `nerva/${body.name}`, path: '', begun: 'release at abc',
      session_id: body.chat === 'none' ? null : body.session_id || 'session_new', left: '', not_attached: '' }],
    'POST /api/projects/p_1/lanes/login/attach': (body) => [200, { ok: true, session_id: body.session_id || 'session_new', path: '', branch: '', left: '' }],
  };
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://hub'), method = (init?.method || 'GET').toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ method, path: url.pathname, body });
    const [code, answer] = (answers[`${method} ${url.pathname}`] || (() => [404, { error: 'not_found' }] as Answer))(body);
    return new Response(JSON.stringify(answer), { status: code, headers: { 'Content-Type': 'application/json' } });
  }));
});
afterEach(() => { cleanup(); localStorage.clear(); vi.unstubAllGlobals(); });

const sent = (path: string, method = 'POST') => calls.filter((call) => call.method === method && call.path === path).map((call) => call.body);
const button = (name: string | RegExp) => screen.findByRole('button', { name });
const newLane = async () => { fireEvent.click(await button('New lane…')); return within(await screen.findByRole('dialog', { name: 'New lane in shop' })); };

describe('H196 projects and repo lanes beside the chat', () => {
  it('stands in the side column of the chat page and asks the hub nothing until it is opened', async () => {
    localStorage.removeItem('nerva.projects.open');
    render(<ChatPage variant="chat" page={pageForRoute({ mode: 'chat', panel: null })} attention={{}} onFind={() => {}}
      talk={talk} turns={[]} hub={initialHubSnapshot()} lang="en" demo={false} navigate={() => {}} />);
    const region = screen.getByRole('region', { name: 'Projects' });
    expect(region.closest('.n-areapage__contents')).not.toBeNull();
    expect(calls.some((call) => call.path.startsWith('/api/projects'))).toBe(false);
    fireEvent.click(within(region).getByRole('button', { name: 'Projects' }));
    expect(await within(region).findByText('nerva/login')).toBeTruthy();
    expect(within(region).getByRole('button', { name: 'Move this chat to login' })).toBeTruthy();
  });

  it('lists the branches with the usual base first, sends the chosen one and shows the lane under its project', async () => {
    render(<ProjectLanes lang="en" session="chat_here" />);
    const at = await newLane();
    const base = at.getByLabelText('Base branch') as HTMLSelectElement;
    expect([...base.options].map((each) => each.value)).toEqual(['origin/main', '', 'work', 'release', 'another one']);
    expect(base.value).toBe('origin/main');
    expect(at.getByRole('checkbox', { name: /Ask the remote/ })).toBeTruthy();
    fireEvent.change(base, { target: { value: 'release' } });
    expect(at.queryByRole('checkbox', { name: /Ask the remote/ })).toBeNull();
    fireEvent.change(at.getByLabelText('Name'), { target: { value: 'fix' } });
    fireEvent.change(at.getByLabelText('Who works in it'), { target: { value: 'this' } });
    repos = [repo({ lanes: [lane(), lane({ name: 'fix', path: `${REPO}/.worktrees/fix`, branch: 'nerva/fix', chats: [{ id: 'chat_here', title: 'Mine', state: 'open' }] })] })];
    fireEvent.click(at.getByRole('button', { name: 'Make the lane' }));
    await waitFor(() => expect(sent('/api/projects/p_1/lanes')).toEqual([{ repo: REPO, name: 'fix', base: 'release', chat: 'this', session_id: 'chat_here' }]));
    expect(await screen.findByText('this chat works here')).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByRole('status').textContent).toContain('This chat works in fix from its next message on.');
  });

  it('asks the remote, begins where the project is, or at a tag, as the owner says', async () => {
    render(<ProjectLanes lang="en" session="" />);
    const one = await newLane();
    expect([...(one.getByLabelText('Who works in it') as HTMLSelectElement).options].map((each) => each.value)).toEqual(['new', 'none']);
    fireEvent.change(one.getByLabelText('Name'), { target: { value: 'a' } });
    fireEvent.click(one.getByRole('checkbox', { name: /Ask the remote/ }));
    fireEvent.click(one.getByRole('button', { name: 'Make the lane' }));
    expect((await screen.findByRole('link', { name: 'Open the chat in a' })).getAttribute('href')).toBe('/v2/chat?session=session_new');
    const two = await newLane();
    fireEvent.change(two.getByLabelText('Name'), { target: { value: 'b' } });
    fireEvent.change(two.getByLabelText('Base branch'), { target: { value: '' } });
    fireEvent.change(two.getByLabelText('Who works in it'), { target: { value: 'none' } });
    fireEvent.click(two.getByRole('button', { name: 'Make the lane' }));
    await waitFor(() => expect(sent('/api/projects/p_1/lanes')).toHaveLength(2));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const three = await newLane();
    fireEvent.change(three.getByLabelText('Name'), { target: { value: 'c' } });
    fireEvent.change(three.getByLabelText('Base branch'), { target: { value: 'another one' } });
    fireEvent.change(three.getByLabelText('Tag or commit'), { target: { value: 'v1.2' } });
    fireEvent.click(three.getByRole('button', { name: 'Make the lane' }));
    await waitFor(() => expect(sent('/api/projects/p_1/lanes')).toEqual([
      { repo: REPO, name: 'a', base: 'origin/main', fetch: true, chat: 'new' }, { repo: REPO, name: 'b', chat: 'none' }, { repo: REPO, name: 'c', base: 'v1.2', chat: 'new' }]));
  });

  it('keeps the dialog and its words when the hub refuses, and says when a lane was made without its chat', async () => {
    answers['POST /api/projects/p_1/lanes'] = () => [409, { error: 'not_made', detail: 'login exists already.' }];
    render(<ProjectLanes lang="en" session="chat_here" />);
    const at = await newLane();
    fireEvent.change(at.getByLabelText('Name'), { target: { value: 'login' } });
    fireEvent.click(at.getByRole('button', { name: 'Make the lane' }));
    expect((await at.findByRole('alert')).textContent).toBe('login exists already.');
    expect((at.getByLabelText('Name') as HTMLInputElement).value).toBe('login');
    answers['POST /api/projects/p_1/lanes'] = () => [200, { ok: true, name: 'x', branch: 'nerva/x', path: '', begun: '', session_id: null, left: '', not_attached: 'this chat is answering right now' }];
    fireEvent.click(at.getByRole('button', { name: 'Make the lane' }));
    expect(await screen.findByText(/No chat is in it: this chat is answering right now/)).toBeTruthy();
  });

  it('attaches this chat, takes a chat out, and removes a lane only after a second click', async () => {
    render(<ProjectLanes lang="en" session="chat_here" />);
    fireEvent.click(await button('Move this chat to login'));
    await waitFor(() => expect(sent('/api/projects/p_1/lanes/login/attach')).toEqual([{ repo: REPO, session_id: 'chat_here' }]));
    repos = [repo({ lanes: [lane({ chats: [{ id: 'chat_other', title: '<b>Theirs</b>', state: 'open' }] })] })];
    await screen.findByText(/This chat works in login/);
    fireEvent.click(await button('Read again'));
    expect((await screen.findByRole('link', { name: '<b>Theirs</b>' })).getAttribute('href')).toBe('/v2/chat?session=chat_other');
    expect(screen.queryByRole('button', { name: 'Move this chat to login' })).toBeNull();
    answers['POST /api/git/worktrees/leave'] = () => [200, { ok: true }];
    fireEvent.click(await button('Take the chat out of login'));
    await waitFor(() => expect(sent('/api/git/worktrees/leave')).toEqual([{ session_id: 'chat_other' }]));
    answers['POST /api/projects/p_1/lanes/login/remove'] = () => [409, { error: 'uncommitted_changes', detail: 'The tree login is kept: it has changes that are not committed.' }];
    await waitFor(async () => expect((await button('Remove login')).hasAttribute('disabled')).toBe(false));
    fireEvent.click(await button('Remove login'));
    expect(sent('/api/projects/p_1/lanes/login/remove')).toEqual([]);
    fireEvent.click(await button('Yes, remove login'));
    expect((await screen.findByRole('alert')).textContent).toContain('not committed');
  });

  it('does not say of another chat, opened since, that it works in the lane', async () => {
    const at = render(<ProjectLanes lang="en" session="chat_here" />);
    fireEvent.click(await button('Move this chat to login'));
    await screen.findByText(/This chat works in login/);
    at.rerender(<ProjectLanes lang="en" session="chat_other" />);
    expect((await screen.findByRole('link', { name: 'Open the chat in login' })).getAttribute('href')).toBe('/v2/chat?session=chat_here');
    expect(screen.queryByText(/This chat works in login/)).toBeNull();
  });

  it('lists the files git ignores before a lane goes with them, and sends the code of that very list', async () => {
    answers['POST /api/projects/p_1/lanes/login/remove'] = (body) => (body.confirm ? [200, { ok: true, branch: 'nerva/login', branch_deleted: false, archive: '/data/login.tar.gz' }]
      : [409, { error: 'ignored_files', detail: 'The lane login is kept: it holds files that git ignores.',
        plan: { files: ['.env'], files_total: 3, bytes: 9, caches: ['node_modules'], caches_total: 1, code: 'abcdef012345' } }]);
    render(<ProjectLanes lang="en" session="" />);
    fireEvent.click(await button('Remove login'));
    fireEvent.click(await button('Yes, remove login'));
    const list = within(await screen.findByRole('group', { name: 'Files of login that git ignores' }));
    expect(list.getByText('.env')).toBeTruthy();
    expect(list.getByText('+ 2')).toBeTruthy();
    expect(list.getByText('node_modules')).toBeTruthy();
    await waitFor(() => expect(list.getByRole('button', { name: 'Do this and remove login' }).hasAttribute('disabled')).toBe(false));
    fireEvent.click(list.getByRole('button', { name: 'Do this and remove login' }));
    await waitFor(() => expect(sent('/api/projects/p_1/lanes/login/remove')).toEqual([{ repo: REPO }, { repo: REPO, confirm: 'abcdef012345' }]));
    expect((await screen.findByRole('status')).textContent).toContain('/data/login.tar.gz');
  });

  it('shows a card’s lane without a way to change it, and one whose folder is gone', async () => {
    repos = [repo({ lanes: [lane({ name: 'card', path: 'c', branch: 'wt/card', kind: 'board' }), lane({ name: 'lost', path: 'l', gone: true, changed: null })] })];
    render(<ProjectLanes lang="en" session="chat_here" />);
    expect(await screen.findByText('of a card on the board')).toBeTruthy();
    expect(screen.getByText(/Its folder is gone/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /card$/ })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Move this chat to lost' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Remove lost' })).toBeTruthy();
  });

  it('makes a project of a folder, renames it and adds a folder to it', async () => {
    answers['POST /api/projects'] = () => [200, { ok: true, id: 'p_1' }];
    answers['PATCH /api/projects/p_1'] = answers['POST /api/projects/p_1/folders'] = () => [200, { ok: true }];
    render(<ProjectLanes lang="en" session="" />);
    fireEvent.click(await button('New project…'));
    let at = within(screen.getByRole('dialog', { name: 'New project' }));
    fireEvent.change(at.getByLabelText('Name'), { target: { value: ' Shop ' } });
    fireEvent.change(at.getByLabelText(/^Folder/), { target: { value: '/work/other' } });
    fireEvent.click(at.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(sent('/api/projects')).toEqual([{ name: 'Shop', folder: '/work/other' }]));
    fireEvent.click(await button('Rename…'));
    at = within(screen.getByRole('dialog', { name: 'Rename the project' }));
    fireEvent.change(at.getByLabelText('Name'), { target: { value: 'Store' } });
    fireEvent.click(at.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(sent('/api/projects/p_1', 'PATCH')).toEqual([{ name: 'Store' }]));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    fireEvent.click(await button('Add a folder…'));
    at = within(screen.getByRole('dialog', { name: 'Add a folder to Shop' }));
    fireEvent.change(at.getByLabelText(/^Folder/), { target: { value: '/work/more' } });
    fireEvent.click(at.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(sent('/api/projects/p_1/folders')).toEqual([{ path: '/work/more' }]));
  });

  it('says that named projects need the board while it is off, and keeps the lanes of the project folder', async () => {
    const folder = project({ id: 'folder', name: 'shop', stored: false });
    answers['GET /api/projects'] = () => [200, { projects: [folder], board: false }];
    answers['GET /api/projects/folder'] = () => [200, { project: folder, repos, without: [] }];
    render(<ProjectLanes lang="ro" session="chat_here" />);
    expect(await button('Mută acest chat în login')).toBeTruthy();
    expect(screen.getByRole('note').textContent).toContain('llm.kanban');
    expect(screen.queryByRole('button', { name: 'Proiect nou…' })).toBeNull();
  });
});
