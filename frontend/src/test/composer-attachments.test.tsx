/* H522 and H139 in the page: what a message names is opened only after a click, a whole file goes with
   the message by its id, the way a picture reaches the agent is said before Send, and a learning
   request from a link is a draft that sends nothing. */
import React from 'react';
import { webcrypto } from 'node:crypto';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { InputBar } from '../cockpit';
import { imageMentions } from '../image-mentions';
import { takeLearnSeed } from '../composer-seed';
import { composerField, composerSend, openComposerMenu } from '../home/talk/test-support';

let submit: any;
vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}), createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));
vi.mock('../home/talk/TalkRegister', async importOriginal => {
  const actual = await importOriginal<typeof import('../home/talk/TalkRegister')>();
  return { ...actual, TalkRegister: (props: any) => { submit = props.onSubmit; return <actual.TalkRegister {...props}/>; } };
});

const t = { transmit: 'Send', placeholder: 'Message', channel: 'Chat' };
const png = 'iVBORw0KGgo=';
const status = { configured: true, destination: 'http://127.0.0.1:1234/v1', binding: 'a'.repeat(64), review_token: 'r'.repeat(43),
  model: 'describer', backend: 'custom', local: true, selected_turn: true, session_id: 'chat_one' };
const kept = (n: number, more = {}) => ({ id: `at-${String(n).repeat(32)}`, name: `file-${n}.pdf`, size: 2048, text_bytes: 900, sent_bytes: 900,
  notes: [], kept_until: '2027-01-24T00:00:00+00:00', ...more });
type Call = { path: string; method: string; body: any };
let calls: Call[] = [];
let answer: (call: Call) => Response | undefined;
beforeEach(() => {
  calls = []; answer = () => undefined;
  localStorage.clear(); sessionStorage.clear(); history.replaceState(null, '', '/v2/chat');
  vi.stubGlobal('crypto', webcrypto);
  URL.createObjectURL = vi.fn(() => 'blob:image'); URL.revokeObjectURL = vi.fn();
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    const call = { path, method: init.method || 'GET', body: typeof init.body === 'string' ? JSON.parse(init.body) : init.body };
    calls.push(call);
    return answer(call) ?? (path.includes('/composer/') ? Response.json(status) : Response.json({ configured: false, revision: '0', preferences: {} }));
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const asked = (part: string) => calls.filter(call => call.path.includes(part));
const type = (value: string) => fireEvent.change(composerField(), { target: { value } });
const bar = (props = {}) => render(<InputBar t={t} onSubmit={vi.fn(() => true)} agent="jarvis" sessionId="chat_one" selectedTurn {...props}/>);
const drop = (...files: File[]) => fireEvent.drop(composerField(), { dataTransfer: { files, items: [], types: ['Files'] } });

it('finds the picture files and addresses a message names, and nothing else', () => {
  const found = (text: string) => imageMentions(text).map(item => item.reference);
  expect(found('Look at /home/me/shot.png, then ~/a/b.JPG and (https://x.example/p/photo_(1).webp?w=3).')).toEqual(
    ['/home/me/shot.png', '~/a/b.JPG', 'https://x.example/p/photo_(1).webp?w=3']);
  expect(found('Is "/home/me/my shot.png" like C:\\pics\\one.bmp or `./two.gif` or „/tmp/trei patru.png”?')).toEqual(
    ['/home/me/my shot.png', 'C:\\pics\\one.bmp', './two.gif', '/tmp/trei patru.png']);
  expect(found('file:///tmp/a.png')).toEqual(['file:///tmp/a.png']);
  for (const none of ['rename logo.png to icon.png', '```\ncp /a/b.png /c\ncurl https://x.example/a.png\n```', '@file:/a/b.png and @url:https://x.example/a.png',
    'https://x.example/page', 'see https://x.example/?f=a.png', '/a/b.pngx', 'ftp://x.example/a.png', '', '/////', '"'.repeat(5000)]) expect(found(none)).toEqual([]);
  expect(imageMentions(Array.from({ length: 30 }, (_, n) => `/a/${n}.png`).join(' '))).toHaveLength(8);
  const start = performance.now();
  imageMentions('/a'.repeat(200_000)); imageMentions('('.repeat(200_000)); imageMentions('https://x.example/' + ')'.repeat(200_000));
  expect(performance.now() - start).toBeLessThan(1000);
});

it('opens a picture a message names only after a click on it, and stages it once', async () => {
  let refuse = true;
  answer = ({ path }) => path.includes('named-image') ? refuse ? Response.json({ error: 'image_outside_scope', detail: 'This picture is outside the folders Nerva may read.' }, { status: 422 })
    : Response.json({ name: 'shot.png', image: `data:image/png;base64,${png}`, width: 1, height: 1 }) : undefined;
  bar();
  type('What is on /home/me/shot.png and https://x.example/a.png?');
  const open = await screen.findByRole('button', { name: 'Attach /home/me/shot.png' });
  expect(screen.getByRole('button', { name: 'Attach https://x.example/a.png' })).toBeTruthy();
  expect(screen.getByText('Your message names images. None was opened.')).toBeTruthy();
  expect(calls.filter(call => call.method !== 'GET')).toEqual([]);
  expect(JSON.stringify(calls)).not.toContain('shot.png');
  fireEvent.click(open);
  expect(await screen.findByText('This picture is outside the folders Nerva may read.')).toBeTruthy();
  refuse = false;
  fireEvent.click(screen.getByRole('button', { name: 'Attach /home/me/shot.png' }));
  expect(await screen.findByRole('img', { name: 'shot.png' })).toBeTruthy();
  expect(asked('named-image').map(call => call.body)).toEqual([{ reference: '/home/me/shot.png' }, { reference: '/home/me/shot.png' }]);
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Attach /home/me/shot.png' })).toBeNull());
  await waitFor(() => expect(asked('/composer/').some(call => call.method === 'POST')).toBe(true));      // the ordinary review
  fireEvent.click(screen.getByRole('button', { name: 'Remove shot.png' }));
  expect(screen.getByRole('button', { name: 'Attach /home/me/shot.png' })).toBeTruthy();
});

it('offers the picture of a message that begins with its path, and none for a command', async () => {
  bar();
  type('/home/me/shot.png what does it say?');
  expect(await screen.findByRole('button', { name: 'Attach /home/me/shot.png' })).toBeTruthy();
  type('/learn from /home/me/shot.png');
  expect(screen.queryByRole('button', { name: 'Attach /home/me/shot.png' })).toBeNull();
  drop(new File(['%PDF'], 'one.pdf', { type: 'application/pdf' }));
  expect(await screen.findByText(/A command that starts with \/ cannot carry files or images\./)).toBeTruthy();
  expect(asked('/api/chat/attachments')).toEqual([]);
});

it('does not describe a picture for a command, which could not use it', async () => {
  answer = ({ path }) => path.includes('selected-prepare') ? Response.json({ reason: 'vlm_selected_unavailable' }, { status: 409 })
    : path.includes('/composer/prepare') ? Response.json({ ...status, input_mode: 'described' }) : undefined;
  const onSubmit = vi.fn(() => true);
  bar({ onSubmit });
  fireEvent.change(screen.getByLabelText('Attach images'), { target: { files: [new File(['image'], 'shot.png', { type: 'image/png' })] } });
  type('/status');
  await screen.findByText(/writes a description/);
  await waitFor(() => expect(screen.getByText(/A command that starts with \/ cannot carry files or images\./)).toBeTruthy());
  fireEvent.keyDown(composerField(), { key: 'Enter' });
  expect(onSubmit).not.toHaveBeenCalled();
  type('/home/me/shot.png what does it say?');
  await waitFor(() => expect(composerSend().disabled).toBe(false));
});

it('sends whole files by their id, says what does not fit, and deletes what is kept', async () => {
  let saved: ReturnType<typeof kept>[] = [];
  answer = ({ path, method }) => {
    if (!path.startsWith('/api/chat/attachments')) return undefined;
    if (method === 'POST') {
      const n = saved.length + 1;
      if (path.includes('scan')) return Response.json({ error: 'file_no_text', detail: 'There is no text in this file.' }, { status: 422 });
      saved.push(kept(n, n === 2 ? { text_bytes: 90_000, sent_bytes: 64_000, notes: ['its pictures and charts are not in the text'] } : n === 3 ? { sent_bytes: 64_000 } : {}));
      return Response.json(saved[n - 1]);
    }
    if (method === 'DELETE') { const id = /at-\w+/.exec(path)?.[0]; saved = id ? saved.filter(row => row.id !== id) : []; return Response.json({ ok: true, deleted: 1 }); }
    return Response.json({ files: saved });
  };
  const onSubmit = vi.fn(() => Promise.resolve(true));
  bar({ onSubmit });
  drop(new File(['%PDF'], 'one.pdf', { type: 'application/pdf' }), new File(['%PDF'], 'scan.pdf', { type: 'application/pdf' }), new File([], 'empty.txt', { type: 'text/plain' }));
  expect(await screen.findByText('scan.pdf: There is no text in this file.')).toBeTruthy();
  expect(screen.getByText('empty.txt: the file must be between 1 byte and 10 MiB')).toBeTruthy();
  expect(asked('/api/chat/attachments').map(call => call.path)).toEqual([
    '/api/chat/attachments?agent=jarvis&session_id=chat_one&name=one.pdf', '/api/chat/attachments?agent=jarvis&session_id=chat_one&name=scan.pdf']);
  await waitFor(() => expect(composerSend().disabled).toBe(false));
  type('What is the total?');
  drop(new File(['%PDF'], 'two.pdf', { type: 'application/pdf' }));
  expect(await screen.findByText(/only the first 64,000 bytes of its text are sent · its pictures and charts are not in the text/)).toBeTruthy();
  drop(new File(['%PDF'], 'three.pdf', { type: 'application/pdf' }));
  await screen.findByText('file-3.pdf');
  expect(composerSend().disabled).toBe(true);
  expect(screen.getByText(/is over 128,000 bytes/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Leave out: file-2.pdf' }));
  type('/status');
  expect(composerSend().disabled).toBe(true);
  type('What is the total?');
  fireEvent.click(composerSend());
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith('What is the total?', undefined,
    [{ name: 'file-1.pdf', kept: kept(1).id }, { name: 'file-3.pdf', kept: kept(3).id }], false, { awaitAdmission: true });
  await waitFor(() => expect(composerField().value).toBe(''));
  expect(screen.queryByText('file-1.pdf')).toBeNull();

  openComposerMenu('attach');
  fireEvent.click(screen.getByRole('button', { name: 'Files kept in this chat' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Send with the message: file-1.pdf' }));
  await waitFor(() => expect(composerSend().disabled).toBe(false));
  fireEvent.click(screen.getByRole('button', { name: 'Delete: file-1.pdf' }));
  await waitFor(() => expect(screen.queryByText('file-1.pdf')).toBeNull());
  fireEvent.click(screen.getByRole('button', { name: 'Delete all files' }));
  expect(await screen.findByText('No files are kept for this chat and agent.')).toBeTruthy();
  expect(saved).toEqual([]);
});

it('keeps the draft when a chosen file is gone, and says so', async () => {
  let gone = false;
  answer = ({ path, method }) => !path.startsWith('/api/chat/attachments') ? undefined
    : method === 'POST' ? Response.json(kept(1)) : Response.json({ files: gone ? [] : [kept(1)] });
  bar({ onSubmit: vi.fn(() => Promise.resolve(false)) });
  type('What is the total?');
  drop(new File(['%PDF'], 'one.pdf', { type: 'application/pdf' }));
  await screen.findByText('file-1.pdf');
  await waitFor(() => expect(composerSend().disabled).toBe(false));
  gone = true;
  fireEvent.click(composerSend());
  expect(await screen.findByText('A chosen file is no longer kept. Attach it again.')).toBeTruthy();
  expect(composerField().value).toBe('What is the total?');
});

it('keeps what was attached before the page learnt the name of its chat, and drops it when another chat opens', async () => {
  answer = ({ path, method }) => path.startsWith('/api/chat/attachments') && method === 'POST' ? Response.json(kept(1)) : undefined;
  const view = bar({ sessionId: '' });
  const show = (sessionId: string) => view.rerender(<InputBar t={t} onSubmit={vi.fn()} agent="jarvis" sessionId={sessionId} selectedTurn/>);
  fireEvent.paste(composerField(), { clipboardData: { files: [new File(['image'], 'early.png', { type: 'image/png' })], items: [] } });
  await screen.findByRole('img', { name: 'early.png' });
  show('chat_one');
  expect(screen.getByRole('img', { name: 'early.png' })).toBeTruthy();
  drop(new File(['%PDF'], 'one.pdf', { type: 'application/pdf' }));
  expect(await screen.findByText('Send images and files in separate messages.')).toBeTruthy();
  show('chat_two');
  await waitFor(() => expect(screen.queryByRole('img', { name: 'early.png' })).toBeNull());
  show(''); drop(new File(['%PDF'], 'one.pdf', { type: 'application/pdf' }));
  await screen.findByText('file-1.pdf');
  show('chat_two');
  expect(screen.getByText('file-1.pdf')).toBeTruthy();
  show('chat_one');
  expect(screen.queryByText('file-1.pdf')).toBeNull();
});

it.each([
  ['native', { input_mode: 'native', selection_source: 'auto:main' }, /The agent’s own model gets the images\./],
  ['described', { input_mode: 'described' }, /writes a description, and the agent \(jarvis\) answers from it without seeing the images/],
  ['separate', { input_mode: 'separate' }, /This vision model answers in place of the agent\./],
])('says before Send that the images go %s', async (mode, reply, sentence) => {
  answer = ({ path }) => path.includes('selected-prepare') ? Response.json({ reason: 'vlm_selected_unavailable' }, { status: 409 })
    : path.includes('/composer/prepare') ? Response.json({ ...status, ...reply }) : undefined;
  bar();
  fireEvent.change(screen.getByLabelText('Attach images'), { target: { files: [new File(['image'], 'shot.png', { type: 'image/png' })] } });
  expect((await screen.findByText(sentence)).getAttribute('data-input-mode')).toBe(mode);
});

it('names the reason when only the agent’s own model may read images and it cannot, and names sizes in Romanian', async () => {
  answer = ({ path }) => path.includes('/composer/prepare') || path.includes('selected-prepare')
    ? Response.json({ error: 'x', reason: 'vlm_main_not_image_capable' }, { status: 503 }) : undefined;
  const view = bar();
  fireEvent.change(screen.getByLabelText('Attach images'), { target: { files: [new File(['image'], 'shot.png', { type: 'image/png' })] } });
  expect(await screen.findByText(/This agent’s model does not read images\./)).toBeTruthy();
  expect(composerSend().disabled).toBe(true);
  view.unmount();
  bar({ lang: 'ro' });
  fireEvent.change(screen.getByLabelText('Attach images'), { target: { files: [new File([new Uint8Array(4 * 1024 * 1024 + 1)], 'mare.png', { type: 'image/png' })] } });
  expect(await screen.findByText('mare.png: imaginea trebuie să aibă între 1 octet și 4 MiB')).toBeTruthy();
});

it('gives the agent the description of the images as an attached text, after the question of the owner', async () => {
  history.replaceState(null, '', '/v2/chat?demo=1');
  answer = ({ path }) => path.endsWith('/describe-prepared') ? Response.json({ ok: true, response: 'A red sign: GATE 7.', model: 'describer', backend: 'custom', destination: status.destination, local: true, input_mode: 'described' })
    : path === '/chat/stream' ? new Response('data: {"type":"start","agent":"jarvis"}\n\ndata: {"type":"end","text":"It is gate seven.","agent":"jarvis"}\n\n') : undefined;
  render(<App/>);
  await screen.findByLabelText('Attach images'); await act(async () => {});
  const draft = { images: [`data:image/png;base64,${png}`], names: ['shot.png'], expected_destination: status.destination, expected_binding: status.binding,
    review_token: status.review_token, agent: 'jarvis', remote_ack: false, selected_turn: true, session_id: 'chat_one', described: true };
  await act(async () => { submit('Which gate?', draft); });
  await screen.findByText('It is gate seven.');
  expect(asked('/describe-prepared')[0].body).not.toHaveProperty('described');
  expect(asked('/chat/stream').map(call => call.body)).toEqual([{ message: 'Which gate?', agent: 'jarvis', tool_events: true, turn_events: true,
    attachments: [{ name: 'Description of shot.png by describer', text: 'A red sign: GATE 7.' }] }]);
  const page = document.body.textContent!;
  expect(page.split('Which gate?')).toHaveLength(2);
  expect(page.indexOf('Which gate?')).toBeLessThan(page.indexOf('A red sign: GATE 7.'));
  expect(page.indexOf('A red sign: GATE 7.')).toBeLessThan(page.indexOf('It is gate seven.'));
});

it('sends the ids of whole files on the wire, apart from reviewed passages, and gives the true reason of a refusal', async () => {
  history.replaceState(null, '', '/v2/chat?demo=1');
  answer = ({ path }) => path === '/chat/stream' ? Response.json({ detail: 'attachment_not_kept' }, { status: 410 }) : undefined;
  render(<App/>);
  await screen.findByLabelText('Attach images'); await act(async () => {});
  let accepted: unknown;
  await act(async () => { accepted = await submit('Total?', undefined, [{ name: 'a.pdf', kept: kept(1).id }, { name: 'b', text: 'words' }], false, { awaitAdmission: true }); });
  expect(accepted).toBe(false);
  expect(asked('/chat/stream')[0].body).toMatchObject({ message: 'Total?', attached_files: [kept(1).id], attachments: [{ name: 'b', text: 'words' }], require_full_attachments: true });
  expect(await screen.findByText(/A chosen file is no longer kept, so the message was not sent/)).toBeTruthy();
});

it('puts a learning request from a link into an empty message, says where it came from, and sends nothing', async () => {
  history.replaceState({ keep: 1 }, '', '/v2/chat?learn=how%20we%20file%0Ainvoices%E2%80%AE%F3%A0%81%A1&panel=x#top');
  const onSubmit = vi.fn(() => true);
  bar({ onSubmit });
  expect(composerField().value).toBe('/learn how we file invoices');
  expect(screen.getByText(/came from a link\. Read it before you send it; nothing was sent/)).toBeTruthy();
  expect(location.pathname + location.search + location.hash).toBe('/v2/chat?panel=x#top');
  expect(history.state).toEqual({ keep: 1 });
  expect(onSubmit).not.toHaveBeenCalled();
  fireEvent.click(composerSend());
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith('/learn how we file invoices');
  expect(screen.queryByText(/came from a link/)).toBeNull();
});

it('takes a request from the fragment, cuts it at 2,000 characters, and reads each link once', () => {
  history.replaceState(null, '', `/v2/chat#learn=${'x'.repeat(2500)}`);
  expect(takeLearnSeed()).toEqual({ text: `/learn ${'x'.repeat(2000)}`, cut: true });
  expect(location.hash).toBe('');
  expect(takeLearnSeed()).toBeNull();
  for (const empty of ['?learn=', '?learn=%20%0A', '?learn=%E2%80%8B', '?learn=/learn']) {
    history.replaceState(null, '', `/v2/chat${empty}`);
    expect(takeLearnSeed()).toBeNull();
    expect(location.search).toBe('');
  }
  history.replaceState(null, '', '/v2/chat?learn=/learn%20twice');
  expect(takeLearnSeed()?.text).toBe('/learn twice');
});

const picture = () => new File(['image'], 'shot.png', { type: 'image/png' });
const pdf = () => new File(['%PDF'], 'one.pdf', { type: 'application/pdf' });
const paste = (data: object) => fireEvent.paste(composerField(), { clipboardData: { files: [], items: [], types: ['Files'], ...data } });
const refusal = async () => (await screen.findByText(/^(Not attached|Send images)/)).textContent;

it.each([
  ['among the files', { files: [picture()] }],
  ['only among the items, as some browsers do', { items: [{ kind: 'file', type: 'image/png', getAsFile: picture }] }],
])('says why a picture pasted %s stays out of a message that carries whole files', async (_where, data) => {
  answer = ({ path, method }) => path.startsWith('/api/chat/attachments') && method === 'POST' ? Response.json(kept(1)) : undefined;
  bar();
  drop(pdf());
  await screen.findByText('file-1.pdf');
  paste({ items: [{ kind: 'string', type: 'text/plain' }], types: ['text/plain'] });
  expect(screen.queryByRole('alert')).toBeNull();      // ordinary text is only text
  paste(data);
  expect(await refusal()).toBe('Send images and files in separate messages.');
  expect(screen.getByText('file-1.pdf')).toBeTruthy();
  expect(screen.queryByRole('img', { name: 'shot.png' })).toBeNull();
});

it('says why a file dropped or pasted while vault notes are open is not attached, and takes it once they are closed', async () => {
  answer = ({ path, method }) => path.includes('/brain/retrieve') ? Response.json({ ok: true, attachments: [{ name: 'Plans.md', text: 'Oak.' }] })
    : path.startsWith('/api/chat/attachments') && method === 'POST' ? Response.json(kept(1)) : undefined;
  bar();
  type('Which wood?');
  const notes = () => { openComposerMenu('attach'); fireEvent.click(screen.getByRole('button', { name: 'Find vault notes' })); };
  for (const bring of [() => drop(pdf()), () => paste({ files: [pdf()] })]) {
    notes();
    await screen.findByRole('checkbox', { name: 'Plans.md' });
    bring();
    expect(await refusal()).toBe('Not attached: vault notes are open for this message. Close them under Attach, or send the message first.');
    expect(asked('/api/chat/attachments')).toEqual([]);
    notes();
    await waitFor(() => expect(screen.queryByRole('checkbox', { name: 'Plans.md' })).toBeNull());
    expect(screen.queryByRole('alert')).toBeNull();
  }
  drop(pdf());
  expect(await screen.findByText('file-1.pdf')).toBeTruthy();
});

it('says why nothing is attached to a message that carries a passage from elsewhere', async () => {
  bar({ workshopCard: { board: 'default', task_id: 't_1', version: 1 } });
  for (const bring of [() => paste({ files: [picture()] }), () => drop(pdf()), () => drop(picture())]) {
    bring();
    expect(await refusal()).toBe('Not attached: this message already carries a passage or a result from elsewhere. Send it or take that out first.');
  }
  expect(asked('/api/chat/attachments')).toEqual([]);
});
