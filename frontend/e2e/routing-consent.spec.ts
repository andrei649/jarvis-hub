/* Two real turns in one Ledger conversation. The fixture confines both model
   transports to loopback; this spec never replaces the roster or chat stream. */
import { expect, test, type BrowserContext, type Page, type Response } from '@playwright/test';
import { createHash, randomUUID } from 'node:crypto';

type ModelCall = { provider: string; model: string };
type End = { type: string; agent: string; text: string; session_id: string | null; model_calls?: ModelCall[];
  steering?: {queue: string; consumed: number}; notices?: Array<{code: string; text: string}> };
type CloudObservation = { current_turn_seen: boolean; prior_user_seen: boolean; prior_reply_seen: boolean; unrelated_session_seen: boolean };
type Routing = { local: { count: number; model: string | null; recovered: number; waiting: boolean; tool_returned: boolean; fragment_in_followup: boolean }; cloud: { count: number; model: string | null; paths: string[]; requests: CloudObservation[] } };
type HistoryProof = Routing & { local: Routing['local'] & { history_models: string[]; history_calls: Array<{query: string; limit: number; cursor?: string}>; history_results: Array<{ok: boolean; result: {hits: Array<{snippet: string; untrusted_source?: boolean}>; next_cursor?: string; tainted?: boolean; private?: boolean}}> } };

const adminHeaders = { 'X-User-Token': 'route-proof-user', 'X-Admin-Token': 'route-proof-admin' };
const to = (page: Page) => page.getByRole('combobox', { name: 'To', exact: true });
const field = (page: Page) => page.locator('[data-composer]');
const send = (page: Page) => page.locator('[data-composer-send]');
const visibleWords = (text: string) => text.replace(/[^\p{L}\p{N}]/gu, '').toLowerCase();

async function routing(page: Page, expectedReply = ''): Promise<Routing> {
  const response = await page.request.get(`/__test/routing?expected_reply=${encodeURIComponent(expectedReply)}`, { headers: adminHeaders });
  expect(response.status()).toBe(200);
  return await response.json() as Routing;
}

async function streamAfter(page: Page, action: () => Promise<void>): Promise<{ request: { agent: string; session_id?: string; cloud_history?: unknown }; end: End }> {
  const incoming = page.waitForResponse((response: Response) =>
    response.request().method() === 'POST' && new URL(response.url()).pathname === '/chat/stream');
  await action();
  const response = await incoming;
  expect(response.status()).toBe(200);
  const request = response.request().postDataJSON() as { agent: string; session_id?: string; cloud_history?: unknown };
  const frames = (await response.text()).split(/\r?\n/)
    .filter(line => line.startsWith('data: '))
    .map(line => JSON.parse(line.slice(6)) as { type: string });
  expect(frames.some(frame => frame.type === 'error')).toBe(false);
  const end = frames.find(frame => frame.type === 'end') as End | undefined;
  expect(end, 'the real stream ends with a receipt').toBeDefined();
  return { request, end: end! };
}
const ask = (page: Page, prompt: string) => streamAfter(page, async () => {
  await field(page).fill(prompt);
  await send(page).click();
});

type SkillStackProof = { installed: boolean; matched_calls: number;
  marker_counts: Record<string, number>; marker_order: string[] };

test.beforeEach(async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'routing-consent', 'isolated routing-consent lane only');
  await page.addInitScript(() => {
    localStorage.setItem('hud.firstrun.dismissed', '1');
    localStorage.setItem('hud.seen', '1');
  });
});

test('a disk-full chat snapshot keeps the visible reply and recovery copy through a later durable turn', async ({page}) => {
  const trial = '/__test/history-disk-full';
  await page.setViewportSize({width: 390, height: 820});
  await page.goto('/v2/chat');
  const session = (await ask(page, '/new')).end.session_id;
  expect(session).toMatch(/^session_[a-f0-9]{32}$/);
  await to(page).selectOption('frigga');
  const prompt = `Synthetic disk-full question ${randomUUID().slice(0, 8)}`;
  const sends: string[] = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname === '/chat/stream' && request.postData()?.includes(prompt)) sends.push(prompt);
  });
  const armed = await page.request.post(trial, {headers: adminHeaders, data: {session_id: session, prompt}});
  expect(armed.status(), await armed.text()).toBe(200);
  let first: {request: {agent: string; session_id?: string}; end: End} | undefined;
  try {
    first = await ask(page, prompt);
    expect(first.end.notices).toEqual(expect.arrayContaining([expect.objectContaining({code: 'history_disk_full'})]));
    expect(first.end.text.trim()).not.toBe('');
    expect(first.end.session_id).toBe(session);
    const active = await page.request.get(trial, {headers: adminHeaders});
    expect(active.status()).toBe(200);
    const activeProof = await active.json();
    expect(activeProof).toMatchObject({armed: true, questions: ['first']});
    expect(activeProof.saved_turns).toEqual([]);
    expect(activeProof.failures).toBeGreaterThan(0);
  } finally {
    const disarmed = await page.request.delete(trial, {headers: adminHeaders});
    expect(disarmed.status(), await disarmed.text()).toBe(200);
    expect((await disarmed.json()).armed).toBe(false);
  }
  expect(first).toBeDefined();
  const initial = first!;
  const visibleReply = page.locator('[data-turn="reply"] [data-turn-body]').last();
  await expect.poll(async () => visibleWords(await visibleReply.textContent() || '')).toBe(visibleWords(initial.end.text));
  const warning = page.locator('[data-history-save-warning]');
  await expect(warning).toBeVisible();
  const unobstructed = (el: Element) => {
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return r.width > 0 && r.height > 0 && r.top >= 0 && r.left >= 0 &&
      r.bottom <= innerHeight && r.right <= innerWidth && !!hit && el.contains(hit);
  };
  await expect.poll(() => warning.getByRole('alert').evaluate(unobstructed)).toBe(true);
  await expect.poll(() => warning.getByRole('button', {name: 'Copy exchange'}).evaluate(unobstructed)).toBe(true);
  expect(await warning.evaluate(el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth)).toBe(true);
  const copy = warning.locator('textarea[readonly]');
  expect(await copy.inputValue()).toContain(prompt);
  expect(await copy.inputValue()).toContain(initial.end.text);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(warning).toBeVisible();
  expect(await copy.inputValue()).toContain(initial.end.text);
  expect(sends).toHaveLength(1);

  const followup = 'Continue the synthetic disk recovery note';
  const later = await ask(page, followup);
  expect(later.end.session_id).toBe(session);
  expect(later.end.notices?.some(n => n.code === 'history_disk_full' || n.code === 'history_save_unconfirmed')).not.toBe(true);
  await expect(warning).toBeVisible();
  expect(await copy.inputValue()).toContain(prompt);
  const recovered = await page.request.get(trial, {headers: adminHeaders});
  expect(recovered.status()).toBe(200);
  const proof = await recovered.json() as {armed: boolean; failures: number; questions: string[];
    saved_turns: Array<{role: string; content: string}>};
  expect(proof.armed).toBe(false);
  expect(proof.questions).toEqual(['first', 'followup']);
  expect(proof.saved_turns.map(row => ({role: row.role, content: row.content}))).toEqual([
    {role: 'user', content: prompt},
    {role: 'assistant', content: initial.end.text},
    {role: 'user', content: followup},
    {role: 'assistant', content: later.end.text},
  ]);
  expect(sends).toHaveLength(1);
  await warning.getByRole('button', {name: 'Dismiss warning'}).click();
  await expect(warning).toHaveCount(0);
  await page.reload();
  await expect(page.getByText(followup, {exact: true})).toBeVisible();
  await expect.poll(async () => visibleWords(await page.locator('[data-turn="reply"] [data-turn-body]').last().textContent() || '')).toBe(visibleWords(later.end.text));
  expect(sends).toHaveLength(1);
});

test('Model Setup opens the live local catalog and distinguishes loaded context from the maximum', async ({page}) => {
  await page.goto('/v2/console/model-setup');
  await page.getByRole('link', {name: /Browse local models/}).click();
  await expect(page).toHaveURL(/\/v2\/console\/lm-studio/);
  await expect(page.getByRole('heading', {name: 'Local models', exact: true}).first()).toBeVisible();
  const search = page.getByRole('searchbox', {name: 'Search models'});
  await page.getByRole('combobox', {name: 'Provider', exact: true}).selectOption('lm-studio');
  await search.fill('absent-model');
  await expect(page.getByText('Q4_K_M', {exact: false})).toHaveCount(0);
  await search.fill('ROUTING-LOCAL');
  await page.locator('summary').filter({hasText: /^Details$/}).click();
  await expect(page.getByText('Q4_K_M', {exact: false})).toBeVisible();
  await expect(page.getByText('8,192', {exact: false})).toBeVisible();
  await expect(page.getByText('131,072', {exact: false})).toBeVisible();
  await page.reload();
  await page.locator('summary').filter({hasText: /^Details$/}).click();
  await expect(page.getByText('Q4_K_M', {exact: false})).toBeVisible();
});

test('ordered skill picker sends the edited stack once and loads only its selected skills in order', async ({page}) => {
  const fixture = '/__test/skill-stack';
  const installed = await page.request.post(fixture, {headers: adminHeaders});
  expect(installed.status()).toBe(200);
  expect((await installed.json() as SkillStackProof).installed).toBe(true);
  const proof = async () => {
    const response = await page.request.get(fixture, {headers: adminHeaders});
    expect(response.status()).toBe(200);
    return await response.json() as SkillStackProof;
  };
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  await to(page).selectOption('frigga');
  const task = 'Synthetic stacked skill browser proof.';
  await field(page).fill(task);
  const choose = async (name: string) => {
    await page.getByRole('button', {name: 'Options', exact: true}).click();
    await page.getByRole('button', {name: 'Skills', exact: true}).click();
    await page.getByRole('button', {name: `Trial Order ${name.toUpperCase()} — /trial-order-${name}`}).click();
  };
  for (const name of ['a', 'b', 'c']) await choose(name);
  const selected = page.getByRole('region', {name: 'Selected skills'});
  await expect(selected).toContainText('/trial-order-a');
  await expect(field(page)).toHaveValue('/trial-order-a /trial-order-b /trial-order-c ' + task);
  await selected.getByRole('button', {name: 'Move trial-order-c up'}).click();
  await selected.getByRole('button', {name: 'Remove trial-order-a'}).click();
  const message = '/trial-order-c /trial-order-b ' + task;
  await expect(field(page)).toHaveValue(message);
  expect((await proof()).matched_calls).toBe(0);

  await page.setViewportSize({width: 390, height: 844});
  const language = async (code: 'en' | 'ro') => {
    const saved = page.waitForResponse(r => r.request().method() === 'PUT'
      && new URL(r.url()).pathname === '/api/preferences/appearance' && r.ok()
      && r.request().postDataJSON().lang === code);
    await page.getByRole('radio', {name: new RegExp('^' + code.toUpperCase() + ' ')}).click();
    await saved;
  };
  await language('ro');
  try {
    await expect(page.getByRole('region', {name: 'Abilități selectate'})
      .getByRole('button', {name: 'Elimină trial-order-c'})).toBeVisible();
  } finally {
    await language('en');
  }
  await expect(field(page)).toHaveValue(message);
  expect((await proof()).matched_calls).toBe(0);

  const sent = await streamAfter(page, () => send(page).click());
  expect(sent.request.agent).toBe('frigga');
  expect((sent.request as {message?: string}).message).toBe(message);
  await expect.poll(async () => (await proof()).matched_calls).toBe(1);
  const observed = await proof();
  expect(observed.marker_counts).toMatchObject({
    'trial-order-a': 0, 'trial-order-b': 1, 'trial-order-c': 1,
  });
  expect(observed.marker_order).toEqual(['trial-order-c', 'trial-order-b']);
});

// Exercise visible streaming before the cloud trial installs its synthetic provider key.
for (const interruption of ['Stop', 'reload']) {
  test(`reopen a saved fragment after ${interruption} without replaying it`, async ({page}) => {
    await page.goto('/v2/chat');
    await expect(to(page)).toBeVisible();
    const session = (await ask(page, '/new')).end.session_id;
    await to(page).selectOption('frigga');
    await page.getByRole('button', {name: 'Options', exact: true}).click();
    await page.getByRole('button', {name: 'Save interrupted text to this hub', exact: true}).click();
    // With reconnection off, a reload ends the reply and leaves its fragment.
    if (interruption === 'reload') await page.getByRole('button', {name: 'Reconnect text replies', exact: true}).click();
    await page.keyboard.press('Escape');
    await ask(page, 'Check a normal completed reply first.');
    const complete = await (await page.request.get('/memory', {headers: adminHeaders})).json();
    expect(complete.turns.at(-1).role).toBe('assistant');
    expect(complete.turns.some((row: {interrupted_reply?: unknown}) => row.interrupted_reply)).toBe(false);
    const prompt = 'Pause after a visible fragment for the ' + interruption + ' test.';
    let sent = 0;
    page.on('request', request => {
      if (new URL(request.url()).pathname === '/chat/stream' && request.postDataJSON().message === prompt) sent++;
    });
    await field(page).fill(prompt);
    await send(page).click();
    await expect(page.getByText('Recovered violet notebook.', {exact: false}).first()).toBeVisible();
    if (interruption === 'Stop') {
      const stopped = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/interrupt');
      await page.getByRole('button', {name: 'Stop this reply'}).click();
      expect((await (await stopped).json()).interrupted).toBe(1);
    }
    await page.reload();
    const saved = page.locator('[data-saved-fragment]');
    await expect(saved).toHaveCount(1);
    await expect(saved).toContainText('Recovered violet notebook.');
    const history = await (await page.request.get('/memory', {headers: adminHeaders})).json();
    expect(history.session).toBe(session);
    const question = history.turns.find((row: {content:string}) => row.content === prompt);
    await expect(saved).toContainText(question.interrupted_reply.text);
    await expect(saved.getByRole('button')).toHaveCount(0);
    await page.reload();
    await expect(saved).toHaveCount(1);
    expect(sent).toBe(1);
    await to(page).selectOption('frigga');
    if (interruption === 'Stop') await page.getByRole('button', {name: 'Resume chat'}).click();   // H060
    const next = await ask(page, 'Check the next question.');
    expect(next.end).not.toHaveProperty('held');
    expect((await routing(page)).local.fragment_in_followup).toBe(false);
    await ask(page, '/new');
  });
}

// The later provider setup can defer all visible text until completion.
test('a visible short stream retries a busy resume and completes the same reply once', async ({page}) => {
  await routing(page);
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  const session = (await ask(page, '/new')).end.session_id;
  await to(page).selectOption('frigga');
  const options = page.getByRole('button', {name: 'Options', exact: true});
  const option = page.getByRole('button', {name: 'Reconnect text replies'});
  await options.click();
  await expect(option).toHaveAttribute('aria-pressed', 'true');
  await page.keyboard.press('Escape');
  const before = await routing(page);
  const trial = '/__test/reconnect-stream';
  type Trial = {prompt: string; first: string; reply: string; waiting: boolean; calls: number};
  const read = async (): Promise<Trial> => {
    const response = await page.request.get(trial, {headers: adminHeaders});
    expect(response.status()).toBe(200);
    return response.json() as Promise<Trial>;
  };
  const {prompt, first, reply: expectedReply} = await read();
  const requests: string[] = [];
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (path === '/chat/stream') requests.push('send ' + request.postDataJSON().message);
    if (path === '/chat/stream/resume') requests.push('resume ' + request.headers()['last-event-id']);
  });
  let releaseResume!: () => void;
  const holdResume = new Promise<void>(resolve => { releaseResume = resolve; });
  let resumeAttempts = 0;
  await page.route('**/chat/stream/resume', async route => {
    if (++resumeAttempts === 1) {
      await route.fulfill({status: 503, contentType: 'application/json', body: '{"error":"transient"}'});
    } else {
      await holdResume;
      await route.continue();
    }
  });

  // Forward real events until the browser has painted a fragment.
  const cutReply = await page.evaluateHandle(() => {
    let cut!: () => string;
    const original = window.fetch.bind(window);
    window.fetch = async (...args) => {
      const response = await original(...args);
      if (new URL(response.url).pathname === '/chat/stream/resume' && response.ok) {
        // The end frame contains a full copy that could hide a dropped or repeated token.
        const frames = await response.text();
        const end = frames.lastIndexOf('id: ');
        if (end < 0 || !/"type"\s*:\s*"end"/.test(frames.slice(end))) throw new Error('Missing final reply');
        return new Response(new ReadableStream<Uint8Array>({start(controller) {
          const encoder = new TextEncoder();
          controller.enqueue(encoder.encode(frames.slice(0, end)));
          window.addEventListener('finish-reply', () => {
            controller.enqueue(encoder.encode(frames.slice(end)));
            controller.close();
          }, {once:true});
        }}), {headers:response.headers});
      }
      if (new URL(response.url).pathname !== '/chat/stream' ||
          response.headers.get('X-Nerva-Reconnect') !== '1') return response;
      const reader = response.body!.getReader();
      const decoder = new TextDecoder();
      let prefix = '';
      let dropped = false;
      const interrupted = new ReadableStream<Uint8Array>({
        start(controller) {
          cut = () => {
            dropped = true;
            void reader.cancel().catch(() => {});
            controller.close();
            const complete = prefix.slice(0, prefix.lastIndexOf('\n\n') + 2);
            return Array.from(complete.matchAll(/^id: (\d+)/gm)).pop()![1];
          };
        },
        async pull(controller) {
          const {done, value} = await reader.read();
          if (dropped) return;
          if (done) return controller.close();
          prefix += decoder.decode(value, {stream:true});
          controller.enqueue(value);
        },
      });
      return new Response(interrupted, {headers: response.headers, status: response.status});
    };
    return () => cut();
  });

  await field(page).fill(prompt);
  await send(page).click();
  const visibleReply = page.locator('[data-turn="reply"]').last().locator('[data-turn-body]');
  await expect(visibleReply).toContainText(first.split(' ')[0], {timeout: 30_000});
  expect(first.startsWith((await visibleReply.innerText()).trim())).toBe(true);
  await expect.poll(async () => (await read()).waiting).toBe(true);
  expect(requests).toEqual(['send ' + prompt]);
  const refusedResume = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/stream/resume' && r.status() === 503);
  const cursor = await cutReply.evaluate(cut => cut());
  const transient = await refusedResume;
  expect(transient.headers()['retry-after']).toBeUndefined();
  const expectedRequests = ['send ' + prompt, 'resume ' + cursor, 'resume ' + cursor];
  await expect.poll(() => requests).toEqual(expectedRequests);
  const notice = page.locator('.n-composer__reconnect-status');
  await expect(notice).toContainText('Your question will not be sent again');
  const viewport = page.viewportSize()!;
  await page.setViewportSize({width:390, height:820});
  await expect(notice).toBeVisible();
  expect(await notice.evaluate(el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth)).toBe(true);
  await page.setViewportSize(viewport);
  expect((await read()).waiting).toBe(true);
  const successfulResume = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/stream/resume' && r.status() === 200);
  releaseResume();
  expect((await page.request.put(trial, {headers: adminHeaders})).status()).toBe(200);
  await successfulResume;
  await expect(visibleReply).toHaveText(expectedReply, {timeout: 30_000});
  await expect(page.getByRole('button', {name:'Stop this reply'})).toBeVisible();
  await page.evaluate(() => window.dispatchEvent(new Event('finish-reply')));
  await expect(page.locator('[data-turn="reply"] [data-marker="localRunner"]')).toHaveCount(1);
  await expect(visibleReply).toHaveText(expectedReply);
  expect(requests).toEqual(expectedRequests);
  const after = await routing(page);
  expect(after.cloud.count).toBe(before.cloud.count);
  expect((await read()).calls).toBe(1);
  const history = await page.request.get('/memory', {headers: adminHeaders});
  expect(history.status()).toBe(200);
  const transcript = await history.json();
  expect(transcript.session).toBe(session);
  expect(transcript.turns.filter((turn: {content:string}) => turn.content === prompt)).toHaveLength(1);
  expect(transcript.turns.filter((turn: {role:string; content:string}) => turn.role === 'assistant' && turn.content === expectedReply)).toHaveLength(1);
  await page.reload();
  await expect(visibleReply).toHaveText(expectedReply);
  expect(await page.evaluate(() => sessionStorage.getItem('nerva.chat.session_id'))).toBe(session);
  await options.click();
  await expect(option).toHaveAttribute('aria-pressed', 'true');
});

/** The held local reply of /__test/reconnect-stream, and what its page asked the hub for. */
async function heldReply(page: Page, context: BrowserContext, prepare = async () => {}) {
  const trial = '/__test/reconnect-stream';
  const read = async (): Promise<{prompt: string; first: string; reply: string; waiting: boolean; calls: number}> =>
    (await page.request.get(trial, {headers: adminHeaders})).json();
  expect((await page.request.post(trial, {headers: adminHeaders})).status()).toBe(200);
  const {prompt, first, reply, calls} = await read();
  const requests: string[] = [];
  context.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (/^\/chat\/(stream|stream\/(attach|discard)|interrupt)$/.test(path)) requests.push(path);
  });
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  const session = (await ask(page, '/new')).end.session_id!;
  await to(page).selectOption('frigga');
  await prepare();
  requests.length = 0;
  await field(page).fill(prompt);
  await send(page).click();
  const body = (target: Page) => target.locator('[data-turn="reply"]').last().locator('[data-turn-body]');
  await expect(body(page)).toContainText(first.split(' ')[0], {timeout: 30_000});
  await expect.poll(async () => (await read()).waiting).toBe(true);
  const finish = async () => expect((await page.request.put(trial, {headers: adminHeaders})).status()).toBe(200);
  const saved = async () => {
    const view = await (await page.request.get(`/sessions/${session}/view`, {headers: adminHeaders})).json();
    return view.turns.map((turn: {role: string; content: string}) => [turn.role, turn.content]);
  };
  return {prompt, first, reply, requests, body, finish, saved, calls: async () => (await read()).calls - calls};
}

test('a page reloaded in the middle of a reply shows all of it without asking again', async ({page, context}) => {
  const held = await heldReply(page, context);
  await page.reload();
  await expect(page.getByText(held.prompt, {exact: true})).toHaveCount(1);
  await expect(held.body(page)).toContainText(held.first.split(' ')[0]);
  await expect(page.getByRole('button', {name: 'Stop this reply'})).toBeVisible();
  // Gone again, and this time the reply ends with no page open at all.
  await page.goto('about:blank');
  await held.finish();
  await expect.poll(held.saved).toContainEqual(['assistant', held.reply]);
  await page.goto('/v2/chat');
  await expect(held.body(page)).toHaveText(held.reply);
  await expect(page.getByText(held.prompt, {exact: true})).toHaveCount(1);
  expect(held.requests.filter(path => path === '/chat/stream')).toHaveLength(1);
  expect(held.requests).toContain('/chat/stream/attach');
  expect(await held.calls()).toBe(1);
  expect((await held.saved()).filter(([role]: string[]) => role === 'user')).toEqual([['user', held.prompt]]);
});

test('a two-way connection cut in the middle of a reply is opened again and shows all of it once', async ({page, context}) => {
  await page.addInitScript(() => {
    const Native = window.WebSocket;
    const sockets: WebSocket[] = (window as any).chatSockets = [];
    window.WebSocket = class extends Native {
      constructor(url: string | URL, protocols?: string | string[]) {
        super(url, protocols);
        if (new URL(String(url)).pathname === '/chat/wire') sockets.push(this);
      }
    };
  });
  const sockets = () => page.evaluate(() => (window as any).chatSockets.map((ws: WebSocket) => [ws.readyState, ws.protocol]));
  const held = await heldReply(page, context, async () => {
    await page.getByRole('button', {name: 'Options', exact: true}).click();
    const wire = page.getByRole('button', {name: 'Use a two-way connection'});
    await expect(wire).toHaveAttribute('aria-pressed', 'false');
    await wire.click();
    await expect(wire).toHaveAttribute('aria-pressed', 'true');
    await page.keyboard.press('Escape');
  });
  expect(await sockets()).toEqual([[1, 'nerva.chat.v1']]);
  await page.evaluate(() => (window as any).chatSockets[0].close());
  await expect.poll(sockets).toEqual([[3, 'nerva.chat.v1'], [1, 'nerva.chat.v1']]);
  await held.finish();
  await expect(held.body(page)).toHaveText(held.reply);
  await expect(page.getByText(held.prompt, {exact: true})).toHaveCount(1);
  await expect.poll(held.saved).toContainEqual(['assistant', held.reply]);
  expect(held.requests.filter(path => path !== '/chat/stream/discard')).toEqual([]);   // all of it over the sockets
  expect(await held.calls()).toBe(1);
});

test('a retried message goes on without its page, which then follows it to the new conversation', async ({page, context}) => {
  const trial = '/__test/reconnect-stream', held = await heldReply(page, context);
  await held.finish();
  await expect(held.body(page)).toHaveText(held.reply);
  const chosen = () => page.evaluate(() => sessionStorage.getItem('nerva.chat.session_id'));
  const before = await chosen();
  expect((await page.request.post(trial, {headers: adminHeaders})).status()).toBe(200);
  await field(page).fill('/retry');
  await send(page).click();
  await expect.poll(async () => (await (await page.request.get(trial, {headers: adminHeaders})).json()).waiting).toBe(true);
  await page.reload();
  await expect(page.getByRole('button', {name: 'Stop this reply'})).toBeVisible();
  expect(await chosen()).toBe(before);
  await held.finish();
  await expect.poll(chosen).not.toBe(before);
  await expect(held.body(page)).toHaveText(held.reply);
  await expect(page.getByText(held.prompt, {exact: true})).toHaveCount(1);
  const view = await (await page.request.get(`/sessions/${await chosen()}/view`, {headers: adminHeaders})).json();
  expect(view.turns.map((turn: {role: string; content: string}) => [turn.role, turn.content]))
    .toEqual([['user', held.prompt], ['assistant', held.reply]]);
  expect(held.requests.filter(path => path === '/chat/stream')).toHaveLength(2);
  expect(await held.calls()).toBe(2);
});

test('an image question goes on without its page, and a reload shows the whole answer', async ({page}) => {
  const trial = '/__test/reconnect-stream', read = async () => (await page.request.get(trial, {headers: adminHeaders})).json();
  expect((await page.request.post(`${trial}?image=1`, {headers: adminHeaders})).status()).toBe(200);
  const before = (await read()).images;
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  const session = (await ask(page, '/new')).end.session_id!;
  await to(page).selectOption('frigga');
  await page.getByLabel('Attach images', {exact: true}).setInputFiles({name: 'square.png', mimeType: 'image/png', buffer: Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64')});
  const question = `Which synthetic square is this ${randomUUID().slice(0, 8)}`;
  await field(page).fill(question);
  await expect(send(page)).toBeEnabled();
  await send(page).click();
  await expect.poll(async () => (await read()).waiting).toBe(true);
  await page.reload();
  await expect(page.getByText(question, {exact: true})).toHaveCount(1);
  await expect(page.getByRole('button', {name: 'Stop this reply'})).toBeVisible();
  expect((await page.request.put(trial, {headers: adminHeaders})).status()).toBe(200);
  const saved = async () => (await (await page.request.get(`/sessions/${session}/view`, {headers: adminHeaders})).json()).turns;
  await expect.poll(async () => (await saved()).length).toBe(2);
  const [asked, answer] = await saved();
  expect([asked.content, answer.role]).toEqual([`${question}\n[1 image attached]`, 'assistant']);
  const shown = page.locator('[data-turn="vision"]');
  await expect(shown).toContainText(answer.content);
  await expect(page.getByRole('button', {name: 'Stop this reply'})).toHaveCount(0);
  await page.reload();
  await expect(shown).toContainText(answer.content);
  await expect(shown).toHaveCount(1);
  expect((await read()).images - before).toBe(1);
});

test('a popped-out chat owns the running reply and comes back without a second backend turn', async ({page, context}) => {
  const held = await heldReply(page, context);
  await field(page).fill('Words kept in the first window');
  const opening = context.waitForEvent('page');
  await page.getByRole('button', {name: 'Options', exact: true}).click();
  await page.getByRole('button', {name: 'Open chat in a new window', exact: true}).click();
  const child = await opening;
  await expect(held.body(child)).toContainText(held.first.split(' ')[0]);
  await expect(child.getByRole('button', {name: 'Stop this reply'})).toBeVisible();
  // The first window reads: it can neither send nor stop, and it did not end the reply.
  await expect(page.getByText('This chat is open in another window.', {exact: false})).toBeVisible();
  await expect(page.getByRole('button', {name: 'Stop this reply'})).toHaveCount(0);
  await expect(send(page)).toBeDisabled();
  expect(held.requests).toEqual(['/chat/stream', '/chat/stream/attach']);
  await field(child).fill('Words typed in the second window');
  await page.getByRole('button', {name: 'Bring back here', exact: true}).click();
  await expect(held.body(page)).toContainText(held.first.split(' ')[0]);
  await expect(page.getByRole('button', {name: 'Stop this reply'})).toBeVisible();
  await expect(field(page)).toHaveValue('Words kept in the first window\nWords typed in the second window');
  await expect(field(child)).toHaveValue('');
  await expect(child.getByText('This chat is open in another window.', {exact: false})).toBeVisible();
  await expect(send(child)).toBeDisabled();
  await held.finish();
  await expect(held.body(page)).toHaveText(held.reply, {timeout: 30_000});
  await expect(held.body(child)).toHaveText(held.reply);
  await child.close();
  expect(held.requests.filter(path => path !== '/chat/stream/discard')).toEqual(
    ['/chat/stream', '/chat/stream/attach', '/chat/stream/attach']);
  expect(await held.calls()).toBe(1);
  expect(await held.saved()).toEqual([['user', held.prompt], ['assistant', held.reply]]);
});

test('closing the popped-out window in the middle of a reply restores it in the first one', async ({page, context}) => {
  const held = await heldReply(page, context);
  const opening = context.waitForEvent('page');
  await page.getByRole('button', {name: 'Options', exact: true}).click();
  await page.getByRole('button', {name: 'Open chat in a new window', exact: true}).click();
  const child = await opening;
  await expect(child.getByRole('button', {name: 'Stop this reply'})).toBeVisible();
  await expect(send(page)).toBeDisabled();
  await child.close();
  await expect(page.getByRole('button', {name: 'Stop this reply'})).toBeVisible();
  await held.finish();
  await expect(held.body(page)).toHaveText(held.reply, {timeout: 30_000});
  await expect(page.getByText(held.prompt, {exact: true})).toHaveCount(1);
  expect(held.requests.filter(path => path === '/chat/stream')).toHaveLength(1);
  expect(held.requests).not.toContain('/chat/interrupt');
  expect(await held.calls()).toBe(1);
});

for (const move of ['stays', 'reloads', 'moves to another window'] as const) {
  test(`two questions in flight are both answered in full when the page ${move}`, async ({page, context}) => {
    const held = await heldReply(page, context);
    const second = `Synthetic question asked meanwhile ${randomUUID().slice(0, 8)}`;
    await field(page).fill(second);
    await send(page).click();
    await expect.poll(() => held.requests.filter(path => path === '/chat/stream')).toHaveLength(2);
    let shown = page;
    if (move === 'reloads') await page.reload();
    else if (move === 'moves to another window') {
      const opening = context.waitForEvent('page');
      await page.getByRole('button', {name: 'Options', exact: true}).click();
      await page.getByRole('button', {name: 'Open chat in a new window', exact: true}).click();
      shown = await opening;
    }
    await expect(shown.getByText(second, {exact: true})).toHaveCount(1);
    if (shown !== page || move === 'reloads')
      await expect(shown.locator('[data-turn="reply"]').filter({hasText: held.first.split(' ')[0]})).toHaveCount(1);
    await held.finish();
    await expect.poll(async () => (await held.saved()).length, {timeout: 30_000}).toBe(4);
    const saved = await held.saved();
    expect(saved.map(([role]: string[]) => role)).toEqual(['user', 'assistant', 'user', 'assistant']);
    const replies = shown.locator('[data-turn="reply"] [data-turn-body]');
    for (const [fromEnd, row] of [saved[3], saved[1]].entries())
      await expect.poll(async () => visibleWords(await replies.nth(await replies.count() - 1 - fromEnd).textContent() || '')).toBe(visibleWords(row[1]));
    await expect(shown.getByText('may be incomplete', {exact: false})).toHaveCount(0);
    expect(held.requests.filter(path => path === '/chat/stream')).toHaveLength(2);
    expect(await held.calls()).toBe(2);   // one for each: the second carries the first as history
  });
}

/** The shell's two windows and its fixed actions; it denies every new window (desktop/src-tauri/src/main.rs). */
async function desktopShell(context: BrowserContext) {
  await context.addInitScript(() => {
    window.open = () => { throw new Error('denied by the shell'); };
    (window as any).__TAURI__ = {core: {invoke: async (command: string, args: {action?: string}) => {
      if (command === 'desktop_action') new BroadcastChannel('test-shell').postMessage(args.action);
      return {};
    }}};
    if (!location.search.includes('floating'))
      new BroadcastChannel('test-shell').onmessage = ({data}) => { if (data === 'handoff') window.dispatchEvent(new Event('nerva-desktop-handoff')); };
  });
}

test('in the desktop app a chat moves to the floating window and back with both replies in flight', async ({page, context}) => {
  await desktopShell(context);
  const held = await heldReply(page, context);
  const second = `Synthetic question asked meanwhile ${randomUUID().slice(0, 8)}`;
  await field(page).fill(second);
  await send(page).click();
  await expect.poll(() => held.requests.filter(path => path === '/chat/stream')).toHaveLength(2);
  const floating = await context.newPage();
  await floating.goto('/v2/?desktop=floating');
  await expect(floating.locator('[data-chatpage="floating"]')).toBeVisible();
  await page.getByRole('button', {name: 'Options', exact: true}).click();
  await page.getByRole('button', {name: 'Open chat in the floating window', exact: true}).click();
  await expect(floating.getByText(second, {exact: true})).toHaveCount(1);
  await expect(to(floating)).toHaveValue('frigga');
  await expect(floating.locator('[data-turn="reply"]').filter({hasText: held.first.split(' ')[0]})).toHaveCount(1);
  await expect(page.getByRole('button', {name: 'Bring back here', exact: true})).toBeVisible();
  await expect(send(page)).toBeDisabled();
  await field(floating).fill('Typed in the floating window');
  await floating.getByRole('button', {name: 'Open in app', exact: true}).click();
  await expect(field(page)).toHaveValue('Typed in the floating window');
  await expect(send(floating)).toBeDisabled();
  await held.finish();
  await expect.poll(async () => (await held.saved()).length, {timeout: 30_000}).toBe(4);
  const saved = await held.saved();
  const replies = page.locator('[data-turn="reply"] [data-turn-body]');
  for (const [fromEnd, row] of [saved[3], saved[1]].entries())
    await expect.poll(async () => visibleWords(await replies.nth(await replies.count() - 1 - fromEnd).textContent() || '')).toBe(visibleWords(row[1]));
  expect(held.requests.filter(path => path === '/chat/stream')).toHaveLength(2);
  expect(held.requests).not.toContain('/chat/interrupt');
  expect(await held.calls()).toBe(2);
});

test('the floating window keeps its text through a reload, and Open in app finds a main window that went on', async ({page, context}) => {
  await desktopShell(context);
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  const earlier = (await ask(page, '/new')).end.session_id!;
  const held = await heldReply(page, context);
  const session = await page.evaluate(() => sessionStorage.getItem('nerva.chat.session_id'));
  const floating = await context.newPage();
  await floating.goto('/v2/?desktop=floating');
  await expect(floating.locator('[data-chatpage="floating"]')).toBeVisible();
  await page.getByRole('button', {name: 'Options', exact: true}).click();
  await page.getByRole('button', {name: 'Open chat in the floating window', exact: true}).click();
  await expect(held.body(floating)).toContainText(held.first.split(' ')[0]);
  await field(floating).fill('Typed in the floating window');
  await floating.reload();
  await expect(held.body(floating)).toContainText(held.first.split(' ')[0]);
  await expect(field(floating)).toHaveValue('Typed in the floating window');
  await expect(field(page)).toHaveValue('');
  await expect(page.getByRole('button', {name: 'Continue here', exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Options', exact: true}).click();
  await page.getByRole('button', {name: 'Open a saved chat', exact: true}).click();
  await page.getByLabel('Title, ID or latest').fill(earlier);
  await page.getByRole('button', {name: 'Open', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Continue here', exact: true})).toHaveCount(0);
  await field(page).fill('Mine');
  await floating.getByRole('button', {name: 'Open in app', exact: true}).click();
  await expect(page.getByText('The chat from the floating window stays there.', {exact: false})).toBeVisible();
  await field(page).fill('');
  await floating.getByRole('button', {name: 'Open in app', exact: true}).click();
  await expect(field(page)).toHaveValue('Typed in the floating window');
  await expect(held.body(page)).toContainText(held.first.split(' ')[0]);
  await expect(page.getByRole('button', {name: 'Stop this reply'})).toBeVisible();   // it is still being written
  expect(await page.evaluate(() => sessionStorage.getItem('nerva.chat.session_id'))).toBe(session);
  await expect(field(floating)).toHaveValue('');
  await held.finish();
  await expect(held.body(page)).toHaveText(held.reply, {timeout: 30_000});
  expect(held.requests).not.toContain('/chat/interrupt');
  expect(await held.calls()).toBe(1);
  expect(await held.saved()).toEqual([['user', held.prompt], ['assistant', held.reply]]);
});

test('cloud history is current-only by default, then includes the reviewed session only', async ({ page }) => {
  const initial = await routing(page);
  expect(initial.cloud.count).toBe(0);

  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  await to(page).selectOption('frigga');
  await expect(to(page)).toHaveValue('frigga');
  const unrelated = await ask(page, 'UNRELATED SESSION SENTINEL');
  expect(unrelated.end.session_id).toEqual(expect.any(String));
  const fresh = await ask(page, '/new');
  expect(fresh.end.session_id).toEqual(expect.any(String));
  expect(fresh.end.session_id).not.toBe(unrelated.end.session_id);
  // A new chat drops the chosen recipient by design; choose Frigga again before its first turn.
  await to(page).selectOption('frigga');
  await expect(to(page)).toHaveValue('frigga');
  const first = await ask(page, 'Synthetic local route proof, first turn.');
  expect(first.request.agent).toBe('frigga');
  expect(first.request.session_id).toEqual(expect.any(String));
  expect(first.end.agent).toBe('frigga');
  expect(first.end.session_id).toEqual(expect.any(String));
  expect(first.end.session_id).toBe(first.request.session_id);
  expect(first.end.text.trim()).not.toBe('');
  const localWire = await routing(page);
  expect(localWire.local.count).toBeGreaterThan(initial.local.count);
  expect(localWire.cloud.count).toBe(0);
  expect(first.end.model_calls).toContainEqual({ provider: 'lm-studio', model: localWire.local.model });
  const localReply = page.locator('[data-turn="reply"]').filter({ has: page.locator('[data-footnote][data-marker="localRunner"]') });
  await expect.poll(async () => visibleWords(await localReply.locator('[data-turn-body]').textContent() || '')).toBe(visibleWords(first.end.text));
  await expect(localReply.locator('[data-footnote]')).toHaveAttribute('data-marker', 'localRunner');
  await expect(localReply.locator('[data-footnote]')).toContainText(localWire.local.model!);

  // The real administrator route first refuses the key without data-policy
  // acknowledgement; no cloud generation can occur during that refusal.
  const refused = await page.request.put('/api/admin/integrations/model.gemini/key', {
    headers: adminHeaders, data: { value: 'fixture-synthetic-key' },
  });
  expect(refused.status()).toBe(409);
  expect(await refused.json()).toMatchObject({ error: 'selection_guard', needs: ['acknowledge_training'] });
  expect((await routing(page)).cloud.count).toBe(0);

  // The same shipped route audits explicit consent before storing the synthetic
  // key or updating the live router.
  const consent = await page.request.put('/api/admin/integrations/model.gemini/key', {
    headers: adminHeaders,
    data: { value: 'fixture-synthetic-key', acknowledge_training: true },
  });
  expect(consent.status(), await consent.text()).toBe(200);
  expect((await routing(page)).cloud.count).toBe(0);

  await to(page).selectOption('athena');
  await expect(to(page)).toHaveValue('athena');
  const second = await ask(page, 'Synthetic consented cloud route proof, second turn.');
  expect(second.request.agent).toBe('athena');
  expect(second.request.session_id).toBe(first.end.session_id);
  expect(second.request.cloud_history).toBeUndefined();
  expect(second.end.agent).toBe('athena');
  expect(second.end.session_id).toBe(first.end.session_id);
  expect(second.end.text.trim()).not.toBe('');
  const cloudWire = await routing(page, first.end.text);
  expect(cloudWire.cloud.count).toBeGreaterThan(0);
  expect(cloudWire.cloud.requests).toHaveLength(1);
  expect(cloudWire.cloud.requests[0]).toEqual({ current_turn_seen: true, prior_user_seen: false,
    prior_reply_seen: false, unrelated_session_seen: false });
  expect(second.end.model_calls).toContainEqual({ provider: 'gemini', model: cloudWire.cloud.model });
  await expect(page.locator('[data-turn="owner"]')).toHaveCount(2);
  await expect(page.locator('[data-turn="reply"]')).toHaveCount(3); // /new leaves its command receipt in the fresh chat
  const cloudReply = page.locator('[data-turn="reply"]').filter({ has: page.locator('[data-footnote][data-marker="cloud"]') });
  await expect.poll(async () => visibleWords(await cloudReply.locator('[data-turn-body]').textContent() || '')).toBe(visibleWords(second.end.text));
  await expect(cloudReply.locator('[data-footnote]')).toHaveAttribute('data-marker', 'cloud');
  await expect(cloudReply.locator('[data-footnote]')).toContainText(cloudWire.cloud.model!);
  await expect(localReply.locator('[data-footnote]')).toHaveAttribute('data-marker', 'localRunner');

  const thirdPrompt = 'Include earlier turns for this question.';
  await field(page).fill(thirdPrompt);
  const previewResponse = page.waitForResponse(response => new URL(response.url()).pathname === '/api/chat/cloud-history/preview');
  await page.getByRole('button', { name: 'Review earlier turns' }).click();
  const preview = await previewResponse;
  expect(preview.status()).toBe(200);
  expect(preview.request().postDataJSON()).toEqual({ session_id: first.end.session_id, agent: 'athena', message: thirdPrompt });
  const review = page.getByRole('dialog', { name: 'Send earlier turns' });
  await expect(review).toContainText(`${cloudWire.cloud.model}`);
  expect((await routing(page)).cloud.count).toBe(1);
  await review.getByRole('button', { name: 'Cancel' }).click();
  await expect(field(page)).toHaveValue(thirdPrompt);
  expect((await routing(page)).cloud.count).toBe(1);

  const nextPreviewResponse = page.waitForResponse(response => new URL(response.url()).pathname === '/api/chat/cloud-history/preview');
  await page.getByRole('button', { name: 'Review earlier turns' }).click();
  const nextPreview = await nextPreviewResponse;
  expect(nextPreview.status()).toBe(200);
  const grant = await nextPreview.json() as { session_id: string; agent: string; provider: string; model: string; revision: string };
  await expect(review).toContainText(`${grant.provider} / ${grant.model}`);
  expect((await routing(page)).cloud.count).toBe(1);
  const third = await streamAfter(page, () => review.getByRole('button', { name: 'Include and send' }).click());
  expect(third.request.cloud_history).toEqual(grant);
  expect(third.request.session_id).toBe(first.end.session_id);
  expect(third.end.session_id).toBe(first.end.session_id);
  expect(third.end.model_calls).toContainEqual({ provider: 'gemini', model: grant.model });
  const after = await routing(page, first.end.text);
  expect(after.cloud.requests).toHaveLength(2);
  expect(after.cloud.requests[1].prior_user_seen).toBe(true);
  expect(after.cloud.requests[1].prior_reply_seen).toBe(true);
  expect(after.cloud.requests[1].unrelated_session_seen).toBe(false);
});

test('a second window recovers a deleted chat and sends the restored text exactly once', async ({ page, context }) => {
  await routing(page); // Only the disposable hub exposes this fixture endpoint.
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  const old = (await ask(page, '/new')).end.session_id;
  expect(old).toMatch(/^session_[a-f0-9]+$/);
  await to(page).selectOption('frigga');
  expect((await ask(page, 'Disposable original conversation')).end.session_id).toBe(old);

  const other = await context.newPage();
  await other.addInitScript(id => sessionStorage.setItem('nerva.chat.session_id', id!), old);
  await other.goto('/v2/chat');
  await expect(other.getByText('Disposable original conversation', { exact: true })).toBeVisible();
  const prompt = 'Recover this synthetic question exactly once';
  await field(other).fill(prompt);
  const current = (await ask(page, '/new')).end.session_id;
  expect(current).toBeTruthy();
  expect(current).not.toBe(old);
  const removed = await page.request.delete(`/sessions/${old}?confirm=DELETE`, { headers: adminHeaders });
  expect(removed.status(), await removed.text()).toBe(200);

  const initial = await routing(page);
  await expect(other.getByText(/This chat is no longer available/)).toBeVisible();
  await expect(field(other)).toHaveValue(prompt);
  expect(await other.evaluate(() => sessionStorage.getItem('nerva.chat.session_id'))).toBe(old);
  const attempts: string[] = [];
  other.on('request', request => {
    if (new URL(request.url()).pathname === '/chat/stream') attempts.push(request.postDataJSON().session_id);
  });
  // Even if the user sends to the retired selection, the normal refusal is recoverable.
  await send(other).click();
  await expect(other.getByText(/The message was refused/)).toBeVisible();
  await other.getByRole('button', {name:'Open current chat'}).click();
  await expect(other.getByText(/Current chat opened/)).toBeVisible();
  await other.getByRole('button', {name:'Restore message 1'}).click();
  await expect(field(other)).toHaveValue(prompt);
  expect(attempts).toEqual([old]);
  expect((await routing(page)).local.recovered).toBe(0);
  await to(other).selectOption('frigga');
  const reply = await streamAfter(other, () => send(other).click());
  expect(reply.end.session_id).toBe(current);
  expect(attempts).toEqual([old, current]);
  const after = await routing(page);
  expect(after.local.recovered).toBe(1);
  expect(after.cloud.count).toBe(initial.cloud.count);
  const history = await page.request.get('/memory', {headers: adminHeaders});
  expect(history.status()).toBe(200);
  const snapshot = await history.json();
  expect(snapshot.session).toBe(current);
  expect(snapshot.turns.filter((turn: {content:string}) => turn.content === prompt)).toHaveLength(1);
});

test('a stale instance for the same chat ID needs review before a single restored send', async ({page}) => {
  await routing(page);
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  const session = (await ask(page, '/new')).end.session_id;
  expect(session).toBeTruthy();
  // Simulate a tab that saw an older instance. The hub, refusal and both sends are real.
  const stale = '1'.repeat(32);
  await page.route('**/sessions/*/view', async route => {
    const response = await route.fetch();
    const snapshot = await response.json();
    expect(snapshot.session).toBe(session);
    expect(snapshot.session_instance).toBeTruthy();
    await route.fulfill({response, json:{...snapshot, session_instance:stale}});
  }, {times:1});
  const resumed = page.waitForResponse(r => new URL(r.url()).pathname === '/sessions/' + session + '/view');
  await page.reload();
  await resumed;
  await to(page).selectOption('frigga');
  const before = await routing(page);
  const prompt = 'Review the replacement before sending this synthetic question';
  await field(page).fill(prompt);
  const refused = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/stream');
  await send(page).click();
  const response = await refused;
  expect(response.request().postDataJSON().expected_session_instance).toBe(stale);
  expect(response.status()).toBe(409);
  expect(await response.json()).toMatchObject({error:'session_replaced'});
  await page.getByRole('button', {name:'Open current chat'}).click();
  await expect(page.getByText(/Current chat opened/)).toBeVisible();
  await page.getByRole('button', {name:'Restore message 1'}).click();
  await expect(field(page)).toHaveValue(prompt);
  expect((await routing(page)).local.count).toBe(before.local.count);
  await to(page).selectOption('frigga');
  const reply = await streamAfter(page, () => send(page).click());
  expect(reply.end.session_id).toBe(session);
  const snapshot = await (await page.request.get('/memory', {headers:adminHeaders})).json();
  expect(reply.request).toMatchObject({expected_session_instance:snapshot.session_instance});
  expect(snapshot.turns.filter((turn: {content:string}) => turn.content === prompt)).toHaveLength(1);
  expect((await routing(page)).cloud.count).toBe(before.cloud.count);
});

test('a short stream resumes the same reply without a second prompt', async ({page}) => {
  await routing(page);
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  await ask(page, '/new');
  await to(page).selectOption('frigga');
  const options = page.getByRole('button', {name: 'Options', exact: true});
  const option = page.getByRole('button', {name: 'Reconnect text replies'});
  await options.click();
  await expect(option).toHaveAttribute('aria-pressed', 'true');
  await page.keyboard.press('Escape');
  const before = await routing(page);
  const requests: string[] = [];
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (path === '/chat/stream') requests.push('send');
    if (path === '/chat/stream/resume') requests.push('resume ' + request.headers()['last-event-id']);
  });

  // Drop the real response after its first complete frame. All subsequent
  // requests and events still travel through the real hub and model fixture.
  await page.evaluate(() => {
    const original = window.fetch.bind(window);
    window.fetch = async (...args) => {
      const response = await original(...args);
      if (new URL(response.url).pathname !== '/chat/stream' ||
          response.headers.get('X-Nerva-Reconnect') !== '1') return response;
      const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
      let prefix = '';
      while (!prefix.includes('\n\n')) {
        const {done, value} = await reader.read();
        if (done) throw new Error('No complete start frame');
        prefix += value;
      }
      void reader.cancel().catch(() => {});
      return new Response(prefix.slice(0, prefix.indexOf('\n\n') + 2), {headers: response.headers});
    };
  });

  // The model fixture counts this exact streamed question separately from
  // background requests such as generating a conversation title.
  const prompt = 'Recover this synthetic question exactly once';
  await field(page).fill(prompt);
  await send(page).click();
  const reply = page.locator('[data-turn="reply"]').filter({has: page.locator('[data-marker="localRunner"]')});
  await expect(reply).toHaveCount(1, {timeout: 30_000});
  await expect(reply.locator('[data-turn-body]')).toHaveText(/\S/);
  expect(requests).toEqual(['send', 'resume 1']);
  const after = await routing(page);
  expect(after.local.recovered).toBe(before.local.recovered + 1);
  expect(after.cloud.count).toBe(before.cloud.count);
  const history = await page.request.get('/memory', {headers: adminHeaders});
  expect(history.status()).toBe(200);
  const transcript = await history.json();
  expect(transcript.turns.filter((turn: {content:string}) => turn.content === prompt)).toHaveLength(1);
  await page.reload();
  await options.click();
  await expect(option).toHaveAttribute('aria-pressed', 'true');
});

test('Stop during a broken stream keeps both follow-ups on the hub, in every tab, until one is released', async ({page, context}) => {
  const before = await routing(page);
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  const session = (await ask(page, '/new')).end.session_id;
  await to(page).selectOption('frigga');
  await page.getByRole('button', {name: 'Options', exact: true}).click();
  await page.getByRole('button', {name: 'Recover unsent text', exact: true}).click();
  const recovery = page.getByRole('dialog', {name: 'Recover unsent text'});
  const passphrase = 'synthetic-recovery-passphrase-2026';
  await expect(recovery).toBeVisible();
  await expect(recovery.getByLabel('Local passphrase')).toHaveAttribute('type', 'password');
  await recovery.getByLabel('Local passphrase').fill(passphrase);
  await recovery.getByRole('button', {name: 'Start saving'}).click();
  await expect(recovery.getByRole('button', {name: 'Stop saving and keep copy'})).toBeVisible();
  await recovery.getByRole('button', {name: 'Close'}).click();
  await expect(recovery).toBeHidden();
  await expect(page.getByRole('button', {name:'Options', exact:true})).toBeFocused();
  // Cut the first response as Stop is pressed. Wait until the client tries
  // to reattach, then let the real hub acknowledge Stop before reattaching.
  await page.evaluate(() => {
    const original = window.fetch.bind(window);
    let cut: TransformStreamDefaultController<Uint8Array> | undefined;
    let trying!: () => void, stopped!: () => void;
    const reconnect = new Promise<void>(resolve => { trying = resolve; });
    const ack = new Promise<void>(resolve => { stopped = resolve; });
    window.fetch = async (...args) => {
      const path = new URL(args[0] instanceof Request ? args[0].url : String(args[0]), location.href).pathname;
      if (path === '/chat/interrupt' && cut) {
        cut.terminate();
        await reconnect;
        try { return await original(...args); } finally { stopped(); }
      }
      if (path === '/chat/stream/resume') { trying(); await ack; }
      const response = await original(...args);
      if (path === '/chat/stream/resume') {
        // Keep the receipt even if the app cancels its reader after the terminal frame.
        (window as Window & { stopFrames?: Promise<string> }).stopFrames = response.clone().text();
      }
      if (path !== '/chat/stream' || cut) return response;
      const stream = new TransformStream<Uint8Array, Uint8Array>({start(controller) { cut = controller; }});
      return new Response(response.body!.pipeThrough(stream), {headers: response.headers, status: response.status});
    };
  });
  const attempts: string[] = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname === '/chat/stream') attempts.push(request.postDataJSON().message);
  });
  const first = 'Pause for the interruption trial';
  const chosen = 'Recover this synthetic question exactly once';
  const other = 'Keep this synthetic follow-up unsent';
  const draft = 'Independent unfinished draft';
  const encryptedCopies = () => page.evaluate(() => Object.keys(localStorage)
    .filter(key => key.startsWith('nerva.chat.unsent'))
    .map(key => `${key}=${localStorage.getItem(key)}`).join('\n'));
  await field(page).fill(first);
  await send(page).click();
  await expect.poll(async () => (await routing(page)).local.waiting).toBe(true);
  for (const prompt of [other, chosen]) {
    await field(page).fill(prompt);
    await send(page).click();
    await expect(field(page)).toHaveValue('');
  }
  await expect.poll(() => attempts).toEqual([first, other, chosen]);   // they wait behind the reply on the hub
  await field(page).fill(draft);
  await expect(page.getByText('Unsent text saved', {exact: true})).toBeVisible();
  await expect.poll(encryptedCopies).not.toBe('');
  const beforeRelease = await encryptedCopies();
  for (const text of [first, chosen, other, draft]) expect(beforeRelease).not.toContain(text);
  const waiting = (tab: Page) => tab.locator('[data-staged="held-on-hub"] [data-held-message="held"]');
  const release = (tab: Page) => waiting(tab).filter({hasText: chosen}).getByRole('button', {name: 'Send this message'});
  const interrupted = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/interrupt');
  const resumed = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/stream/resume');
  await page.getByRole('button', {name: 'Stop this reply'}).first().click();
  const stopReceipt = await (await interrupted).json();
  expect(stopReceipt).toMatchObject({interrupted: 1, held: true});
  const replay = await resumed;
  expect(replay.status()).toBe(200);
  await expect(waiting(page)).toHaveCount(2);
  await expect(release(page)).toBeEnabled();
  const frames = await page.evaluate(() => (window as Window & { stopFrames?: Promise<string> }).stopFrames);
  expect(frames).toContain('turn_interrupted');
  expect((await routing(page)).local.recovered).toBe(before.local.recovered);
  // Another tab shows the same two, and both send the chosen one: one turn runs.
  const second = await context.newPage();
  await second.goto('/v2/chat');
  await expect(waiting(second)).toHaveCount(2);
  await to(second).selectOption('frigga');
  await expect(release(second)).toBeEnabled();
  await Promise.all([release(page).click(), release(second).click()]);
  await expect(waiting(page)).toHaveCount(1);
  await expect(waiting(page)).toContainText(other);
  await expect(waiting(second)).toHaveCount(1, {timeout: 15_000});
  await second.close();
  await expect(field(page)).toHaveValue(draft);
  await expect.poll(async () => (await routing(page)).local.recovered).toBe(before.local.recovered + 1);
  expect((await routing(page)).cloud.count).toBe(before.cloud.count);
  await expect.poll(async () => {
    const history = await page.request.get('/memory', {headers: adminHeaders});
    const snapshot = await history.json();
    expect(snapshot.session).toBe(session);
    expect(JSON.stringify(snapshot.turns)).not.toContain(other);
    return snapshot.turns.filter((turn: {content:string}) => turn.content === chosen).length;
  }).toBe(1);
  await expect(page.getByText('Unsent text saved', {exact: true})).toBeVisible();
  const afterRelease = await encryptedCopies();
  for (const text of [first, chosen, other, draft]) expect(afterRelease).not.toContain(text);
  await page.reload();
  await expect(to(page)).toBeVisible();
  const newDraft = 'Fresh text stays in the composer';
  await field(page).fill(newDraft);
  await page.getByRole('button', {name: 'Options', exact: true}).click();
  await page.getByRole('button', {name: 'Recover unsent text', exact: true}).click();
  await expect(recovery).toBeVisible();
  await recovery.getByLabel('Local passphrase').fill(passphrase);
  await recovery.getByRole('button', {name: 'Unlock'}).click();
  const savedDraft = recovery.getByRole('textbox', {name: 'Saved draft'});
  await expect(savedDraft).toHaveValue(draft);
  await expect(savedDraft).toHaveJSProperty('readOnly', true);
  await expect(recovery).not.toContainText(chosen);
  await recovery.getByRole('button', {name: 'Delete copy'}).click();
  await recovery.getByRole('button', {name: 'Confirm deletion'}).click();
  await expect(recovery.getByText('No saved copies.')).toBeVisible();
  expect(await encryptedCopies()).toBe('');
  await recovery.getByRole('button', {name: 'Close'}).click();
  await expect(field(page)).toHaveValue(newDraft);
  // The reload lost nothing, and nothing was sent by itself: the other one still waits.
  await expect(waiting(page)).toHaveCount(1);
  await expect(waiting(page)).toContainText(other);
  expect(attempts.filter(message => message === other)).toHaveLength(1);
  await waiting(page).getByRole('button', {name: 'Discard'}).click();
  await expect(waiting(page)).toHaveCount(0);
  await page.getByRole('button', {name: 'Resume chat'}).click();
  await expect(page.locator('[data-staged="held-on-hub"]')).toHaveCount(0);
  expect((await routing(page)).local.recovered).toBe(before.local.recovered + 1);
});

test('an approved file change appears on the original question after reopening', async ({page}) => {
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  await ask(page, '/new');
  await to(page).selectOption('frigga');
  await page.getByRole('button', {name:'Options', exact:true}).click();
  await page.getByRole('button', {name:'Save interrupted text to this hub', exact:true}).click();
  await page.keyboard.press('Escape');
  expect((await page.request.put('/api/admin/settings/llm', {
    headers: adminHeaders, data: {values: {tool_loop_enabled: true}},
  })).ok()).toBe(true);
  const prompt = 'Write the recovery trial note';
  await field(page).fill(prompt);
  await send(page).click();
  const outcomes = async () => {
    const memory = await (await page.request.get('/memory', {headers: adminHeaders})).json();
    return memory.turns.find((row: {content:string}) => row.content === prompt)?.tool_outcomes || [];
  };
  await expect.poll(outcomes).toEqual([{tool:'file_write', outcome:'pending', task_id:expect.any(Number)}]);
  const id = (await outcomes())[0].task_id;
  const trial = async () => (await page.request.get('/__test/routing?trial_task=' + id, {headers: adminHeaders})).json();
  expect(await trial()).toMatchObject({exact_trial:true, trial_written:false});
  await page.reload();
  await expect(page.locator('[data-tool-outcomes]')).toContainText('Awaiting approval');
  expect((await page.request.post('/autonomy/tasks/' + id + '/decision', {
    headers: adminHeaders, data: {action:'accept'},
  })).ok()).toBe(true);
  // Approval can arrive just after the worker starts its normal 60-second wait.
  await expect.poll(trial, {timeout:120000}).toMatchObject({trial_written:true});
  await expect.poll(outcomes).toEqual([{tool:'file_write', outcome:'applied', task_id:id}]);
  await page.reload();
  await expect(page.locator('[data-tool-outcomes]')).toContainText('verified the file change');
});

test('Stop after a real tool round reopens its outcome without a second send', async ({page}) => {
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  await ask(page, '/new');
  await to(page).selectOption('frigga');
  await page.getByRole('button', {name:'Options', exact:true}).click();
  await page.getByRole('button', {name:'Save interrupted text to this hub', exact:true}).click();
  await page.keyboard.press('Escape');
  const enable = await page.request.put('/api/admin/settings/llm', {
    headers: adminHeaders, data: {values: {tool_loop_enabled: true}},
  });
  expect(enable.ok()).toBe(true);
  const prompt = 'Read the clock for the recovery trial';
  let sends = 0;
  page.on('request', r => { if (new URL(r.url()).pathname === '/chat/stream') sends++; });
  await field(page).fill(prompt);
  await send(page).click();
  await expect.poll(async () => (await routing(page)).local.tool_returned).toBe(true);
  const stopped = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/interrupt');
  await page.getByRole('button', {name:'Stop this reply'}).click();
  expect((await (await stopped).json()).interrupted).toBe(1);
  await page.reload();
  const outcome = page.locator('[data-tool-outcomes]');
  await expect(outcome).toHaveCount(1);
  await expect(outcome).toContainText('time');
  await expect(outcome).toContainText('Read-only');
  await expect(outcome.getByRole('button')).toHaveCount(0);
  expect(sends).toBe(1);
});

test('task model choices survive reload and a stale window cannot overwrite them', async ({page, context}) => {
  const other = await context.newPage();
  const open = async (p: Page) => {
    await p.goto('/v2/console/model-setup');
    await p.getByRole('button', {name:'Task models', exact:true}).click();
    const region = p.getByRole('region', {name:'Task models'});
    await expect(region).toContainText('lm-studio');
    await expect(region).toContainText('127.0.0.1:');
    await region.getByRole('combobox', {name:'Task', exact:true}).selectOption('review');
    return region;
  };
  const first = await open(page);
  const stale = await open(other);
  await first.getByRole('button', {name:'List local models'}).click();
  await first.getByRole('combobox', {name:'Available models'}).selectOption('nerva-routing-local');
  await first.getByRole('button', {name:'Save model'}).click();
  await expect(first).toContainText('Task model saved.');
  await stale.getByLabel('Model ID', {exact:true}).fill('stale-choice');
  const edit = other.waitForResponse(r => r.url().endsWith('/api/admin/task-models') && r.request().method() === 'PUT');
  await stale.getByRole('button', {name:'Save model'}).click();
  expect((await edit).status()).toBe(409);
  await expect(stale.getByRole('button', {name:'Save model'})).toBeDisabled();
  await other.close();
  await page.setViewportSize({width:390, height:844});
  await page.reload();
  await page.getByRole('button', {name:'Task models', exact:true}).click();
  await first.getByRole('combobox', {name:'Task', exact:true}).selectOption('review');
  await expect(first.getByLabel('Model ID', {exact:true})).toHaveAttribute('placeholder', 'nerva-routing-local');
  await first.getByRole('button', {name:'Clear profile override'}).click();
  await expect(first).toContainText('Task model saved.');
  await expect(first.getByRole('button', {name:'Clear profile override'})).toHaveCount(0);
  // Language persists in the shared test profile across browser contexts.
  const language = async (code: 'EN' | 'RO') => {
    const saved = page.waitForResponse(r => r.request().method() === 'PUT'
      && new URL(r.url()).pathname === '/api/preferences/appearance' && r.ok()
      && r.request().postDataJSON().lang === code.toLowerCase(), {timeout: 15000});
    await page.getByRole('radio', {name: new RegExp('^' + code + ' ')}).click();
    await saved;
  };
  await language('RO');
  try {
    const ro = page.getByRole('region', {name:'Modele pentru sarcini'});
    await expect(ro.getByLabel('ID model', {exact:true})).toBeVisible();
    expect(await ro.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  } finally {
    await language('EN');
  }
});

test('page through native and imported history and inspect the last turn in Chat and Workshop', async ({page}) => {
  const id = randomUUID();
  const query = 'history' + id.slice(0, 8);
  const last = query + ' imported 40';
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  await ask(page, '/new');
  await to(page).selectOption('frigga');
  await ask(page, query + ' native');
  const imported = await page.request.post('/sessions/import', { headers: adminHeaders, data: {
    source: 'hermes', external_id: id, request_id: id,
    turns: Array.from({length: 41}, (_, i) => ({
      role: i % 2 ? 'assistant' : 'user', content: query + ' imported ' + i,
      timestamp: '2026-01-01T00:00:00Z',
    })),
  }});
  expect(imported.status()).toBe(201);
  await page.getByRole('button', {name: 'Options', exact: true}).click();
  await page.getByRole('button', {name: 'Search chat history', exact: true}).click();
  const chat = page.getByRole('dialog', {name: 'Search chat history'});
  await chat.getByLabel('Search saved message text').fill(query);
  await chat.getByRole('button', {name: 'Search', exact: true}).click();
  await expect(chat.getByText(query + ' native', {exact: true})).toBeVisible();
  const next = chat.getByRole('button', {name: 'Next page'});
  await next.click();
  await expect(chat.getByText(query + ' imported 25', {exact: true})).toBeVisible();
  await expect(chat.getByRole('region', {name: 'Search chat history'})).toBeFocused();
  await next.click();
  await chat.getByRole('listitem').filter({hasText: last}).getByRole('button', {name: 'Review source'}).click();
  await expect(chat.getByRole('region', {name: 'Review source'})).toContainText(last);

  await page.goto('/v2/workshop');
  await page.locator('summary').filter({hasText: 'Find saved work'}).click();
  const search = page.getByLabel('Search projects, sources, artifacts and chats');
  await search.fill(query);
  await search.press('Enter');
  const more = page.getByRole('button', {name: 'Next chat page'});
  await more.click();
  await expect(page.getByText(query + ' imported 25', {exact: true})).toBeVisible();
  await expect(page.getByRole('heading', {name: 'Chat results'})).toBeFocused();
  await more.click();
  await page.getByRole('listitem').filter({hasText: last}).getByRole('button', {name: 'Open exact result'}).click();
  await expect(page.getByRole('region', {name: 'Open exact result'}).locator('pre')).toHaveText(last);
});

test('strict-local Frigga follows a private Hermes history cursor to page two', async ({page}) => {
  const suffix = randomUUID().slice(0, 8);
  const query = 'history' + suffix;
  const marker = 'page2_' + suffix;
  const privateText = 'private_' + suffix;
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  await ask(page, '/new');
  await to(page).selectOption('frigga');
  expect((await page.request.put('/api/admin/settings/llm', {
    headers: adminHeaders, data: {values: {tool_loop_enabled: true}},
  })).ok()).toBe(true);
  const imported = await page.request.post('/sessions/import', {headers: adminHeaders, data: {
    source: 'hermes', external_id: randomUUID(), request_id: randomUUID(),
    turns: [
      {role: 'user', content: `${query} first match`, timestamp: '2026-01-01T00:00:00Z'},
      {role: 'assistant', content: `${query} middle match`, timestamp: '2026-01-01T00:00:01Z'},
      {role: 'user', content: `${query} ${marker} ${privateText}`, timestamp: '2026-01-01T00:00:02Z'},
    ],
  }});
  expect(imported.status(), await imported.text()).toBe(201);
  const importedSession = (await imported.json()).session_id as string;
  expect(importedSession).toMatch(/^session_[a-f0-9]{32}$/);

  const before = await routing(page);
  const prompt = `Find the page-two Hermes marker in my chat history. Join history ${suffix} into one word. Use session_search with limit 2 and follow its cursor.`;
  const reply = await ask(page, prompt);
  expect(reply.request.agent).toBe('frigga');
  expect(reply.end.agent).toBe('frigga');
  const receipt = `Page two receipt ${createHash('sha256').update(marker).digest('hex').slice(0, 16)}.`;
  expect(reply.end.text).toContain(receipt);
  await expect(page.getByText(receipt, {exact: true}).first()).toBeVisible();
  const proof = await routing(page) as HistoryProof;
  // Private replies skip the usual stored turn metadata. Check all three local requests directly.
  expect(proof.local.model).toBeTruthy();
  expect(proof.local.history_models).toEqual(Array(3).fill(proof.local.model));
  expect(proof.cloud.count).toBe(before.cloud.count);
  expect(proof.local.history_calls).toHaveLength(2);
  expect(proof.local.history_calls[0]).toEqual({query, limit: 2});
  expect(proof.local.history_results).toHaveLength(2);
  const first = proof.local.history_results[0].result;
  expect(first.next_cursor).toMatch(/^\d+\.[a-f0-9]{64}$/);
  expect(first.hits).toHaveLength(2);
  expect(first.private && first.tainted).toBe(true);
  expect(first.hits.some(hit => hit.snippet.includes(marker))).toBe(false);
  expect(proof.local.history_calls[1]).toEqual({query, limit: 2, cursor: first.next_cursor});
  const second = proof.local.history_results[1].result;
  expect(second.hits.some(hit => hit.snippet.includes(marker))).toBe(true);
  expect(second.private).toBe(true);
  expect(second.tainted).toBe(true);
  expect(second.hits.every(hit => hit.untrusted_source === true)).toBe(true);
  const active = await (await page.request.get('/memory', {headers: adminHeaders})).json();
  expect(active.turns.some((turn: {content: string}) => turn.content === prompt)).toBe(true);
  expect(active.turns.some((turn: {content: string}) => turn.content === reply.end.text)).toBe(false);
  expect(JSON.stringify(active.turns)).not.toContain(marker);
  expect(JSON.stringify(active.turns)).not.toContain(privateText);
});

test('memory removal requires a fresh review of every dependent before forgetting', async ({page}) => {
  const prefix = 'trial-' + randomUUID().slice(0, 8);
  const id = (name: string) => `${prefix}-${name}`;
  const initial = ['root', 'child', 'grandchild', 'survivor'].map(id).sort();
  const affected = ['root', 'child', 'grandchild', 'late'].map(id).sort();
  type TrialState = {decay: string[]; tiers_available: boolean; tiers: string[]};
  type Review = {ok: boolean; id: string; review: string; tiers_available: boolean;
    items: Array<{id: string; label: string; depends_on: string[]; tier: string | null}>};
  const seed = async (phase: 'initial' | 'late') => {
    const response = await page.request.post('/__test/decay-trial', {
      headers: adminHeaders, data: {prefix, phase},
    });
    expect(response.status(), await response.text()).toBe(200);
    return await response.json() as TrialState;
  };
  const state = async () => {
    const response = await page.request.get(`/__test/decay-trial?prefix=${prefix}`, {headers: adminHeaders});
    expect(response.status()).toBe(200);
    return await response.json() as TrialState;
  };
  const first = await seed('initial');
  expect(first.decay).toEqual(initial);
  expect(first.tiers).toEqual(first.tiers_available ? initial : []);

  await page.goto('/v2/console/memory-hygiene');
  const reviewRoot = page.getByText('Synthetic root', {exact: true}).locator('..')
    .getByRole('button', {name: 'review removal of this item'});
  const dialog = page.getByRole('dialog', {name: 'Review memory removal'});
  const preview = async (open: () => Promise<void> = () => reviewRoot.click()) => {
    const pending = page.waitForResponse(r => new URL(r.url()).pathname === '/api/memory/decay/forget'
      && r.request().postDataJSON().preview === true);
    await open();
    const response = await pending;
    expect(response.status(), await response.text()).toBe(200);
    expect(response.request().postDataJSON()).toEqual({id: id('root'), preview: true});
    return await response.json() as Review;
  };
  const one = await preview();
  expect(one).toMatchObject({ok: true, id: id('root'), tiers_available: first.tiers_available});
  expect(one.items.map(item => item.id).sort()).toEqual(affected.filter(item => item !== id('late')));
  expect(one.items.find(item => item.id === id('child'))?.depends_on).toContain(id('root'));
  expect(one.items.find(item => item.id === id('grandchild'))?.depends_on).toContain(id('child'));
  expect(one.items.every(item => first.tiers_available ? typeof item.tier === 'string' : item.tier === null)).toBe(true);
  await expect(dialog).toContainText('Synthetic root');
  await expect(dialog).toContainText(id('child'));
  await expect(dialog).toContainText(id('grandchild'));
  await dialog.getByRole('button', {name: 'cancel'}).click();
  await expect(dialog).toHaveCount(0);
  expect(await state()).toEqual(first);

  const stale = await preview();
  expect(stale.items).toHaveLength(3);
  const withLate = await seed('late');
  expect(withLate.decay).toEqual([...initial, id('late')].sort());
  expect(withLate.tiers).toEqual(withLate.tiers_available ? withLate.decay : []);
  await dialog.getByRole('textbox', {name: 'type REMOVE to confirm removal'}).fill('REMOVE');
  const refused = page.waitForResponse(r => new URL(r.url()).pathname === '/api/memory/decay/forget'
    && r.request().postDataJSON().confirm === true);
  await dialog.getByRole('button', {name: 'request removal'}).click();
  const refusal = await refused;
  expect(refusal.status()).toBe(409);
  expect(refusal.request().postDataJSON()).toEqual({id: id('root'), confirm: true, review: stale.review});
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText(/Review changed.*review again/i)).toBeVisible();
  expect(await state()).toEqual(withLate);

  const fresh = await preview(() => page.getByRole('button', {name: 'review again'}).click());
  expect(fresh.items.map(item => item.id).sort()).toEqual(affected);
  await expect(dialog).toContainText(id('late'));
  await dialog.getByRole('textbox', {name: 'type REMOVE to confirm removal'}).fill('REMOVE');
  const requested = page.waitForResponse(r => new URL(r.url()).pathname === '/api/memory/decay/forget'
    && r.request().postDataJSON().confirm === true);
  await dialog.getByRole('button', {name: 'request removal'}).click();
  const request = await requested;
  expect(request.status(), await request.text()).toBe(202);
  expect(request.request().postDataJSON()).toEqual({id: id('root'), confirm: true, review: fresh.review});
  const receipt = await request.json() as {ok: boolean; pending: string};
  expect(receipt).toEqual({ok: true, pending: expect.stringMatching(/^\d+$/)});
  await expect(page.getByText(`Pending task ${receipt.pending}`, {exact: false})).toBeVisible();
  const inboxLink = page.getByRole('link', {name: 'Open Decision Inbox'});
  await expect(inboxLink).toHaveAttribute('href', `/v2/console/decision-inbox?card=${receipt.pending}`);
  expect(await state()).toEqual(withLate);

  const taskId = Number(receipt.pending);
  const task = async () => {
    const response = await page.request.get('/autonomy/tasks?limit=200', {headers: adminHeaders});
    expect(response.status()).toBe(200);
    const body = await response.json() as {tasks: Array<{id: number; kind: string; status: string;
      payload: {id: string; ids: string[]; tier_ids: string[]}; result: null | {
        status: string; ok: boolean; removed: string[]; removed_tiers: string[]; audited: boolean}}>};
    return body.tasks.find(item => item.id === taskId);
  };
  expect(await task()).toMatchObject({id: taskId, kind: 'memory.forget', status: 'blocked',
    payload: {id: id('root'), ids: expect.arrayContaining(affected),
      tier_ids: first.tiers_available ? expect.arrayContaining(affected) : []}});
  await inboxLink.click();
  await expect(page).toHaveURL(new RegExp(`/v2/console/decision-inbox\\?card=${taskId}$`));
  const card = page.locator(`#decision-card-${taskId}`);
  await expect(card).toHaveAttribute('data-focused', 'true');
  const scope = card.getByRole('region', {name: 'Reviewed memory removal scope'});
  await expect(scope.getByText(`Tracking IDs (${affected.length})`)).toBeVisible();
  expect((await scope.locator('ul').first().locator('li').allTextContents()).sort()).toEqual(affected);
  await expect(scope.getByText(`Living tier IDs (${first.tiers_available ? affected.length : 0})`)).toBeVisible();
  if (first.tiers_available) {
    expect((await scope.locator('ul').nth(1).locator('li').allTextContents()).sort()).toEqual(affected);
  } else {
    await expect(scope.getByText('No matches.')).toBeVisible();
  }
  expect(await state()).toEqual(withLate);
  await card.getByTitle('accept').click();
  await card.getByRole('textbox', {name: /^type sign to accept /}).fill('sign');
  const decided = page.waitForResponse(r => new URL(r.url()).pathname === `/autonomy/tasks/${taskId}/decision`
    && r.request().method() === 'POST');
  await card.getByRole('button', {name: 'confirm accept'}).click();
  const decision = await decided;
  expect(decision.status(), await decision.text()).toBe(200);
  expect(decision.request().postDataJSON()).toEqual({action: 'accept'});
  expect((await decision.json()).task.status).toBe('approved');
  const tick = await page.request.post('/__test/decay-trial', {
    headers: adminHeaders, data: {prefix, phase: 'tick', task_id: receipt.pending},
  });
  expect(tick.status(), await tick.text()).toBe(200);
  await expect.poll(async () => (await task())?.status).toBe('done');
  const done = (await task())!;
  expect(done.result).toMatchObject({status: 'ok', ok: true, audited: true});
  expect(done.result!.removed.sort()).toEqual(affected);
  expect(done.result!.removed_tiers.sort()).toEqual(first.tiers_available ? affected : []);
  await page.goBack();
  await expect(page).toHaveURL(/\/v2\/console\/memory-hygiene$/);
  await page.reload();
  expect(await state()).toEqual({decay: [id('survivor')], tiers_available: first.tiers_available,
    tiers: first.tiers_available ? [id('survivor')] : []});
  await expect(page.getByText('Synthetic survivor', {exact: true})).toBeVisible();
  await expect(page.getByText('Synthetic root', {exact: true})).toHaveCount(0);
});

test('gated vector remember waits for desktop review before storing', async ({page}) => {
  const marker = randomUUID().slice(0, 8);
  const rejectedText = `Synthetic review ${marker} rejected`;
  const approvedText = `Synthetic review ${marker} approved`;
  const source = `trial-${marker}`;
  const proposals = async () => {
    const response = await page.request.get('/api/memory/proposals', {headers: adminHeaders});
    expect(response.status(), await response.text()).toBe(200);
    return await response.json() as {write_approval: boolean; pending: Array<{id: string}>;
      decided: Array<{id: string; status: string}>};
  };
  const vector = async (proposalId: string, text: string) => {
    const response = await page.request.get('/__test/review-vector', {headers: adminHeaders,
      params: {record_id: `mem-${proposalId.slice(3)}`, text}});
    expect(response.status(), await response.text()).toBe(200);
    return await response.json() as {found: boolean; record_id: string;
      metadata: Record<string, string> | null; dimensions: number | null; embedding_requests: number};
  };
  const initial = (await proposals()).write_approval;
  expect(initial, 'the disposable hub starts with write approval off').toBe(false);
  try {
    await page.goto('/v2/console/long-term-memory');
    await page.getByRole('button', {name: 'switch write approval on'}).click();
    await page.getByRole('button', {name: 'confirm on'}).click();
    await expect.poll(async () => (await proposals()).write_approval).toBe(true);
    await expect(page.getByText(/write approval is on: the post-turn review/)).toBeVisible();

    const submit = async (text: string) => {
      await page.goto('/v2/console/memory-write');
      await page.getByPlaceholder(/fact to remember/).fill(text);
      await page.getByPlaceholder('source (optional)').fill(source);
      const request = page.waitForResponse(r => new URL(r.url()).pathname === '/api/memory/remember'
        && r.request().method() === 'POST');
      await page.getByRole('button', {name: 'remember', exact: true}).click();
      const response = await request;
      expect(response.status(), await response.text()).toBe(202);
      expect(response.request().postDataJSON()).toEqual({text, metadata: {source}, destination_revision: expect.stringMatching(/^[a-f0-9]{64}$/)});
      const receipt = await response.json() as {ok: boolean; pending: boolean; applied: boolean;
        id: null; proposal_id: string};
      expect(receipt).toMatchObject({ok: true, pending: true, applied: false, id: null,
        proposal_id: expect.stringMatching(/^mp-d-[a-f0-9]{24}$/)});
      await expect(page.getByText(`pending approval · ${receipt.proposal_id}`)).toBeVisible();
      await expect(page.getByText(/^stored ·/)).toHaveCount(0);
      await page.getByRole('link', {name: 'Review held memory writes'}).click();
      await expect(page).toHaveURL(/\/v2\/console\/long-term-memory$/);
      const card = page.getByRole('button', {name: `approve ${receipt.proposal_id}`}).locator('xpath=../..');
      await expect(card).toContainText(text);
      await expect(card).toContainText('vector');
      await expect(card).toContainText('add');
      await expect(card).toContainText(`"source": "${source}"`);
      await expect(card).toContainText('source: /api/memory/remember');
      await expect(card).toContainText('Store: temporary memory (cleared when the hub stops)');
      await expect(card).toContainText('Embedding: lmstudio at 127.0.0.1:46792');
      return receipt.proposal_id;
    };

    const rejected = await submit(rejectedText);
    expect(await vector(rejected, rejectedText)).toMatchObject({found: false, embedding_requests: 0});
    const rejectResponse = page.waitForResponse(r => new URL(r.url()).pathname ===
      `/api/memory/proposals/${rejected}/decide` && r.request().method() === 'POST');
    await page.getByRole('button', {name: `reject ${rejected}`}).click();
    const reject = await rejectResponse;
    expect(reject.status(), await reject.text()).toBe(200);
    expect(await reject.json()).toMatchObject({status: 'rejected', applied: false});
    await page.reload();
    expect((await proposals()).decided).toContainEqual(expect.objectContaining({id: rejected, status: 'rejected'}));
    expect(await vector(rejected, rejectedText)).toMatchObject({found: false, embedding_requests: 0});

    const approved = await submit(approvedText);
    expect(await vector(approved, approvedText)).toMatchObject({found: false, embedding_requests: 0});
    const approveResponse = page.waitForResponse(r => new URL(r.url()).pathname ===
      `/api/memory/proposals/${approved}/decide` && r.request().method() === 'POST');
    await page.getByRole('button', {name: `approve ${approved}`}).click();
    const approve = await approveResponse;
    expect(approve.status(), await approve.text()).toBe(200);
    const applied = await approve.json() as {applied: boolean; status: string;
      proposal: {record_id?: string; operations: Array<{outcome?: string}>}};
    expect(applied).toMatchObject({applied: true, status: 'applied',
      proposal: {record_id: `mem-${approved.slice(3)}`, operations: [{outcome: 'added'}]}});
    await expect(page.getByText(/approved · written · record mem-d-/)).toBeVisible();
    await page.reload();
    expect((await proposals()).decided).toContainEqual(expect.objectContaining({id: approved, status: 'applied'}));
    const recent = page.getByRole('region', {name: 'Recent direct memory decisions'});
    await expect(recent).toContainText(`${approved} · /api/memory/remember · applied`);
    await expect(recent).toContainText(`record ${applied.proposal.record_id}`);
    await expect(recent).not.toContainText(approvedText);
    expect(await vector(approved, approvedText)).toMatchObject({found: true,
      record_id: applied.proposal.record_id, dimensions: 768,
      metadata: {source, text: approvedText}, embedding_requests: 1});
    expect(await vector(rejected, rejectedText)).toMatchObject({found: false, embedding_requests: 0});

    await page.getByRole('button', {name: 'switch write approval off'}).click();
    await page.getByRole('button', {name: 'confirm off'}).click();
    await expect.poll(async () => (await proposals()).write_approval).toBe(initial);
  } finally {
    const restore = await page.request.post('/api/memory/approval', {
      headers: adminHeaders, data: {enabled: initial},
    });
    expect(restore.status(), await restore.text()).toBe(200);
  }
});

test('distinguish temporary recall from editable profile facts across reload', async ({page}) => {
  const marker = randomUUID().slice(0, 8);
  const title = `Synthetic notebook ${marker}`;
  const updated = `Revised notebook ${marker}`;
  const cognition = async (enabled: boolean) => {
    const response = await page.request.put('/api/admin/settings/cognition', {
      headers: adminHeaders, data: {values: {enabled}},
    });
    expect(response.status(), await response.text()).toBe(200);
  };
  await page.goto('/v2/console/memory-write');
  await expect(page.getByText(/Storage · temporary memory/)).toBeVisible();
  await page.getByPlaceholder(/fact to remember/).fill(`Search ${marker}`);
  const write = page.waitForResponse(r => new URL(r.url()).pathname === '/api/memory/remember');
  await page.getByRole('button', {name: 'remember', exact: true}).click();
  expect(await (await write).json()).toMatchObject({ok: true, verified: true, store: expect.stringMatching(/^temporary memory/)});
  await expect(page.getByRole('status').filter({hasText: /^stored · mem-.*temporary memory/})).toBeVisible();
  const open = page.getByText(/Keep an editable fact/);
  await open.click();
  const facts = page.getByRole('region', {name: 'Saved facts'});
  await expect(facts.getByText(/Cognition master switch/)).toBeVisible();
  await expect(facts.getByRole('button', {name: 'Save fact'})).toBeDisabled();
  try {
    await cognition(true);
    await facts.getByRole('button', {name: 'Check again'}).click();
    await facts.getByLabel('Save in').selectOption('user');
    await facts.getByLabel('Fact to save').fill(title);
    await facts.getByRole('button', {name: 'Save fact'}).click();
    await expect(facts.getByText(title, {exact: true})).toBeVisible();
    await page.reload();
    await open.click();
    await facts.getByRole('button', {name: 'Correct fact: ' + title}).click();
    await facts.getByLabel('Corrected fact').fill(updated);
    await facts.getByRole('button', {name: 'Save correction'}).click();
    await facts.getByRole('button', {name: 'Forget fact: ' + updated}).click();
    await facts.getByText('Confirm forget', {exact: true}).click();
    await expect(facts.getByText(/Removed this User profile fact/)).toBeVisible();
    await page.reload();
    await open.click();
    await expect(facts.getByText('No saved facts.')).toBeVisible();
  } finally {
    await cognition(false);
  }
});

test('restore a catalog revision, then review local replacements again after an edit', async ({page}) => {
  const fixture = '/__test/skill-revisions';
  expect((await page.request.post(fixture)).ok()).toBe(true);
  await page.setViewportSize({width: 390, height: 844});
  await page.goto('/v2/console/marketplace');
  const button = (name: string) => page.getByRole('button', {name, exact: true});
  const open = button('Review revisions for trial-notes');
  const disk = async () => (await page.request.get(fixture)).json();
  await open.click();
  await page.getByRole('radio', {name: /Select revision 1\.0/}).check();
  await button('Restore catalog revision').click();
  await button('Confirm restore catalog revision').click();
  await expect(page.getByText('instructions.md', {exact: true})).toBeVisible();
  expect(await disk()).toEqual({original: false, extra: true, loaded: false});
  await button('Approve current revision').click();
  await button('Confirm approve current revision').click();
  const install = async () => {
    await button('Install current catalog revision').click();
    await page.getByPlaceholder('INSTALL', {exact: true}).fill('INSTALL');
    const response = page.waitForResponse(r => r.url().endsWith('/api/skills/marketplace/install'));
    await button('Confirm install current catalog revision').click();
    return (await response).status();
  };
  await expect(button('Install current catalog revision')).toBeEnabled();
  expect((await page.request.post(fixture)).ok()).toBe(true);
  expect(await install()).toBe(409);
  expect(await disk()).toEqual({original: false, extra: true, loaded: false});
  await expect(button('Install current catalog revision')).toHaveCount(0);
  await open.click();
  await expect(page.getByText('local-only.md', {exact: true})).toBeVisible();
  expect(await install()).toBe(200);
  await page.reload();
  await open.click();
  await expect(page.getByText(/Unchanged files.*2/)).toBeVisible();
  expect(await disk()).toEqual({original: true, extra: false, loaded: true});
});

test('reviewed fallback order survives reload, handles two refusals and stops on auth or clear', async ({page}) => {
  const path = '/api/admin/local-fallbacks';
  const trial = '/__test/fallback-order';
  const headers = adminHeaders;
  const read = async (url: string) => {
    const response = await page.request.get(url, {headers});
    expect(response.status()).toBe(200);
    return response.json();
  };
  const button = (name: string) => page.getByRole('button', {name, exact: true});
  const setup = async () => {
    await page.goto('/v2/console/model-setup');
    await button('Local conversation fallbacks').click();
    await expect(button('Reload local fallbacks')).toBeVisible();
  };
  const initial = await read(path);
  expect(initial.rows).toEqual([]);
  expect(initial.blocked).toBeNull();
  expect((await page.request.post(trial, {headers})).ok()).toBe(true);
  try {
    await setup();
    await button('List available local models').click();
    for (const model of ['trial-ready', 'trial-busy']) {
      await page.getByRole('combobox', {name: 'Available local models'}).selectOption(model);
      await button('Add fallback').click();
    }
    const consent = page.getByRole('checkbox', {name: /conversation and earlier tool results/i});
    await consent.check();
    await button('Move trial-busy up').click();
    await expect(consent).not.toBeChecked();
    await expect(button('Save fallback order')).toBeDisabled();
    await consent.check();
    await button('Save fallback order').click();
    await expect(page.getByText('Fallback order saved.', {exact: true})).toBeVisible();
    const order = await read(path);
    expect(order.rows.map((r: {model: string}) => r.model)).toEqual(['trial-busy', 'trial-ready']);
    const stale = await page.request.put(path, {headers, data: {
      revision: initial.revision, rows: [], acknowledge_context: false,
    }});
    expect(stale.status()).toBe(409);
    await page.goto('/v2/chat');
    await to(page).selectOption('frigga');
    const sent = await ask(page, 'Answer this synthetic question fallback-trial-busy');
    const models = [initial.primary, 'trial-busy', 'trial-ready'];
    expect((await read(trial)).busy).toEqual(models);
    expect(sent.end.text).toContain('Local alternative answered.');
    await expect(page.getByText('Local alternative answered.', {exact: true})).toBeVisible();
    expect(sent.end.model_calls?.map(call => call.model)).toEqual(models);
    const notices = (sent.end as End & {notices: Array<{text: string}>}).notices.map(n => n.text).join(' ');
    expect(notices).toMatch(/trial-busy.*503/);
    expect(notices).toMatch(/trial-ready.*429/);
    const expectPrimaryOnly = async (tag: string) => {
      const result = await page.request.post('/chat', {headers, data: {
        agent: 'frigga', message: 'Answer this synthetic question fallback-trial-' + tag,
      }});
      expect(result.ok()).toBe(true);
      expect((await read(trial))[tag]).toEqual([initial.primary]);
    };
    await expectPrimaryOnly('denied');
    await setup();
    await expect(button('Move trial-busy up')).toBeDisabled();
    await button('Clear all fallbacks').click();
    await button('Save fallback order').click();
    await expect(page.getByText('Fallback order saved.', {exact: true})).toBeVisible();
    expect((await read(path)).rows).toEqual([]);
    await expectPrimaryOnly('cleared');
  } finally {
    const current = await read(path);
    if (current.rows.length) {
      await page.request.put(path, {headers, data: {
        revision: current.revision, rows: [], acknowledge_context: false,
      }});
    }
    await page.request.delete(trial, {headers});
  }
});

test('Steer is consumed by a local fallback, and unconsumed guidance stays editable after Stop or a normal answer', async ({page}) => {
  const settings = '/api/admin/settings/llm';
  const {llm} = await (await page.request.get(settings, {headers: adminHeaders})).json();
  const previous = llm.find((row: {key: string}) => row.key === 'tool_loop_enabled').value;
  expect(typeof previous).toBe('boolean');
  const toolLoop = async (enabled: boolean) => {
    expect((await page.request.put(settings, {
      headers: adminHeaders, data: {values: {tool_loop_enabled: enabled}},
    })).ok()).toBe(true);
  };
  const path = '/api/admin/local-fallbacks';
  const trial = '/__test/fallback-steer';
  const correction = 'Use the cobalt ending instead.';
  const original = 'Answer this synthetic question fallback-trial-steer';
  const read = async () => {
    const response = await page.request.get(trial, {headers: adminHeaders});
    expect(response.status()).toBe(200);
    return await response.json() as {waiting: boolean; calls: Array<{model: string; title: boolean; users: string[]; correction_seen: boolean}>};
  };
  const initial = await (await page.request.get(path, {headers: adminHeaders})).json();
  const cloudBefore = (await routing(page)).cloud.count;
  const outgoing: string[] = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname === '/chat/stream') outgoing.push(request.postDataJSON().message);
  });
  const mainCalls = (calls: Array<{model: string; title: boolean; users: string[]}>) => calls.filter(call =>
    !call.title && [initial.primary, 'trial-ready'].includes(call.model)
    && call.users.some(row => row.includes(original)));
  expect(initial.rows).toEqual([]);
  expect((await page.request.post('/__test/fallback-order', {headers: adminHeaders})).ok()).toBe(true);
  try {
    const saved = await page.request.put(path, {headers: adminHeaders, data: {
      revision: initial.revision,
      rows: [{provider: initial.provider, origin: initial.origin, model: 'trial-ready'}],
      acknowledge_context: true,
    }});
    expect(saved.status(), await saved.text()).toBe(200);
    await page.goto('/v2/chat');
    await ask(page, '/new');
    await to(page).selectOption('frigga');
    expect((await page.request.post(trial, {headers: adminHeaders})).ok()).toBe(true);
    const incoming = page.waitForResponse(r => r.request().method() === 'POST'
      && new URL(r.url()).pathname === '/chat/stream', {timeout: 20000});
    await field(page).fill(original);
    await send(page).click();
    await expect.poll(async () => (await read()).waiting, {timeout: 8000}).toBe(true);
    await field(page).fill(correction);
    const steered = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/steer', {timeout: 8000});
    await expect(page.locator('[data-composer-steer]')).toBeVisible();
    await page.locator('[data-composer-steer]').click();
    const steerResponse = await steered;
    expect(steerResponse.request().postDataJSON().message).toBe(correction);
    expect(steerResponse.status(), await steerResponse.text()).toBe(200);
    const queued = await steerResponse.json() as {ok: boolean; status: string;
      steering: {queue: string; position: number}};
    expect(queued).toMatchObject({ok: true, status: 'queued'});
    expect(queued.steering.queue).toEqual(expect.any(String));
    expect(queued.steering.queue.length).toBeGreaterThan(0);
    expect(queued.steering.position).toBeGreaterThan(0);
    await expect(field(page)).toHaveValue('');
    await expect(page.locator('[data-staged="held-followups"] [data-held-guidance]')).toHaveCount(1);
    expect(mainCalls((await read()).calls).map(call => call.model)).toEqual([initial.primary]);
    expect((await page.request.put(trial, {headers: adminHeaders})).ok()).toBe(true);
    const response = await incoming;
    expect(response.status()).toBe(200);
    const frames = (await response.text()).split(/\r?\n/)
      .filter(line => line.startsWith('data: ')).map(line => JSON.parse(line.slice(6)) as End);
    expect(frames.some(frame => frame.type === 'error')).toBe(false);
    const end = frames.find(frame => frame.type === 'end');
    expect(end?.text).toBe('The cobalt ending was used.');
    expect(end?.steering?.queue).toBe(queued.steering.queue);
    expect(end?.steering?.consumed).toBeGreaterThanOrEqual(queued.steering.position);
    await expect(page.getByText('The cobalt ending was used.', {exact: true})).toBeVisible();
    await expect(page.locator('[data-staged="held-followups"] [data-held-guidance]')).toHaveCount(0);
    await expect.poll(async () => (await read()).calls.some(call =>
      call.title && call.users.some(row => row.includes(original))), {timeout: 15000}).toBe(true);
    const proof = await read();
    const main = mainCalls(proof.calls);
    expect(main.map(call => call.model)).toEqual([initial.primary, 'trial-ready']);
    expect(main[0].users.join('\n')).not.toContain(correction);
    const users = main[1].users.join('\n');
    expect(users).toContain(original);
    expect(users.split(correction)).toHaveLength(2);
    expect(users.indexOf(original)).toBeLessThan(users.indexOf(correction));
    expect(proof.calls.filter(call => !main.includes(call)).every(call => !call.correction_seen)).toBe(true);
    expect((await routing(page)).cloud.count).toBe(cloudBefore);

    // The next correction is acknowledged, then Stop wins before any fallback can read it.
    const stoppedOriginal = original + ' stop';
    expect((await page.request.post(trial, {headers: adminHeaders})).ok()).toBe(true);
    await field(page).fill(stoppedOriginal);
    await send(page).click();
    await expect.poll(async () => (await read()).waiting, {timeout: 8000}).toBe(true);
    await field(page).fill(correction);
    const stoppedSteer = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/steer');
    await page.locator('[data-composer-steer]').click();
    const stoppedAck = await stoppedSteer;
    expect(stoppedAck.status()).toBe(200);
    const stoppedQueue = (await stoppedAck.json() as {steering: {queue: string; position: number}}).steering;
    expect(stoppedQueue.queue).toEqual(expect.any(String));
    expect(stoppedQueue.position).toBeGreaterThan(0);
    const sendsBeforeStop = outgoing.length;
    const interrupted = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/interrupt');
    await page.getByRole('button', {name: 'Stop this reply'}).click();
    expect((await (await interrupted).json()).interrupted).toBe(1);
    expect((await page.request.delete(trial, {headers: adminHeaders})).ok()).toBe(true);
    const heldGuidance = page.locator('[data-staged="held-followups"] [data-held-guidance]');
    await expect(heldGuidance).toHaveCount(1);
    await heldGuidance.locator('summary').click();
    await expect(heldGuidance.getByText(correction, {exact: true})).toBeVisible();
    expect(outgoing).toHaveLength(sendsBeforeStop);
    expect((await read()).calls.filter(call => call.model === 'trial-ready' && !call.title)).toHaveLength(0);
    await heldGuidance.locator('[data-edit-guidance]').click();
    await expect(heldGuidance).toHaveCount(0);
    await expect(field(page)).toHaveValue(correction);
    const edited = 'Use the amber ending instead.';
    await field(page).fill(edited);
    await page.getByRole('button', {name: 'Resume chat'}).click();     // new messages wait after Stop (H060)
    const sentEdited = await streamAfter(page, () => send(page).click());
    expect(sentEdited.request).toMatchObject({agent: 'frigga'});
    expect(outgoing.filter(message => message === edited)).toHaveLength(1);

    // A successful primary reply has no later model call to consume its guidance.
    // Use plain text here. The tool loop can start a further round for late guidance.
    await toolLoop(false);
    await ask(page, '/new');
    await to(page).selectOption('frigga');
    await expect(to(page)).toHaveValue('frigga');
    const options = page.getByRole('button', {name: 'Options', exact: true});
    await options.click();
    const reconnect = page.getByRole('button', {name: 'Reconnect text replies'});
    await expect(reconnect).toHaveAttribute('aria-pressed', 'true');
    await page.keyboard.press('Escape');
    await page.evaluate(() => {
      const originalFetch = window.fetch.bind(window);
      let cut = false;
      window.fetch = async (...args) => {
        const response = await originalFetch(...args);
        if (new URL(response.url).pathname === '/chat/stream/resume') {
          (window as Window & { guidanceFrames?: Promise<string> }).guidanceFrames = response.clone().text();
        }
        if (cut || new URL(response.url).pathname !== '/chat/stream' ||
            response.headers.get('X-Nerva-Reconnect') !== '1') return response;
        cut = true;
        const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
        let prefix = '';
        while (!prefix.includes('\n\n')) {
          const {done, value} = await reader.read();
          if (done) throw new Error('No complete start frame');
          prefix += value;
        }
        void reader.cancel().catch(() => {});
        return new Response(prefix.slice(0, prefix.indexOf('\n\n') + 2), {headers: response.headers});
      };
    });
    expect((await page.request.post(`${trial}?primary=success`, {headers: adminHeaders})).ok()).toBe(true);
    const normalOriginal = original + ' primary-success';
    const normalResume = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/stream/resume', {timeout: 20000});
    await field(page).fill(normalOriginal);
    await expect(send(page)).toBeEnabled();
    await send(page).click();
    await expect.poll(async () => (await read()).waiting, {timeout: 8000}).toBe(true);
    await field(page).fill(correction);
    const normalSteer = page.waitForResponse(r => new URL(r.url()).pathname === '/chat/steer');
    await page.locator('[data-composer-steer]').click();
    const normalAck = await normalSteer;
    expect(normalAck.status()).toBe(200);
    const normalQueue = (await normalAck.json() as {steering: {queue: string; position: number}}).steering;
    expect((await page.request.put(trial, {headers: adminHeaders})).ok()).toBe(true);
    const normalResponse = await normalResume;
    expect(normalResponse.status()).toBe(200);
    const resumedText = await page.evaluate(() => (window as Window & { guidanceFrames?: Promise<string> }).guidanceFrames!);
    const normalFrames = resumedText.split(/\r?\n/)
      .filter(line => line.startsWith('data: ')).map(line => JSON.parse(line.slice(6)) as End);
    const normalEnd = normalFrames.find(frame => frame.type === 'end');
    expect(normalFrames.some(frame => frame.type === 'error')).toBe(false);
    expect(normalEnd?.steering).toEqual({queue: normalQueue.queue, consumed: 0});
    await expect(heldGuidance).toHaveCount(1);
    await heldGuidance.locator('summary').click();
    await expect(heldGuidance.getByText(correction, {exact: true})).toBeVisible();
    expect(outgoing.filter(message => message === normalOriginal)).toHaveLength(1);
    expect(outgoing.filter(message => message === correction)).toHaveLength(0);
    const recovery = page.getByRole('dialog', {name: 'Recover unsent text'});
    const unlockText = 'synthetic local draft example';
    const openRecovery = async () => {
      await options.click();
      await page.getByRole('button', {name: 'Recover unsent text', exact: true}).click();
      await recovery.getByLabel('Local passphrase').fill(unlockText);
    };
    await openRecovery();
    await recovery.getByRole('button', {name: 'Start saving'}).click();
    await expect(recovery.getByRole('button', {name: 'Stop saving and keep copy'})).toBeVisible();
    await recovery.getByRole('button', {name: 'Close'}).click();
    await expect(page.getByText('Unsent text saved', {exact: true})).toBeVisible();
    const encrypted = await page.evaluate(() => Object.keys(localStorage)
      .filter(k => k.startsWith('nerva.chat.unsent.')).map(k => localStorage.getItem(k)));
    expect(encrypted).toHaveLength(1);
    expect(JSON.stringify(encrypted)).not.toContain(correction);
    const beforeReload = outgoing.length;
    await page.reload();
    await openRecovery();
    await recovery.getByRole('button', {name: 'Unlock'}).click();
    await expect(recovery.getByLabel('Unconfirmed correction 1')).toHaveValue(correction);
    expect(outgoing).toHaveLength(beforeReload);
    expect((await routing(page)).cloud.count).toBe(cloudBefore);
  } finally {
    await page.request.delete(trial, {headers: adminHeaders});
    await toolLoop(previous);
    const current = await (await page.request.get(path, {headers: adminHeaders})).json();
    if (current.rows.length) {
      const cleared = await page.request.put(path, {headers: adminHeaders, data: {
        revision: current.revision, rows: [], acknowledge_context: false,
      }});
      expect(cleared.status(), await cleared.text()).toBe(200);
    }
    await page.request.delete('/__test/fallback-order', {headers: adminHeaders});
  }
});

test('browse saved origins and repeated calls across pages without resuming a chat', async ({page}) => {
  const examples = new Map<string, {count: number; answer: string}>();
  for (let i = 0; i < 24; i++) {
    const id = randomUUID();
    const count = i % 2 ? 2 : 0;
    const answer = 'Saved example answer ' + i;
    const result = await page.request.post('/sessions/import', {headers: adminHeaders, data: {
      source: 'hermes', external_id: id, request_id: id,
      turns: [
        {role: 'user', content: 'Saved example question ' + i, timestamp: '2026-01-01T00:00:00Z'},
        {role: 'assistant', content: answer, timestamp: '2026-01-01T00:00:01Z',
          tools: count ? ['time', 'time'] : []},
      ],
    }});
    expect(result.status()).toBe(201);
    examples.set((await result.json()).session_id, {count, answer});
  }
  await page.setViewportSize({width: 390, height: 844});
  let resumes = 0;
  page.on('request', request => { if (new URL(request.url()).pathname === '/sessions/resume') resumes++; });
  await page.goto('/v2/console/sessions');
  const response = page.waitForResponse(r => {
    const url = new URL(r.url());
    return url.pathname === '/sessions/page' && url.searchParams.get('activity') === 'true';
  });
  await page.getByLabel('Show source and tool counts').check();
  const first = await (await response).json();
  const firstIds = new Set(first.sessions.map((row: {id: string}) => row.id));
  const later = [...examples.keys()].find(id => !firstIds.has(id))!;
  expect(later).toBeTruthy();
  const preview = (id: string) => page.getByRole('button', {name: 'preview retained conversation ' + id});
  const source = page.getByLabel('Filter loaded sessions by source');
  await source.selectOption('hermes');
  const older = page.getByRole('button', {name: 'Load older sessions'});
  const missing = new Set([...examples.keys()].filter(id => !firstIds.has(id)));
  let cursor = first.next_cursor;
  while (missing.size) {
    expect(cursor).toBeTruthy();
    const next = page.waitForResponse(r => {
      const url = new URL(r.url());
      return url.pathname === '/sessions/page' && url.searchParams.get('cursor') === cursor
        && url.searchParams.get('activity') === 'true';
    });
    await older.click();
    const data = await (await next).json();
    expect(data.next_cursor).not.toBe(cursor);
    cursor = data.next_cursor;
    for (const row of data.sessions) if (missing.delete(row.id)) await expect(preview(row.id)).toBeVisible();
  }
  await expect(preview(later)).toBeVisible();
  for (const [id] of examples) await expect(preview(id)).toBeVisible();
  const withCalls = [...examples.keys()].find(id => examples.get(id)!.count === 2)!;
  const plain = [...examples.keys()].find(id => examples.get(id)!.count === 0)!;
  await page.getByLabel('Minimum tool calls').fill('2');
  await page.getByLabel('Maximum tool calls').fill('2');
  await expect(preview(plain)).toHaveCount(0);
  await preview(withCalls).click();
  await expect(page.getByText(examples.get(withCalls)!.answer, {exact: true})).toBeVisible();
  await source.selectOption('native');
  await expect(preview(withCalls)).toHaveCount(0);
  await source.selectOption('hermes');
  await page.getByLabel('Only sessions with no recorded calls').check();
  await expect(preview(plain)).toBeVisible();
  await expect(preview(withCalls)).toHaveCount(0);
  expect(resumes).toBe(0);
});

test('branch a saved chat, recover a lost receipt and file the original separately', async ({page}) => {
  const post = async (path: string, data: object) => {
    const response = await page.request.post(path, {headers: adminHeaders, data});
    expect(response.status()).toBe(201);
    return response.json();
  };
  const read = async (path: string) => {
    const response = await page.request.get(path, {headers: adminHeaders});
    expect(response.ok()).toBe(true);
    return response.json();
  };
  const project = (await post('/api/workshop/boards', {title: 'Independent drafts'})).board.id;
  const id = randomUUID();
  const lines = ['Pick a cover', 'Use blue paper', 'Later private alternative'];
  const sid = (await post('/sessions/import', {
    source: 'hermes', external_id: id, request_id: id,
    turns: lines.map((content, i) => ({role: i === 1 ? 'assistant' : 'user', content,
      timestamp: '2026-01-01T00:00:0' + i + 'Z'})),
  })).session_id;
  const path = '/sessions/' + sid + '/branch';
  const button = (name: string) => page.getByRole('button', {name, exact: true});
  const review = async () => {
    await button('preview retained conversation ' + sid).click();
    await button('review branch and project ' + sid).click();
  };
  await page.setViewportSize({width: 390, height: 844});
  await page.goto('/v2/console/sessions');
  await review();
  await page.getByLabel('Copy through message 1').check();
  await page.getByLabel('Project for branch ' + sid).selectOption(project);
  let child = '';
  await page.route('**' + path, async route => {
    if (route.request().method() !== 'POST' || child) return route.continue();
    const saved = await route.fetch();
    expect(saved.status()).toBe(201);
    child = (await saved.json()).session_id;
    await route.abort('failed');
  });
  await button('create independent branch through message 1').click();
  await expect(page.getByText(/Branch result is uncertain/)).toBeVisible();
  expect(child).toBeTruthy();
  // Change the review revision after the write but before recovering its receipt.
  await post('/api/workshop/boards', {title: 'Another project'});
  await page.reload();
  await review();
  await button('retry same branch request').click();
  const receipt = page.getByTestId('session-branch-receipt');
  await expect(receipt).toContainText('Existing independent branch ' + child);
  const resumed = page.waitForResponse(r => new URL(r.url()).pathname === '/sessions/resume');
  await button('resume new branch ' + child).click();
  expect((await (await resumed).json()).session).toBe(child);
  const copy = await read('/sessions/' + child + '/branch');
  expect(copy.turns.map((t: {content: string}) => t.content)).toEqual(lines.slice(0, 2));
  expect(copy.branch_from).toEqual({session_id: sid, through_turn: 1, source: 'hermes'});
  const filed = async () => (await read('/sessions/page?project_id=' + project)).sessions.map((s: {id: string}) => s.id);
  expect(await filed()).toEqual([child]);
  await page.reload();
  await review();
  await page.getByLabel('Project for original ' + sid).selectOption(project);
  await page.getByLabel(/Confirm moving 1 reviewed part/).check();
  await button('move original and related parts').click();
  await expect(page.getByText('Moved 1 session to ' + project + '.')).toBeVisible();
  expect((await filed()).sort()).toEqual([sid, child].sort());
  await page.reload();
  await review();
  await page.getByLabel('Project for original ' + sid).selectOption('');
  await page.getByLabel(/Confirm moving 1 reviewed part/).check();
  await button('detach original and related parts').click();
  await expect(page.getByText('Moved 1 session to unfiled.')).toBeVisible();
  expect(await filed()).toEqual([child]);
  await page.goto('/v2/chat');
  await to(page).selectOption('frigga');
  const sent = await ask(page, 'Continue this paper design locally');
  expect(sent.end.session_id).toBe(child);
  expect(sent.end.text.length).toBeGreaterThan(0);
  expect((await read(path)).turns.map((t: {content: string}) => t.content)).toEqual(lines);
  const edited = await read('/sessions/' + child + '/branch');
  expect(edited.turns.map((t: {content: string}) => t.content)).toEqual([
    ...lines.slice(0, 2), 'Continue this paper design locally', sent.end.text,
  ]);
});

test('a later reply stays unread across two windows until its own preview is marked', async ({page, context}) => {
  const id = randomUUID();
  const imported = await page.request.post('/sessions/import', {headers: adminHeaders, data: {
    source: 'hermes', external_id: id, request_id: id, turns: [
      {role: 'user', content: 'Pick a notebook', timestamp: '2026-01-01T00:00:00Z'},
      {role: 'assistant', content: 'Try the linen one', timestamp: '2026-01-01T00:00:01Z'},
    ],
  }});
  expect(imported.status()).toBe(201);
  const sid = (await imported.json()).session_id;
  const path = '/sessions/' + sid;
  const state = async () => {
    const response = await page.request.get(path + '/transcript?read_state=true', {headers: adminHeaders});
    expect(response.ok()).toBe(true);
    return response.json();
  };
  const button = (name: string) => page.getByRole('button', {name, exact: true});
  const preview = button('preview retained conversation ' + sid);
  const mark = (read: boolean) => button('mark ' + sid + ' as ' + (read ? 'read' : 'unread'));
  const save = async (read: boolean, status: number) => {
    const done = page.waitForResponse(r => new URL(r.url()).pathname === path + '/read-state');
    await mark(read).click();
    expect((await done).status()).toBe(status);
  };
  // Neither window may mark a reply by itself, or raise a system notification for one.
  const marked: string[] = [];
  context.on('request', r => { if (new URL(r.url()).pathname.endsWith('/read-state')) marked.push(r.method()); });
  await context.addInitScript(() => {
    const raised: string[] = JSON.parse(localStorage.getItem('test.raised') || '[]');
    const record = (what: string) => { raised.push(what); localStorage.setItem('test.raised', JSON.stringify(raised)); };
    class Spy { static permission = 'granted'; static requestPermission = async () => { record('asked'); return 'granted'; };
      constructor(title: string) { record(title); } }
    Object.defineProperty(window, 'Notification', {value: Spy});
  });
  const raised = (target: Page) => target.evaluate(() => localStorage.getItem('test.raised'));
  await page.setViewportSize({width: 390, height: 844});
  await page.goto('/v2/console/sessions');
  await page.getByLabel('Show read status').check();
  await preview.click();
  await expect(mark(true)).toBeVisible();
  expect((await state()).read_state).toBe('unmarked');
  const other = await context.newPage();
  try {
    await other.goto('/v2/console/sessions');
    const resumed = other.waitForResponse(r => new URL(r.url()).pathname === '/sessions/resume');
    await other.getByRole('button', {name: 'resume ' + sid, exact: true}).click();
    expect((await (await resumed).json()).session).toBe(sid);
    await other.goto('/v2/chat');
    await to(other).selectOption('frigga');
    const sent = await ask(other, 'Continue this notebook design locally');
    expect(sent.end.session_id).toBe(sid);
    expect(sent.end.text.length).toBeGreaterThan(0);
    expect((await state()).read_state).toBe('unread');
    // Settings, then back to Sessions, in the window that got the reply: still unread.
    await other.getByRole('link', {name: 'Settings', exact: true}).click();
    await expect(other).toHaveTitle('Settings · Nerva');
    await other.goto('/v2/console/sessions');
    await other.getByLabel('Filter loaded sessions by read status').selectOption('unread');
    await expect(other.getByRole('button', {name: 'preview retained conversation ' + sid, exact: true})).toBeVisible();
    expect((await state()).read_state).toBe('unread');
    expect(marked).toEqual([]);
    expect(await raised(other)).toBeNull();
    await save(true, 409);
    await expect(page.getByText(/Refresh preview before marking/).first()).toBeVisible();
    expect((await state()).read_state).toBe('unread');
    await button('refresh preview ' + sid).click();
    await expect(page.getByText(sent.end.text, {exact: true}).first()).toBeVisible();
    await page.reload();
    await expect(page.getByLabel('Show read status')).toBeChecked();
    const filter = page.getByLabel('Filter loaded sessions by read status');
    await filter.selectOption('unread');
    await expect(preview).toBeVisible();
    await preview.click();
    await expect(page.getByText(sent.end.text, {exact: true}).first()).toBeVisible();
    await save(true, 200);
    expect((await state()).read_state).toBe('read');
    await expect(preview).toHaveCount(0);
    await other.goto('/v2/console/sessions');
    await other.getByRole('button', {name: 'preview retained conversation ' + sid}).click();
    await other.getByRole('button', {name: 'mark ' + sid + ' as unread'}).click();
    await expect.poll(async () => (await state()).read_state).toBe('unread');
  } finally {
    await other.close();
  }
});


test('a separate chat window reads the exact saved conversation without moving the default', async ({page,context}) => {
  const snapshot = async () => (await page.request.get('/memory',{headers:adminHeaders})).json();
  const options = async (target:Page, name:string) => {
    await target.getByRole('button',{name:'Options',exact:true}).click();
    await target.getByRole('button',{name,exact:true}).click();
  };
  await page.goto('/v2/chat');
  await ask(page,'/new');
  await to(page).selectOption('frigga');
  const prompt = 'List three colors for the window study';
  const original = (await ask(page,prompt)).end.session_id;
  const before = await snapshot();
  expect(before.session).toBe(original);
  await field(page).fill('Keep this draft in the first window');
  const passive:string[]=[];
  context.on('request', request => {
    const path = new URL(request.url()).pathname;
    if(path==='/sessions/resume' || path==='/chat/stream') passive.push(path);
  });
  const opening = context.waitForEvent('page');
  await options(page,'Open chat in a new window');
  const child = await opening;
  await expect(child.getByText(prompt,{exact:true})).toBeVisible();
  expect(await child.evaluate(()=>window.opener===null)).toBe(true);
  expect(new URL(child.url()).pathname).toBe('/v2/chat');
  expect(child.url()).not.toContain(original!);
  await expect(field(child)).toHaveValue('');
  await expect(to(child)).toHaveValue('frigga');
  expect(passive).toEqual([]);
  const followup = 'Add a fourth color for the study';
  const sent = await ask(child,followup);
  expect(sent.end.session_id).toBe(original);
  expect(sent.request).toMatchObject({expected_session_instance:before.session_instance});
  const other = await context.newPage();
  await other.goto('/v2/chat');
  const current = (await ask(other,'/new')).end.session_id;
  expect(current).not.toBe(original);
  expect((await snapshot()).session).toBe(current);
  passive.length=0;
  await child.reload();
  await expect(child.getByText(followup,{exact:true})).toHaveCount(1);
  await page.setViewportSize({width:390,height:820});
  await expect(page.getByRole('button',{name:/^(Bring back|Continue) here$/})).toBeVisible();
  await options(page,'Refresh saved messages');
  await expect(page.getByText(followup,{exact:true})).toHaveCount(1);
  await expect(field(page)).toHaveValue('Keep this draft in the first window');
  expect((await snapshot()).session).toBe(current);
  expect(passive).toEqual([]);
  await child.close();
  await other.close();
});


test('name, open and branch a saved conversation from Chat without another model request', async ({page}) => {
  await page.setViewportSize({width:390,height:820});
  await page.goto('/v2/chat');
  await ask(page,'/new');
  await to(page).selectOption('frigga');
  const prompt = 'List three shapes for the notebook';
  const original = (await ask(page,prompt)).end.session_id;
  const name = 'Notebook ' + original;
  const before = await routing(page);
  expect((await ask(page,'/title ' + name)).end.text).toContain(name);
  expect((await ask(page,'/title')).end.text).toContain(name);
  const other = (await ask(page,'/new')).end.session_id;
  expect(other).not.toBe(original);
  const defaults = async () => (await (await page.request.get('/memory',{headers:adminHeaders})).json()).session;
  const local = async (command:string) => {
    await field(page).fill(command);
    await send(page).click();
  };
  await local('/open ' + name);
  await expect(page.getByText(prompt,{exact:true})).toBeVisible();
  expect(await defaults()).toBe(other);
  await to(page).selectOption('frigga');
  const renamed = 'Revised ' + name;
  expect((await ask(page,'/title ' + renamed)).end.text).toContain(renamed);
  const lookup = await page.request.post('/sessions/resolve',{headers:adminHeaders,data:{selector:renamed}});
  expect((await lookup.json()).session_id).toBe(original);
  await local('/branch');
  const dialog = page.getByRole('dialog',{name:'Branch this chat'});
  await dialog.getByRole('radio').first().check();
  await dialog.getByRole('button',{name:/create independent branch through message/}).click();
  await dialog.getByRole('button',{name:'Open copy'}).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText(prompt,{exact:true})).toBeVisible();
  const copy = await page.evaluate(()=>sessionStorage.getItem('nerva.chat.session_id'));
  expect(copy).toBeTruthy();
  expect([original,other]).not.toContain(copy);
  expect(await defaults()).toBe(other);
  await page.reload();
  await expect(page.getByText(prompt,{exact:true})).toBeVisible();
  const after = await routing(page);
  expect([after.local.count,after.cloud.count]).toEqual([before.local.count,before.cloud.count]);
  await to(page).selectOption('frigga');
  expect((await ask(page,'Add a fourth shape')).request.session_id).toBe(copy);
  const source = await page.request.get('/sessions/' + original + '/view',{headers:adminHeaders});
  expect((await source.json()).turns.map((t:{content:string})=>t.content)).not.toContain('Add a fourth shape');
});

async function correctionCard(page: Page) {
  const title = 'Correction handoff ' + randomUUID().slice(0, 8);
  const created = await page.request.post('/api/workshop/boards', {headers: adminHeaders, data: {title}});
  expect(created.status(), await created.text()).toBe(201);
  const boardId = (await created.json()).board.id as string;
  const card = await page.request.post(`/api/workshop/boards/${boardId}/cards`, {headers: adminHeaders,
    data: {title: 'Correction target', kind: 'markdown', content: 'Original synthetic text.'}});
  expect(card.status(), await card.text()).toBe(201);
  const cardId = (await card.json()).card.id as string;
  return {boardId, cardId};
}

test('a Workshop correction reaches the local retry once after HTTP 503', async ({page}) => {
  const {boardId, cardId} = await correctionCard(page);
  const api = page.request, headers = adminHeaders, trial = '/__test/fallback-steer';
  const base = `/api/workshop/boards/${boardId}/tasks`;
  const status = async () => (await api.get(trial, {headers})).json();
  const marker = 'fallback-trial-steer workshop ' + randomUUID();
  expect((await api.post(trial, {headers})).ok()).toBe(true);
  try {
    const launch = await api.post(base, {headers, data: {card_id: cardId, instruction: marker}});
    expect(launch.status(), await launch.text()).toBe(201);
    const url = base + '/' + (await launch.json()).task.id;
    const task = async () => (await (await api.get(url, {headers})).json()).task;
    await expect.poll(async () => (await status()).waiting).toBe(true);
    const text = 'Use the cobalt ending instead.';
    const saved = await api.post(url + '/correction', {headers, data: {action:'save', expected_revision:0, text}});
    expect(saved.ok(), await saved.text()).toBe(true);
    // Release the already failing request and let subsequent calls answer normally.
    await api.delete(trial, {headers});
    await expect.poll(async () => (await task()).correction.status, {timeout: 30000}).toBe('used');
    expect((await task()).result.source_receipt.correction_revision).toBe(1);
    const calls = (await status()).calls.filter((c:{users:string[]}) => c.users.join('').includes(marker));
    expect(calls.map((c:{users:string[]}) => c.users.join('').split(text).length - 1)).toEqual([0, 1]);
  } finally { await api.delete(trial, {headers}); }
});

test('a Workshop correction returns to its saved Chat for explicit editing without sending', async ({page}) => {
  await page.context().route('**/*', route => new URL(route.request().url()).hostname === '127.0.0.1'
    ? route.continue() : route.abort());
  const {boardId, cardId} = await correctionCard(page);
  await page.goto('/v2/chat');
  await expect(to(page)).toBeVisible();
  const session = (await ask(page, '/new')).end.session_id;
  expect(session).toBeTruthy();
  const snapshot = await (await page.request.get('/memory', {headers: adminHeaders})).json();
  expect(snapshot.session_instance).toBeTruthy();
  const outgoing: string[] = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname === '/chat/stream') outgoing.push(request.postDataJSON().message);
  });
  await page.goto('/v2/workshop');
  await page.getByLabel('Board', {exact: true}).selectOption(boardId);
  await page.locator('summary').getByText('Board tasks', {exact: true}).click();
  const tasks = page.locator('.n-ws-tasks');
  await expect(tasks.getByText(/linked to the current conversation/)).toBeVisible();
  await tasks.getByLabel('Target card').selectOption(cardId);
  await tasks.getByLabel('Task instruction').fill('Review the synthetic card.');
  await tasks.getByLabel('Plan before running').check();
  const launch = page.waitForResponse(r => r.request().method() === 'POST' &&
    new URL(r.url()).pathname === `/api/workshop/boards/${boardId}/tasks`);
  await tasks.getByRole('button', {name: 'Create execution plan'}).click();
  const launched = await launch;
  expect(launched.status(), await launched.text()).toBe(201);
  const task = (await launched.json()).task as {id: number; return_key: string; correction: {revision: number}};
  expect(task.return_key).toMatch(/^[a-f0-9]{64}$/);
  const row = tasks.locator('.n-ws-tasks__list > li').filter({hasText: `#${task.id} ·`});
  await row.getByRole('button', {name: 'Cancel task'}).click();
  await expect(row).toContainText('cancelled');
  const correction = 'Please use the corrected synthetic title.';
  await row.getByLabel(`Correction for task #${task.id}`).fill(correction);
  await row.getByRole('button', {name: 'Save correction'}).click();
  await expect(row.getByText(/Held for review/)).toBeVisible();
  await row.getByRole('button', {name: 'Return to Chat'}).click();
  await expect(page).toHaveURL(/\/v2\/chat/);
  const held = page.locator('[data-staged="held-followups"] [data-held-guidance]');
  await expect(held).toHaveCount(1);
  await held.locator('summary').click();
  await expect(held.getByText(correction, {exact: true})).toBeVisible();
  expect(outgoing).toEqual([]);
  await held.locator('[data-edit-guidance]').click();
  await expect(held).toHaveCount(0);
  await expect(field(page)).toHaveValue(correction);
  expect(outgoing).toEqual([]);
  await page.goto('/v2/workshop');
  await page.getByLabel('Board', {exact: true}).selectOption(boardId);
  await page.locator('summary').getByText('Board tasks', {exact: true}).click();
  const returned = page.locator('.n-ws-tasks__list > li').filter({hasText: `#${task.id} ·`});
  await expect(returned.getByText(/Returned to Chat/)).toBeVisible();
  await expect(returned.getByLabel(`Correction for task #${task.id}`)).toHaveValue(correction);
  await expect(returned.getByRole('button', {name: 'Return to Chat'})).toHaveCount(0);
  expect(outgoing).toEqual([]);

  // Two windows claim the same new revision. Lose the winning response after the hub commits it.
  const next = correction + ' Second revision.';
  await returned.getByLabel(`Correction for task #${task.id}`).fill(next);
  await returned.getByRole('button', {name:'Save correction'}).click();
  const claim = (p: Page) => p.getByRole('button', {name:'Return to Chat', exact:true});
  await expect(claim(page)).toBeEnabled();
  const popup = page.waitForEvent('popup');
  await page.evaluate(() => { window.open('/v2/workshop', '_blank'); });
  const other = await popup;
  await other.getByLabel('Board', {exact:true}).selectOption(boardId);
  await other.locator('summary').getByText('Board tasks', {exact:true}).click();
  await expect(claim(other)).toBeEnabled();
  const statuses: number[] = [];
  let release!: () => void;
  const both = new Promise<void>(resolve => { release = resolve; });
  let waiting = 0;
  await page.context().route('**/tasks/' + task.id + '/correction', async route => {
    if (++waiting === 2) release();
    await both;
    const response = await route.fetch();
    statuses.push(response.status());
    if (response.ok()) await route.abort('failed');
    else await route.fulfill({response});
  });
  await Promise.all([claim(page).click(), claim(other).click()]);
  await expect.poll(() => [...statuses].sort()).toEqual([200, 409]);
  for (const p of [page, other]) {
    await expect(p).toHaveURL(/\/v2\/workshop/);
    await expect(claim(p)).toHaveCount(0);
    await expect(p.getByLabel(`Correction for task #${task.id}`)).toHaveValue(next);
    await expect(p.getByText(/Returned to Chat/)).toBeVisible();
  }
  await other.close();
  expect(outgoing).toEqual([]);
});

test('background result opens the exact other chat and leaves the working draft and recipient intact', async ({page, context}) => {
  test.setTimeout(110000);
  await context.route('**/*', route =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  await page.goto('/v2/chat');
  await ask(page, '/new');
  await to(page).selectOption('frigga');
  const source = (await ask(page, 'The pear observation is green. Remember this for later.')).end.session_id;
  expect(source).toBeTruthy();
  const title = 'Pear notes ' + randomUUID().slice(0, 8);
  expect((await ask(page, '/title ' + title)).end.text).toContain(title);
  const owner = await context.newPage();
  await owner.addInitScript(id => sessionStorage.setItem('nerva.chat.session_id', id!), source);
  await owner.goto('/v2/chat');
  await expect(owner.getByText('The pear observation is green. Remember this for later.', {exact: true})).toBeVisible();
  const working = (await ask(page, '/new')).end.session_id;
  expect(working).not.toBe(source);
  await to(page).selectOption('frigga');
  expect((await ask(page, 'Keep this conversation separate.')).end.session_id).toBe(working);
  const draft = 'Keep this draft ' + randomUUID();
  await field(page).fill(draft);
  const before = (await routing(page)).cloud.count;
  const button = (p: Page) => p.getByRole('button', {name: /^Background work/});
  const dialog = (p: Page) => p.getByRole('dialog', {name: 'Background work'});
  await button(owner).click();
  await dialog(owner).getByLabel('Background instruction').fill('Summarize the saved pear observation');
  await dialog(owner).getByRole('combobox', {name: 'Agent'}).selectOption('frigga');
  await dialog(owner).getByRole('button', {name: 'Start background task'}).click();
  const row = (p: Page) => dialog(p).getByRole('listitem').filter({hasText: title});
  await expect(row(owner)).toContainText('New reply', {timeout: 40000});
  await owner.close();
  await page.bringToFront();
  await expect(button(page)).toHaveText(/[1-9]\d* new result/, {timeout: 25000});
  await button(page).click();
  await expect(row(page)).toContainText('New reply');
  const popup = context.waitForEvent('page');
  await row(page).getByRole('button', {name: 'Open conversation'}).click();
  const child = await popup;
  await expect(child.getByText('Background pear history confirmed', {exact: true})).toBeVisible();
  await expect(field(child)).toHaveValue('');
  await child.close();
  await page.bringToFront();
  if (!await dialog(page).isVisible()) await button(page).click();
  await row(page).getByRole('button', {name: 'Dismiss notice'}).click();
  await expect(row(page)).toHaveCount(0);
  await dialog(page).getByRole('button', {name: 'Close', exact: true}).click();
  await expect(field(page)).toHaveValue(draft);
  await expect(to(page)).toHaveValue('frigga');
  expect((await ask(page, draft)).end.session_id).toBe(working);
  expect((await routing(page)).cloud.count).toBe(before);
});

test('background result cancellation stops a running command and survives a late model response', async ({page}) => {
  await page.context().route('**/*', route =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  const gate = '/__test/background';
  await page.setViewportSize({width: 390, height: 820});
  await page.goto('/v2/chat');
  await ask(page, '/new');
  await to(page).selectOption('frigga');
  const sid = (await ask(page, 'Use this disposable conversation.')).end.session_id;
  const title = 'Cancel trial ' + randomUUID().slice(0, 8);
  expect((await ask(page, '/title ' + title)).end.text).toContain(title);
  expect((await page.request.post(gate, {headers: adminHeaders})).ok()).toBe(true);
  try {
    expect((await ask(page, '/bg Wait for the background cancellation trial')).end.text).toContain('queued');
    await expect.poll(async () => (await (await page.request.get(gate, {headers: adminHeaders})).json()).waiting,
      {timeout: 30000}).toBe(true);
    await page.getByRole('button', {name: /^Background work/}).click();
    const dialog = page.getByRole('dialog', {name: 'Background work'});
    const row = dialog.getByRole('listitem').filter({hasText: title});
    await expect(row).toContainText(/running/i);
    expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    await row.getByRole('button', {name: 'Cancel background task'}).click();
    await expect(row).toContainText(/cancelled/i);
    await dialog.getByRole('button', {name: 'Close', exact: true}).click();
  } finally {
    await page.request.delete(gate, {headers: adminHeaders});
  }
  const check = await ask(page, '/bg status');
  expect(check.end.session_id).toBe(sid);
  expect(check.end.text).toContain('cancelled');
  const saved = await page.request.get('/sessions/' + sid + '/view', {headers: adminHeaders});
  expect(saved.ok()).toBe(true);
  expect(JSON.stringify((await saved.json()).turns)).not.toContain('Late synthetic reply after cancellation');
  await page.reload();
  await page.getByRole('button', {name: /^Background work/}).click();
  await expect(page.getByRole('dialog', {name: 'Background work'}).getByRole('listitem')
    .filter({hasText: title})).toContainText(/cancelled/i);
});

test('one recurring instruction can also be controlled by its conversation commands', async ({page}) => {
  await page.context().route('**/*', route =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  await page.goto('/v2/chat');
  await ask(page, '/new');
  await to(page).selectOption('frigga');
  const saved = (await ask(page, 'Keep a synthetic list of fruit.')).end.session_id;
  expect(saved).toBeTruthy();
  for (const [command, expected] of [
    ['/hb every 10m Summarize the fruit list --times 2', 'Heartbeat active: 0/2'],
    ['/heartbeat pause', 'Heartbeat paused: 0/2'],
    ['/hb status', 'Heartbeat paused: 0/2'],
    ['/heartbeat resume', 'Heartbeat active: 0/2'],
    ['/hb clear', 'No heartbeat is set'],
  ]) {
    const {end} = await ask(page, command);
    expect(end.text).toContain(expected);
    expect(end.session_id).toBe(saved);
    const refresh = page.getByRole('button', {name: 'Refresh saved messages'});
    if (command === '/hb clear') await expect(refresh).toHaveCount(0);
    else await expect(refresh).toBeVisible();
  }
});

test('one recurring instruction wakes its own saved conversation and keeps the draft', async ({page}) => {
  test.setTimeout(155000);
  await page.context().route('**/*', route =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  await page.goto('/v2/chat');
  await ask(page, '/new');
  await to(page).selectOption('frigga');
  const first = await ask(page, 'The orchard observation is amber. Remember it for the next turn.');
  const sid = first.end.session_id;
  expect(sid).toBeTruthy();
  const path = '/sessions/' + sid;
  const view = await (await page.request.get(path + '/view', {headers: adminHeaders})).json();
  const read = async () => {
    const r = await page.request.get(path + '/heartbeat', {headers: adminHeaders,
      params: {expected_session_instance: view.session_instance}});
    expect(r.ok()).toBe(true);
    return (await r.json()).heartbeat;
  };
  const cloud = (await routing(page)).cloud.count;
  const draft = 'Keep this draft ' + randomUUID();
  await field(page).fill(draft);
  const button = (name: string) => page.getByRole('button', {name, exact: true});
  const open = async () => {
    await button('Options').click();
    await button('Scheduled jobs').click();
  };
  await open();
  const panel = page.getByRole('region', {name: /recurring instruction/i});
  await panel.getByLabel('Instruction', {exact: true}).fill('Repeat the saved orchard observation');
  await panel.getByRole('combobox', {name: 'Agent', exact: true}).selectOption('frigga', {timeout: 5000});
  await panel.getByLabel('Repeat every (minutes)').fill('1');
  await panel.getByLabel('Maximum runs').fill('1');
  await button('Start recurring instruction').click();
  expect(await read()).toBeNull();
  await button('Confirm start').click();
  await button('Pause recurring instruction').click();
  await expect.poll(async () => (await read())?.status).toBe('paused');
  await button('Resume recurring instruction').click();
  await expect.poll(async () => (await read())?.status).toBe('active');
  expect((await read()).next_at).toBeGreaterThan(Date.now() / 1000);
  await page.getByRole('dialog').getByRole('button', {name: 'Close', exact: true}).click();
  await expect.poll(async () => {
    const h = await read();
    return h?.status === 'paused' ? h.reason : h?.status;
  }, {timeout: 100000, intervals: [1500, 3000]}).toBe('done');
  expect((await read()).runs).toBe(1);
  await page.getByRole('button', {name: /^Background work/}).click();
  const inbox = page.getByRole('dialog', {name: 'Background work'});
  const current = inbox.getByRole('listitem').filter({has: page.getByRole('button', {name: 'Refresh saved messages'})});
  await expect(current).toContainText('New reply');
  await current.getByRole('button', {name: 'Refresh saved messages'}).click();
  await expect(inbox).toHaveCount(0);
  await expect(page.getByText('Scheduled orchard history confirmed', {exact: true})).toBeVisible();
  await expect(field(page)).toHaveValue(draft);
  expect((await routing(page)).cloud.count).toBe(cloud);
  await page.getByRole('button', {name: /^Background work/}).click();
  await current.getByRole('button', {name: 'Dismiss notice'}).click();
  await expect(current).toHaveCount(0);
  await inbox.getByRole('button', {name: 'Close', exact: true}).click();
  await expect(field(page)).toHaveValue(draft);
  await open();
  await button('Clear recurring instruction').click();
  await expect.poll(read).toBeNull();
});

test('review model proposals in Chat and accept once across two windows', async ({page}) => {
  await page.context().route('**/*', route =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  await page.goto('/v2/chat');
  await ask(page, '/new');
  await to(page).selectOption('frigga');
  const settings = '/api/admin/settings/llm';
  const {llm} = await (await page.request.get(settings, {headers: adminHeaders})).json();
  const previous = llm.find((row: {key: string}) => row.key === 'tool_loop_enabled').value;
  expect(typeof previous).toBe('boolean');
  const enableTools = async (enabled: boolean) => {
    expect((await page.request.put(settings, {
      headers: adminHeaders, data: {values: {tool_loop_enabled: enabled}},
    })).ok()).toBe(true);
  };
  const month = (new Date().getUTCMonth() + 6) % 12 + 1;
  const jobs = async () => {
    const reply = await page.request.get('/api/jobs', {headers: adminHeaders});
    expect(reply.ok()).toBeTruthy();
    return reply.json();
  };
  const before = await jobs();
  const cloud = (await routing(page)).cloud.count;
  const propose = async (...requests: string[]) => {
    try {
      await enableTools(true);
      for (const request of requests) {
        const reply = await ask(page, `Propose the trial ${request}. Use propose_job for owner review.`);
        expect(reply.end.text).toContain('Review the pending suggestion');
      }
    } finally {
      await enableTools(previous);
    }
  };
  await propose(`reminder for month ${month}`, `habit_reminder for month ${month}`);
  expect((await routing(page)).cloud.count).toBe(cloud);
  const pending = await jobs();
  expect(pending.jobs).toHaveLength(before.jobs.length);
  expect(pending.proposals).toHaveLength(2);
  const open = async (target: Page) => {
    await target.getByRole('button', {name: 'Options', exact: true}).click();
    await target.getByRole('button', {name: 'Scheduled jobs', exact: true}).click();
    return target.getByRole('region', {name: 'Pending automation review'});
  };
  await page.reload();
  const panel = await open(page);
  await expect(panel).toContainText('Stretch after lunch');
  await expect(panel).toContainText(`0 12 1 ${month} *`);
  await expect(panel).toContainText('frigga');
  await panel.getByRole('button', {name: 'Dismiss Habit reminder'}).click();
  await expect.poll(async () => (await jobs()).proposals.length).toBe(1);
  const second = await page.context().newPage();
  await second.goto('/v2/chat');
  const stale = await open(second);
  const accept = panel.getByRole('button', {name: 'Accept Reminder', exact: true});
  page.once('dialog', dialog => dialog.dismiss());
  await accept.click();
  expect((await jobs()).jobs).toHaveLength(before.jobs.length);
  page.once('dialog', dialog => dialog.accept());
  await accept.click();
  await expect.poll(async () => (await jobs()).proposals.length).toBe(0);
  second.once('dialog', dialog => dialog.accept());
  await stale.getByRole('button', {name: 'Accept Reminder', exact: true}).click();
  await expect(stale.getByRole('status')).toContainText('Already scheduled');
  const after = await jobs();
  expect(after.jobs).toHaveLength(before.jobs.length + 1);
  const job = after.jobs.find((j: {action: {message?: string}}) => j.action.message === 'Stretch after lunch');
  expect(job.options.deliver).toEqual([]);
  expect(job.attempts).toBe(0);
  expect(after.requests.some((r: {job_id: string}) => r.job_id === job.id)).toBe(false);
  await second.close();
  const current = async () => (await jobs()).jobs.find((j: {id: string}) => j.id === job.id);
  const confirm = async (name: string) => {
    page.once('dialog', dialog => dialog.accept());
    await panel.getByRole('button', {name, exact: true}).click();
  };
  await page.reload();
  await to(page).selectOption('frigga');
  await propose(`edit for job ${job.id}`, `pause for job ${job.id}`);
  expect((await current()).action.message).toBe('Stretch after lunch');
  await open(page);
  await expect(panel).toContainText('Stretch after lunch');
  await expect(panel).toContainText('Walk around the block');
  await confirm('Apply changes to Reminder');
  await expect.poll(async () => (await current()).name).toBe('Afternoon walk');
  const conflict = page.waitForResponse(r => r.url().includes('/api/jobs/proposals/') && r.status() === 409);
  await confirm('Pause Reminder');
  await conflict;
  expect((await current()).paused_reason).toBeFalsy();
  await panel.getByRole('button', {name: 'Dismiss Reminder', exact: true}).click();
  await expect.poll(async () => (await jobs()).change_proposals.length).toBe(0);
  await page.reload();
  await to(page).selectOption('frigga');
  await propose(`pause_again for job ${job.id}`);
  await open(page);
  await confirm('Pause Afternoon walk');
  await expect.poll(async () => (await current()).paused_reason).toBeTruthy();
  expect((await current()).action.message).toBe('Walk around the block');
  expect((await current()).options.deliver).toEqual([]);
  expect((await current()).attempts).toBe(0);
  expect((await routing(page)).cloud.count).toBe(cloud);
  expect((await page.request.delete('/api/jobs/' + job.id, {headers: adminHeaders})).ok()).toBeTruthy();
});

test('older job attempts stay reachable when another run arrives', async ({page}) => {
  test.setTimeout(180_000);
  await page.context().route('**/*', route =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  const name = 'History ' + randomUUID();
  const created = await page.request.post('/api/jobs', {headers: adminHeaders, data: {
    name, schedule_text: '0 12 1 1 *', action: {type: 'remind', message: 'Synthetic history trial'},
    options: {deliver: []}, first_run: false,
  }});
  expect(created.status()).toBe(201);
  const id = (await created.json()).job.id;
  const path = '/api/jobs/' + id;
  const read = async () => {
    const response = await page.request.get(path + '/runs', {headers: adminHeaders});
    expect(response.ok()).toBeTruthy();
    return (await response.json()).runs as {id: number; status: string}[];
  };
  const run = async (count: number) => {
    const submitted = await page.request.post(path + '/run', {headers: adminHeaders});
    expect(submitted.ok()).toBeTruthy();
    await expect.poll(async () => {
      const rows = await read();
      return rows.length === count && rows[0].status === 'ok';
    }, {timeout: 30_000}).toBe(true);
  };
  try {
    for (let n = 1; n <= 6; n++) await run(n);
    const first = await read();
    await page.goto('/v2/chat');
    await page.getByRole('button', {name: 'Options', exact: true}).click();
    await page.getByRole('button', {name: 'Scheduled jobs', exact: true}).click();
    await page.getByRole('button', {name: 'Delete ' + name, exact: true}).locator('..').getByTitle('attempts').click();
    const region = page.getByRole('region', {name: 'job attempts ' + id});
    const ids = async () => ((await region.innerText()).match(/#\d+/g) || []).map(s => Number(s.slice(1)));
    await expect.poll(ids).toEqual(first.slice(0, 5).map(r => r.id));
    await run(7);
    await region.getByRole('button', {name: 'Older attempts'}).click();
    await expect.poll(ids).toEqual(first.map(r => r.id));
    await region.getByRole('button', {name: 'Refresh attempts'}).click();
    await expect.poll(async () => (await ids())[0]).toBe((await read())[0].id);
  } finally {
    expect((await page.request.delete(path, {headers: adminHeaders})).ok()).toBeTruthy();
  }
});

test('job readiness protects the last attempt until delivery is repaired', async ({page}) => {
  await page.context().route('**/*', route =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  const name = 'Readiness ' + randomUUID();
  const created = await page.request.post('/api/jobs', {headers: adminHeaders, data: {
    name, schedule_text: '0 12 1 1 *', first_run: false,
    action: {type: 'ask', agent: 'frigga', prompt: 'Answer this synthetic scheduled question.'},
    options: {repeat: 1, deliver: ['unconfigured']},
  }});
  expect(created.status()).toBe(201);
  const id = (await created.json()).job.id;
  const path = '/api/jobs/' + id;
  const job = async () => {
    const response = await page.request.get('/api/jobs', {headers: adminHeaders});
    expect(response.ok()).toBeTruthy();
    return (await response.json()).jobs.find((j: {id: string}) => j.id === id);
  };
  try {
    await page.goto('/v2/chat');
    await page.getByRole('button', {name: 'Options', exact: true}).click();
    await page.getByRole('button', {name: 'Scheduled jobs', exact: true}).click();
    const checks = page.getByRole('region', {name: 'Scheduled job readiness'});
    await expect(checks).toContainText(name);
    await expect(checks).toContainText("channel 'unconfigured' is not connected");
    const before = await routing(page);
    const controls = page.getByRole('button', {name: 'Delete ' + name, exact: true}).locator('..');
    await controls.getByTitle('run now').click();
    await expect.poll(job, {timeout: 30_000}).toMatchObject({attempts: 0, runnable: false, last_status: 'failed'});
    const blocked = await routing(page);
    expect([blocked.local.count, blocked.cloud.count]).toEqual([before.local.count, before.cloud.count]);
    await checks.getByRole('button', {name: 'Recheck job readiness'}).click();
    await expect(controls.getByTitle('resume')).toBeVisible();
    await controls.getByTitle('edit name or schedule').click();
    await page.getByLabel('delivery mode', {exact: true}).selectOption('history');
    const saved = page.waitForResponse(r => new URL(r.url()).pathname === path && r.request().method() === 'PATCH');
    await page.getByRole('button', {name: 'save', exact: true}).click();
    expect((await saved).ok()).toBeTruthy();
    await expect(checks).toContainText('Snapshot at last check');
    await expect(checks).not.toContainText("channel 'unconfigured' is not connected");
    expect((await job()).paused_reason).toBeTruthy();
    await controls.getByTitle('resume').click();
    await expect(controls.getByTitle('pause')).toBeVisible();
    await controls.getByTitle('run now').click();
    await expect.poll(job, {timeout: 30_000}).toMatchObject({attempts: 1, runnable: false, last_status: 'ok'});
    const after = await routing(page);
    expect(after.local.count).toBeGreaterThan(before.local.count);
    expect(after.cloud.count).toBe(before.cloud.count);
  } finally {
    expect((await page.request.delete(path, {headers: adminHeaders})).ok()).toBeTruthy();
  }
});

test('a lost incident acknowledgement leaves the real job paused until resume', async ({page}) => {
  await page.context().route('**/*', route =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  const name = 'Missing destination ' + randomUUID();
  const created = await page.request.post('/api/jobs', {headers: adminHeaders, data: {
    name, schedule_text: '0 12 1 1 *', first_run: false,
    action: {type: 'remind', message: 'Synthetic incident trial', channel: 'unconfigured'},
  }});
  expect(created.status()).toBe(201);
  const id = (await created.json()).job.id;
  const path = '/api/jobs/' + id;
  const read = async (url: string) => {
    const response = await page.request.get(url, {headers: adminHeaders});
    expect(response.ok()).toBeTruthy();
    return response.json();
  };
  const incidents = async () => (await read('/api/jobs/incidents?job_id=' + id)).incidents;
  try {
    for (let n = 1; n <= 3; n++) {
      expect((await page.request.post(path + '/run', {headers: adminHeaders})).ok()).toBeTruthy();
      await expect.poll(incidents, {timeout: 30_000}).toMatchObject([{occurrences: n}]);
    }
    const [incident] = await incidents();
    await page.goto('/v2/chat');
    const open = async () => {
      await page.getByRole('button', {name: 'Options', exact: true}).click();
      await page.getByRole('button', {name: 'Scheduled jobs', exact: true}).click();
      await page.getByRole('button', {name: 'incidents', exact: true}).click();
    };
    await open();
    const job = page.getByRole('button', {name: 'Delete ' + name, exact: true}).locator('..');
    await expect(job.getByTitle('resume')).toBeVisible();
    const region = page.getByRole('region', {name: 'job incidents'});
    await expect(region).toContainText(name);
    await expect(region).toContainText(incident.safe_error);
    await expect(region).toContainText('occurrences: 3');
    const ack = region.getByRole('button', {name: 'ack incident #' + incident.id, exact: true});
    let writes = 0;
    await page.route('**/api/jobs/incidents/' + incident.id + '/ack', async route => {
      writes++;
      expect((await route.fetch()).ok()).toBeTruthy();
      await route.abort('failed');
    });
    await ack.click();
    await expect(region).toContainText('closed');
    await expect(ack).toHaveCount(0);
    expect(await incidents()).toMatchObject([{state: 'closed', occurrences: 3}]);
    expect((await read('/api/jobs')).jobs).toContainEqual(expect.objectContaining({id, runnable: false}));
    expect(writes).toBe(1);
    await page.reload();
    await open();
    await expect(region).toContainText('closed');
    await expect(ack).toHaveCount(0);
    await job.getByTitle('resume').click();
    await expect(ack).toBeVisible();
    expect(await incidents()).toMatchObject([{state: 'detected', occurrences: 3}]);
    expect((await read(path + '/runs')).runs).toHaveLength(3);
  } finally {
    expect((await page.request.delete(path, {headers: adminHeaders})).ok()).toBeTruthy();
  }
});

test('scheduler diagnostics in Chat reflect actual callbacks and survive a reload', async ({page}) => {
  await page.context().route('**/*', route =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  await page.goto('/v2/chat');
  const open = async () => {
    await page.getByRole('button', {name: 'Options', exact: true}).click();
    await page.getByRole('button', {name: 'Scheduled jobs', exact: true}).click();
  };
  const read = async () => {
    const response = await page.request.get('/api/jobs', {headers: adminHeaders});
    expect(response.ok()).toBeTruthy();
    return (await response.json()).scheduler;
  };
  await expect.poll(async () => (await read()).pulse.state).toBe('fresh');
  const first = await read();
  expect(first.pulse.pid).toBeGreaterThan(0);
  expect(first.recovery.scan).toBe('complete');
  await open();
  const panel = page.getByRole('region', {name: 'Scheduler diagnostics'});
  await expect(panel).toContainText(String(first.pulse.pid));
  await expect.poll(async () => Date.parse((await read()).pulse.last_at),
    {timeout: 45_000, intervals: [1000]}).toBeGreaterThan(Date.parse(first.pulse.last_at));
  const refresh = page.waitForResponse(r => r.request().method() === 'GET' && new URL(r.url()).pathname === '/api/jobs');
  await panel.getByRole('button', {name: 'Refresh scheduler status'}).click();
  const {scheduler} = await (await refresh).json();
  await expect(panel).toContainText(scheduler.pulse.last_at);
  await page.reload();
  await open();
  await expect(panel).toContainText(String(first.pulse.pid));
  await expect(panel).toContainText('Recovery scan complete');
});

test('scheduled jobs in Chat preserve the draft through a reminder lifecycle', async ({page}) => {
  await page.context().route('**/*', route =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
  await page.goto('/v2/chat');
  const draft = 'Keep this unsent ' + randomUUID();
  await field(page).fill(draft);
  const sends: string[] = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname === '/chat/stream') sends.push(request.method());
  });
  const button = (name: string) => page.getByRole('button', {name, exact: true});
  await button('Options').click();
  await button('Scheduled jobs').click();
  await button('custom job').click();
  await button('Cancel creation').click();
  await button('Habit reminder').click();
  await page.getByLabel('habit', {exact: true}).fill('Stretch');
  await page.getByLabel('when', {exact: true}).fill('0 12 1 1 *');
  const created = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/jobs');
  await button('arm').click();
  const response = await created;
  expect(response.status()).toBe(201);
  const {job, first_run} = await response.json();
  expect(first_run).toBeNull();
  const state = async () => {
    const reply = await page.request.get('/api/jobs', {headers: adminHeaders});
    expect(reply.ok()).toBeTruthy();
    return (await reply.json()).jobs.find((j: {id: string}) => j.id === job.id) ?? null;
  };
  await page.getByTitle('pause', {exact: true}).click();
  await page.getByTitle('resume', {exact: true}).waitFor();
  await page.getByTitle('edit name or schedule').click();
  const name = 'Stretch ' + randomUUID();
  await page.getByLabel('name for ' + job.id).fill(name);
  await page.getByLabel('when for ' + job.id).fill('0 13 1 1 *');
  await button('save').click();
  await expect.poll(state).toMatchObject({name, schedule_text: '0 13 1 1 *', paused_reason: expect.any(String)});
  await page.getByTitle('resume', {exact: true}).click();
  await page.getByTitle('pause', {exact: true}).waitFor();
  expect((await state()).paused_reason).toBeFalsy();
  page.once('dialog', dialog => dialog.accept());
  await button('Delete ' + name).click();
  await expect.poll(state).toBeNull();
  await page.keyboard.press('Escape');
  await expect(field(page)).toHaveValue(draft);
  await expect(page.getByRole('dialog', {name: 'Scheduled jobs'})).toHaveCount(0);
  await expect(button('Options')).toBeFocused();
  expect(sends).toEqual([]);
  await page.reload();
  await button('Options').click();
  await button('Scheduled jobs').click();
  await expect(button('Habit reminder')).toBeVisible();
  await expect(button('Delete ' + name)).toHaveCount(0);
});

for (const deleted of [false, true]) {
  const outcome = deleted ? 'after deletion' : 'after reload';
  test(`scheduled jobs in Chat recover a lost creation reply ${outcome}`, async ({page}) => {
    // Exercise the one-pending-key path used by browsers without a secure-context digest.
    if (deleted) await page.addInitScript(() => Object.defineProperty(crypto, 'subtle', {value: undefined}));
    await page.context().route('**/*', route =>
      new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort());
    await page.goto('/v2/chat');
    const habit = 'Private reminder ' + randomUUID();
    const when = `0 12 1 ${(new Date().getUTCMonth() + 6) % 12 + 1} *`;
    const button = (name: string) => page.getByRole('button', {name, exact: true});
    const prepare = async () => {
      await button('Options').click();
      await button('Scheduled jobs').click();
      await button('Habit reminder').click();
      await page.getByLabel('habit', {exact: true}).fill(habit);
      await page.getByLabel('when', {exact: true}).fill(when);
    };
    await prepare();
    const path = new URL('/api/jobs', page.url()).href;
    const keys: (string | null)[] = [];
    let original = '';
    await page.route(path, async route => {
      if (route.request().method() !== 'POST') return route.fallback();
      keys.push(await route.request().headerValue('Idempotency-Key'));
      if (keys.length > 1) return route.fallback();
      // Let the real hub commit. Only the return trip fails.
      const response = await route.fetch();
      expect(response.status()).toBe(201);
      original = (await response.json()).job.id;
      await route.abort('failed');
    });
    const lost = page.waitForEvent('requestfailed', r => r.url() === path && r.method() === 'POST');
    await button('arm').click();
    await lost;
    expect(original).toBeTruthy();
    await expect(page.getByText(/Outcome unknown/)).toBeVisible();
    if (deleted) {
      const removed = await page.request.delete(path + '/' + original, {headers: adminHeaders});
      expect(removed.ok()).toBeTruthy();
    }
    expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toContain(habit);
    await page.reload();
    await prepare();
    const retried = page.waitForResponse(r => r.url() === path && r.request().method() === 'POST');
    await button('arm').click();
    const replay = await retried;
    const matchingIds = async (): Promise<string[]> => {
      const list = await page.request.get(path, {headers: adminHeaders});
      expect(list.ok()).toBeTruthy();
      return (await list.json()).jobs
        .filter((job: {action: {message?: string}}) => job.action.message === habit)
        .map((job: {id: string}) => job.id);
    };
    try {
      expect(await matchingIds()).toEqual(deleted ? [] : [original]);
      expect(keys[0]).toBeTruthy();
      expect(keys).toEqual([keys[0], keys[0]]);
      if (deleted) {
        expect(replay.status()).toBe(409);
        expect(await replay.json()).toMatchObject({error: 'job_creation_deleted', job_id: original});
        await button('start a new creation').click();
        expect(await matchingIds()).toEqual([]);
        const fresh = page.waitForResponse(r => r.url() === path && r.request().method() === 'POST');
        await button('arm').click();
        expect((await fresh).status()).toBe(201);
        expect(keys[2]).toBeTruthy();
        expect(keys[2]).not.toBe(keys[0]);
        const ids = await matchingIds();
        expect(ids).toHaveLength(1);
        expect(ids[0]).not.toBe(original);
      } else {
        expect(replay.status()).toBe(200);
        expect(await replay.json()).toMatchObject({replayed: true, job: {id: original}, first_run: null});
        await expect(page.getByText('confirmed · existing job ' + original, {exact: false})).toBeVisible();
      }
    } finally {
      for (const id of await matchingIds()) await page.request.delete(path + '/' + id, {headers: adminHeaders});
    }
  });
}

test('daily cloud spend reconciles a reported turn and stops the next cloud call while local Chat works', async ({page}) => {
  const headers = adminHeaders;
  const report = async () => {
    const response = await page.request.get('/api/llm/daily-spend', {headers});
    expect(response.status(), await response.text()).toBe(200);
    return response.json();
  };
  const limit = async (value: number) => {
    const saved = await page.request.put('/api/admin/settings/llm', {headers, data:{values:{daily_cost_cap_usd:value}}});
    expect(saved.status(), await saved.text()).toBe(200);
    await expect.poll(async () => (await report()).cap_usd, {timeout:30000}).toBe(value);
  };
  const comparison = '17.284193';
  const leaks: string[] = [];
  await page.context().route('**/*', route => {
    const request = route.request();
    if ((request.url() + (request.postData() || '')).includes(comparison)) leaks.push(request.method());
    return new URL(request.url()).hostname === '127.0.0.1' ? route.continue() : route.abort();
  });
  const initial = await report();
  expect(initial.cap_usd).toBe(0);
  const setup = await page.request.put('/api/admin/integrations/model.gemini/key', {
    headers, data:{value:'fixture-synthetic-key', acknowledge_training:true},
  });
  expect(setup.status(), await setup.text()).toBe(200);
  await page.goto('/v2/chat');
  await ask(page, '/new');
  await to(page).selectOption('athena');
  await ask(page, 'Synthetic first metered question.');
  const before = (await routing(page)).cloud.count;
  expect(before).toBeGreaterThan(0);
  await expect.poll(async () => (await report()).today_usd).toBeGreaterThan(initial.today_usd);
  const paid = await report();
  type Meter = {route:string; model:string; locality:string; provider_usage_calls:number; input_tokens:number; output_tokens:number};
  const charged = paid.rows.find((row:Meter) => row.locality === 'cloud' && row.provider_usage_calls > 0);
  expect(charged).toBeDefined();
  const previous = initial.rows.find((row:Meter) => row.route === charged.route && row.model === charged.model);
  expect(charged.input_tokens - (previous?.input_tokens || 0)).toBe(18);
  expect(charged.output_tokens - (previous?.output_tokens || 0)).toBe(10);
  try {
    const settings = await page.context().newPage();
    await settings.goto('/v2/console/provider-quota');
    await settings.getByRole('link', {name:'Change in Settings'}).click();
    await expect(settings.getByLabel('search settings')).toHaveValue('llm.daily_cost_cap_usd');
    await settings.locator('input[type="number"]:visible').fill(String(paid.today_usd));
    await settings.getByRole('button', {name:/save 1 change/i}).click();
    await expect.poll(async () => (await report()).cap_usd, {timeout:30000}).toBe(paid.today_usd);
    await settings.close();
    expect((await report()).cap_reached).toBe(true);
    await ask(page, 'Synthetic request blocked at the daily limit.');
    expect((await routing(page)).cloud.count).toBe(before);
    await to(page).selectOption('frigga');
    const local = await ask(page, 'Synthetic local question after reaching the cap.');
    expect(local.end.model_calls?.length).toBeGreaterThan(0);
    expect((await routing(page)).cloud.count).toBe(before);
    await page.goto('/v2/console/provider-quota');
    const panel = page.getByRole('region', {name:'Daily spend'});
    await expect(panel).toBeVisible();
    await expect(panel).toContainText(/reached/i);
    const actual = panel.getByRole('spinbutton');
    await actual.fill(comparison);
    await expect(panel).toContainText(/above/i);
    expect(await page.evaluate(value => [localStorage, sessionStorage].some(store =>
      Object.values(store).some(item => String(item).includes(value))), comparison)).toBe(false);
    await page.reload();
    await expect(actual).toHaveValue('');
    expect(leaks).toEqual([]);
  } finally { await limit(0); }
});
