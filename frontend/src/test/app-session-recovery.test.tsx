import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { composerSend } from '../home/talk/test-support';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

const event = (payload: unknown) => `data: ${JSON.stringify(payload)}\n\n`;
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
let requests: Array<{ path: string; body?: any; method?: string }> = [];

beforeEach(() => {
  cleanup();
  localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1');
  history.replaceState(null, '', '/v2/chat');
  requests = [];
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

async function mount() {
  render(<App />);
  await screen.findByLabelText('Attach images');
}

it('binds a desktop refresh after startup returned no conversation', async () => {
  vi.stubGlobal('__TAURI__', {core:{invoke:vi.fn(async () => null)}});
  let ready = false;
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: {body?: string}) => {
    if (path === '/memory') return json(200, ready ? {
      session:'desktop', session_instance:'fresh', turns:[{role:'assistant',content:'Recovered on focus'}],
    } : {});
    if (path === '/chat/stream') {
      requests.push({path, body:JSON.parse(init!.body!)});
      return new Response(event({type:'end', session_id:'desktop', session_instance:'fresh', text:'Received'}));
    }
    return json(404, {});
  }));
  await mount();
  ready = true;
  act(() => window.dispatchEvent(new Event('focus')));
  await screen.findByText('Recovered on focus');
  fireEvent.change(document.querySelector('[data-composer]')!, {target:{value:'After focus'}});
  fireEvent.click(composerSend());
  await screen.findByText('Received');
  expect(requests[0].body).toMatchObject({session_id:'desktop', expected_session_instance:'fresh'});
});

it('warns before send, rechecks a retirement and keeps the unsent draft in the chosen chat', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'old');
  let present = false;
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    requests.push({path, method:init?.method});
    if (path === '/sessions/old/view') return json(200, {session:'old', session_instance:'old-instance', turns:[{role:'assistant',content:'Old answer'}]});
    if (path.startsWith('/sessions/old/presence?')) return json(200, present
      ? {state:'present', instance:'replacement'} : {state:'missing', instance:null});
    if (path === '/memory') return json(200, {session:'current', session_instance:'current-instance', turns:[]});
    return json(200, {});
  }));
  await mount();
  await screen.findByText('Old answer');
  expect(requests.find(r => r.path === '/sessions/old/view')?.method).toBe('GET');
  expect(requests.some(r => r.path === '/sessions/resume')).toBe(false);
  const field = document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
  fireEvent.change(field, {target:{value:'Unsent draft'}});
  await screen.findByText(/This chat is no longer available/);
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('old');
  present = true;
  fireEvent.click(screen.getByRole('button', {name:'Open current chat'}));
  await screen.findByText(/Could not open another chat/);
  expect(requests.some(r => r.path === '/memory')).toBe(false);
  present = false;
  fireEvent.click(screen.getByRole('button', {name:'Open current chat'}));
  await screen.findByText(/Current chat opened/);
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('current');
  expect(field.value).toBe('Unsent draft');
  expect(requests.some(r => r.path === '/chat/stream')).toBe(false);
});

it('cancels the watch on selection and ignores a late missing result', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'old');
  let finish!: (r: Response) => void;
  let signal!: AbortSignal;
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    if (path === '/sessions/old/view') return json(200, {session:'old', session_instance:'old-instance', turns:[{role:'assistant',content:'Old answer'}]});
    if (path.startsWith('/sessions/old/presence?')) {
      signal = init!.signal!;
      return new Promise<Response>(resolve => {finish=resolve;});
    }
    return json(200, {});
  }));
  await mount();
  await screen.findByText('Old answer');
  await waitFor(() => expect(finish).toBeTruthy());
  act(() => {window.dispatchEvent(new CustomEvent('nerva:session-selected', {detail:{sessionId:'chosen',turns:[]}}));});
  expect(signal.aborted).toBe(true);
  await act(async () => finish(json(200, {state:'missing',instance:null})));
  expect(screen.queryByRole('button', {name:'Open current chat'})).toBeNull();
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('chosen');
});

it('offers explicit recovery after a refused send, keeps newer typing and never replays the message', async () => {
  vi.spyOn(Date, 'now').mockReturnValue(Date.now());
  sessionStorage.setItem('nerva.chat.session_id', 'old');
  let refuse!: (r: Response) => void;
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: { body?: string }) => {
    requests.push({ path, body: init?.body ? JSON.parse(init.body) : undefined });
    if (path === '/sessions/old/view') return json(200, { session: 'old', session_instance:'old-instance', turns: [{role:'assistant', content:'Earlier answer'}] });
    if (path === '/chat/stream' && refuse) return new Response(event({type:'end', text:'Accepted once', session_id:'current', session_instance:'current-instance'}));
    if (path === '/chat/stream') return new Promise<Response>(resolve => { refuse = resolve; });
    if (path === '/memory') return json(200, {session:'current', session_instance:'current-instance', turns:[{role:'assistant', content:'Current answer'}]});
    return json(200, {});
  }));
  await mount();
  await screen.findByText('Earlier answer');
  const field = document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
  fireEvent.change(field, {target:{value:'My original question'}});
  fireEvent.click(composerSend());
  await waitFor(() => expect(refuse).toBeTruthy());
  fireEvent.change(field, {target:{value:'Newer draft'}});
  await act(async () => refuse(json(404, {error:'session_not_found'})));
  const open = await screen.findByRole('button', {name:'Open current chat'});
  expect(requests.filter(r => r.path === '/memory')).toHaveLength(0);
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('old');
  fireEvent.click(open);
  await screen.findByText('Current answer');
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('current');
  expect(field.value).toBe('Newer draft');
  const restore = screen.getByRole('button', {name:'Restore message 1'}) as HTMLButtonElement;
  expect(restore.disabled).toBe(true);
  fireEvent.change(field, {target:{value:''}});
  fireEvent.click(restore);
  expect(field.value).toBe('My original question');
  expect(requests.filter(r => r.path === '/chat/stream')).toHaveLength(1);
  fireEvent.click(composerSend());
  await screen.findByText('Accepted once');
  expect(requests.filter(r => r.path === '/chat/stream').map(r => r.body?.session_id)).toEqual(['old','current']);
});

it('keeps the recovery copy when the chat opened for recovery is retired too', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'old');
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: { body?: string }) => {
    requests.push({ path, body: init?.body ? JSON.parse(init.body) : undefined });
    if (path === '/sessions/old/view') return json(200, { session: 'old', session_instance:'old-instance', turns: [{role:'assistant', content:'Earlier answer'}] });
    if (path === '/chat/stream') return json(404, {error:'session_not_found'});
    if (path === '/memory') return json(200, {session:'current', session_instance:'current-instance', turns:[{role:'assistant', content:'Current answer'}]});
    if (path.startsWith('/sessions/current/presence?')) return json(200, {state:'missing', instance:null});
    return json(200, {});
  }));
  await mount();
  await screen.findByText('Earlier answer');
  const field = document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
  fireEvent.change(field, {target:{value:'My refused question'}});
  fireEvent.click(composerSend());
  fireEvent.click(await screen.findByRole('button', {name:'Open current chat'}));
  await screen.findByText('Current answer');
  // The presence watch now reports the recovered chat as retired.
  await screen.findByText(/This chat is no longer available/);
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('current');
  expect(screen.getByText('My refused question', {selector:'pre'})).toBeTruthy();
  expect(field.value).toBe('');
  fireEvent.click(screen.getByRole('button', {name:'Restore message 1'}));
  expect(field.value).toBe('My refused question');
  expect(requests.filter(r => r.path === '/chat/stream').map(r => r.body?.session_id)).toEqual(['old']);
});

it('requires explicit review after same-ID replacement and binds the restored send to the new instance', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'same');
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: {body?: string}) => {
    if (path === '/sessions/same/view') return json(200, {
      session:'same', session_instance:'before', turns:[{role:'assistant',content:'Original chat'}],
    });
    if (path === '/memory') return json(200, {
      session:'same', session_instance:'after', turns:[{role:'assistant',content:'Replacement chat'}],
    });
    if (path === '/chat/stream') {
      const body = JSON.parse(init!.body!);
      requests.push({path, body});
      return body.expected_session_instance === 'after'
        ? new Response(event({type:'end', session_id:'same', session_instance:'after', text:'Accepted once'}))
        : json(409, {error:'session_replaced'});
    }
    return json(404, {});
  }));
  await mount();
  await screen.findByText('Original chat');
  const field = document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
  fireEvent.change(field, {target:{value:'Keep my question'}});
  fireEvent.click(composerSend());
  await screen.findByText(/This chat was replaced/);
  expect(screen.queryByText('Replacement chat')).toBeNull();
  fireEvent.click(screen.getByRole('button', {name:'Open current chat'}));
  await screen.findByText('Replacement chat');
  fireEvent.click(screen.getByRole('button', {name:'Restore message 1'}));
  expect(field.value).toBe('Keep my question');
  expect(requests).toHaveLength(1);
  fireEvent.click(composerSend());
  await screen.findByText('Accepted once');
  expect(requests.map(r => r.body.expected_session_instance)).toEqual(['before','after']);
});

it('discards a delayed recovery read after another window selects a conversation', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'old');
  let finish!: (r: Response) => void;
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    if (path === '/sessions/old/view') return json(200, {session:'old', session_instance:'old-instance', turns:[{role:'assistant',content:'Old answer'}]});
    if (path === '/chat/stream') return json(404, {error:'session_not_found'});
    if (path === '/memory') return new Promise<Response>(resolve => {finish=resolve;});
    return json(200, {});
  }));
  await mount();
  await screen.findByText('Old answer');
  fireEvent.change(document.querySelector('[data-composer]')!, {target:{value:'Question'}});
  fireEvent.click(composerSend());
  fireEvent.click(await screen.findByRole('button', {name:'Open current chat'}));
  await waitFor(() => expect(finish).toBeTruthy());
  act(() => {window.dispatchEvent(new CustomEvent('nerva:session-selected', {detail:{sessionId:'chosen',turns:[]}}));});
  await act(async () => finish(json(200, {session:'late', turns:[{role:'assistant',content:'Stale answer'}]})));
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('chosen');
  expect(screen.queryByText('Stale answer')).toBeNull();
  expect(screen.queryByRole('button', {name:'Restore message 1'})).toBeNull();
});

it('retains the refused draft after a stale read and ignores a retry dismissed in flight', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'old');
  let finish!: (r: Response) => void;
  let reads = 0;
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    if (path === '/sessions/old/view') return json(200, {session:'old', session_instance:'old-instance', turns:[{role:'assistant',content:'Old answer'}]});
    if (path === '/chat/stream') return json(404, {error:'session_not_found'});
    if (path === '/memory') return ++reads === 1 ? json(409, {}) : new Promise<Response>(resolve => {finish=resolve;});
    return json(200, {});
  }));
  await mount();
  await screen.findByText('Old answer');
  fireEvent.change(document.querySelector('[data-composer]')!, {target:{value:'Question'}});
  fireEvent.click(composerSend());
  const open = await screen.findByRole('button', {name:'Open current chat'});
  fireEvent.click(open);
  await screen.findByText(/Could not open another chat/);
  expect(screen.getByRole('button', {name:'Restore message 1'})).toBeTruthy();
  fireEvent.click(open);
  await waitFor(() => expect(finish).toBeTruthy());
  fireEvent.click(screen.getByRole('button', {name:'Discard recovery copies'}));
  await act(async () => finish(json(200, {session:'late', turns:[]})));
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('old');
  expect(screen.queryByRole('button', {name:'Restore message 1'})).toBeNull();
});

it.each([[403, 'session_not_found'], [404, 'proxy error']] as const)(
  'never offers a conversation switch for an unrelated %s refusal', async (status, error) => {
    sessionStorage.setItem('nerva.chat.session_id', 'old');
    vi.stubGlobal('fetch', vi.fn(async (path: string) => {
      requests.push({path});
      if (path === '/sessions/old/view') return json(200, {session:'old', session_instance:'old-instance', turns:[{role:'assistant',content:'Old answer'}]});
      if (path === '/chat/stream') return json(status, {error});
      return json(200, {});
    }));
    await mount();
    await screen.findByText('Old answer');
    fireEvent.change(document.querySelector('[data-composer]')!, {target:{value:'Question'}});
    fireEvent.click(composerSend());
    await screen.findByText(/No reply/);
    expect(screen.queryByRole('button', {name:'Open current chat'})).toBeNull();
    expect(requests.some(r => r.path === '/memory')).toBe(false);
    expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('old');
  },
);

it('labels a truncated stream and leaves its partial output visible without retry', async () => {
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    requests.push({path});
    if (path === '/chat/stream') return new Response(event({type:'token',text:'Unfinished response'}));
    return json(200, {});
  }));
  await mount();
  fireEvent.change(document.querySelector('[data-composer]')!, {target:{value:'Question'}});
  fireEvent.click(composerSend());
  await screen.findByText(/Connection ended before completion/);
  expect(screen.getByText('Unfinished response')).toBeTruthy();
  expect(screen.queryByRole('button', {name:'Open current chat'})).toBeNull();
  expect(requests.filter(r => r.path === '/chat/stream')).toHaveLength(1);
});

it('restores measured model calls on a saved reply without deriving a badge from missing evidence', async () => {
  vi.stubGlobal('fetch', vi.fn(async (path: string) => path === '/memory'
    ? json(200, {session:'current', session_instance:'current-instance',turns:[
      {role:'assistant',content:'Measured prior reply',model_calls:[{provider:'ollama',model:'qwen-7b'}],
        reply_usage:{api_calls:1,input_tokens:42,output_tokens:8,cache_read_tokens:null,
          estimated_cost_usd:0,cost_basis:'local_zero',price_verified_at:null}},
      {role:'assistant',content:'Unexecuted prior reply',usage:{api_calls:0}},
      {role:'system',content:'Non-assistant notice',model_calls:[{provider:'ollama',model:'wrong-attribution'}]},
    ]}) : json(200, {})));
  await mount();
  // the Ledger reply's footnote (PHASE_B_PLAN.md §5.3) says where a reply was sent, from its receipt only
  const footnote = (text: string) => screen.getByText(text).closest('[data-turn]')?.querySelector('[data-footnote]');
  await screen.findByText('Measured prior reply');
  expect(footnote('Measured prior reply')?.getAttribute('data-marker')).toBe('localRunner');
  expect(footnote('Measured prior reply')?.textContent).toContain('Sent to Ollama on this computer · qwen-7b');
  expect(footnote('Measured prior reply')?.textContent).toContain('42 input');
  expect(footnote('Measured prior reply')?.textContent).toContain('Cache reads unavailable');
  expect(footnote('Measured prior reply')?.textContent).toContain('$0 local route');
  for (const text of ['Unexecuted prior reply', 'Non-assistant notice']) {
    expect(footnote(text)?.getAttribute('data-marker')).toBe('notReported');
    expect(footnote(text)?.textContent).toContain('Where it ran: not reported');
  }
  expect(footnote('Non-assistant notice')?.textContent).not.toContain('wrong-attribution');
});

it('rehydrates exact missing-session 404 to current memory and sends the next turn there', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'old');
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: { body?: string }) => {
    requests.push({ path, body: init?.body ? JSON.parse(init.body) : undefined });
    if (path === '/sessions/old/view') return json(404, { error: 'session_not_found' });
    if (path === '/memory') return json(200, { session: 'current', session_instance:'current-instance', turns: [
      { role: 'assistant', content: 'Recovered current transcript' },
    ] });
    if (path === '/chat/stream') return new Response(
      event({ type: 'start', agent: 'jarvis' }) + event({ type: 'end', agent: 'jarvis', text: 'New reply' }),
      { headers: { 'Content-Type': 'text/event-stream' } });
    return json(200, {});
  }));

  await mount();
  expect(await screen.findByText('Recovered current transcript')).toBeTruthy();
  expect(screen.getByText(/The previous chat is gone/)).toBeTruthy();
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('current');
  const input = document.querySelector('[data-composer]') as HTMLInputElement;
  fireEvent.change(input, { target: { value: 'continue here' } });
  fireEvent.click(composerSend());
  await screen.findByText('New reply');
  const chat = requests.find((request) => request.path === '/chat/stream');
  expect(chat?.body).toMatchObject({ session_id: 'current' });
});

it.each([
  ['403', () => json(403, { error: 'session_not_found' })],
  ['503', () => json(503, { error: 'session_not_found' })],
  ['proxy 404', () => json(404, { detail: 'session_not_found' })],
  ['replacement 409', () => json(409, { error: 'session_replaced' })],
  ['network failure', () => new TypeError('offline')],
])('startup %s preserves the selected id and does not read fallback memory', async (_label, reply) => {
  sessionStorage.setItem('nerva.chat.session_id', 'old');
  let releaseResume!: (response: Response) => void;
  let rejectResume!: (error: unknown) => void;
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: { body?: string }) => {
    requests.push({ path, body: init?.body ? JSON.parse(init.body) : undefined });
    if (path === '/sessions/old/view') return new Promise<Response>((resolve, reject) => {
      releaseResume = resolve; rejectResume = reject;
    });
    return json(200, {});
  }));
  await mount();
  await waitFor(() => expect(releaseResume).toBeTruthy());
  await act(async () => {
    const result = reply();
    if (result instanceof Response) releaseResume(result);
    else rejectResume(result);
  });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 5)); });
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('old');
  expect(requests.some((request) => request.path === '/memory')).toBe(false);
  expect(screen.queryByText('Should not load fallback transcript')).toBeNull();
});

it('a terminal-looking 503 after an existing transcript does not replace the message', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'old');
  let releaseResume!: (response: Response) => void;
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: { body?: string }) => {
    requests.push({ path, body: init?.body ? JSON.parse(init.body) : undefined });
    if (path === '/sessions/old/view') return new Promise<Response>((resolve) => { releaseResume = resolve; });
    return json(200, {});
  }));
  await mount();
  await waitFor(() => expect(releaseResume).toBeTruthy());
  act(() => window.dispatchEvent(new CustomEvent('nerva:session-selected', { detail: {
    sessionId: 'old', turns: [{ role: 'assistant', content: 'Existing old transcript' }],
  } })));
  expect(screen.getByText('Existing old transcript')).toBeTruthy();
  await act(async () => releaseResume(json(503, { error: 'session_not_found' })));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 5)); });
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('old');
  expect(screen.getByText('Existing old transcript')).toBeTruthy();
  expect(requests.some((request) => request.path === '/memory')).toBe(false);
});

it('keeps new work in the composer until a selected chat has a confirmed instance', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'old');
  let releaseMemory!: (response: Response) => void;
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: { body?: string }) => {
    requests.push({ path, body: init?.body ? JSON.parse(init.body) : undefined });
    if (path === '/sessions/old/view') return json(404, { error: 'session_not_found' });
    if (path === '/memory') return new Promise<Response>((resolve) => { releaseMemory = resolve; });
    if (path === '/chat/stream') return new Response(
      event({ type: 'start', agent: 'jarvis' }) + event({ type: 'end', agent: 'jarvis', text: 'Completed during recovery' }),
      { headers: { 'Content-Type': 'text/event-stream' } });
    return json(200, {});
  }));

  await mount();
  await waitFor(() => expect(releaseMemory).toBeTruthy());
  const input = document.querySelector('[data-composer]') as HTMLInputElement;
  fireEvent.change(input, { target: { value: 'new work' } });
  fireEvent.click(composerSend());
  await screen.findByText(/This chat was replaced/);
  expect(input.value).toBe('new work');
  expect(requests.some(r => r.path === '/chat/stream')).toBe(false);
  act(() => window.dispatchEvent(new CustomEvent('nerva:session-selected', {detail:{
    sessionId:'old', sessionInstance:'confirmed', turns:[],
  }})));
  fireEvent.click(composerSend());
  await screen.findByText('Completed during recovery');
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('old');

  await act(async () => releaseMemory(json(200, { session: 'current', session_instance:'current-instance', turns: [
    { role: 'assistant', content: 'Late obsolete transcript' },
  ] })));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 5)); });
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('old');
  expect(screen.getByText('Completed during recovery')).toBeTruthy();
  expect(screen.queryByText('Late obsolete transcript')).toBeNull();
});
