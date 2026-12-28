// @ts-nocheck
/* CREATIVE panel — the P4 planner + the P3 market brief. fetch is mocked (same idiom as
   coach.test.tsx) so the REAL api/client path runs: that is what proves the refusal branch
   is live, because apiPost's failMutation is what attaches `err.body` to the throw that the
   panel's onErr renders verbatim.

   The three claims these tests defend, in order of how badly they would mislead an operator:
     · a platform the backend DISCARDED is never shown as planned (the picked-vs-returned diff)
     · a 4xx renders as a refusal with the backend's own words, never as an empty result
     · a missing market number is "no quote" / "no positions priced", never 0             */
import { describe, it, expect, vi } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { CreativePanel } from './creative';

const DISCLAIMER = 'Informational only — not financial advice. Figures derive from the data '
  + 'you provided; verify independently. Any trade or transfer requires your explicit approval.';

/** Route mock: {'<path fragment>': {body, status?}}. An unmocked path answers 404 loudly. */
const routes = (map) => {
  const fn = vi.fn().mockImplementation((url) => {
    const key = Object.keys(map).find((k) => String(url).includes(k));
    if (!key) {
      return Promise.resolve({ ok: false, status: 404, json: async () => ({ detail: `no mock for ${url}` }) });
    }
    const v = map[key];
    const status = v.status || 200;
    return Promise.resolve({ ok: status < 400, status, json: async () => v.body });
  });
  global.fetch = fn;
  return fn;
};
const bodyOf = (fn, path) => JSON.parse(fn.mock.calls.find((c) => String(c[0]).includes(path))[1].body);

const SAVED = (watches) => ({ body: { watches, stats: { total: watches.length, with_low: 0, with_high: 0 } } });

const STAGES = [
  { id: 'script', title: 'Script & beats', kind: 'creative.draft', generator: 'llm', inputs: [], generated: false },
  { id: 'image_prompts', title: 'Image prompts', kind: 'creative.draft', generator: 'llm', inputs: ['<script>'], generated: false },
  { id: 'render', title: 'Render frames/clips', kind: 'creative.plan', generator: 'media_gen', inputs: ['<image_prompts>'], generated: false },
  { id: 'assemble', title: 'Assemble cut', kind: 'creative.draft', generator: 'editor', inputs: ['<render>'], generated: false },
  { id: 'export', title: 'Export packs', kind: 'creative.draft', generator: 'exporter', inputs: ['<assemble>'], generated: false },
];
const README_PACK = {
  target: 'readme', filename: 'nerva-launch-readme.png', aspect: '16:9', width: 1200,
  height: 630, format: 'png', caption_kind: 'markdown-embed', max_seconds: 0, generated: false,
};

describe('CreativePanel — the planner never claims to have generated anything', () => {
  it('names the platforms the backend DROPPED and the one it SUBSTITUTED', async () => {
    const fn = routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/creative/plan': {
        body: {
          goal: 'nerva launch', format: 'short-video', slug: 'nerva-launch',
          stages: STAGES, exports: [README_PACK],
          provenance: { source_inputs: [], generated: false, note: 'plan only — render/publish are owner-gated' },
        },
      },
    });
    render(<CreativePanel />);

    // the operator asks for youtube + tiktok: readme off, tiktok typed in verbatim
    fireEvent.click(screen.getByLabelText('platform readme'));
    fireEvent.change(screen.getByPlaceholderText('other platform (sent verbatim)'), { target: { value: 'tiktok' } });
    fireEvent.click(screen.getByText('+ platform'));
    fireEvent.change(screen.getByPlaceholderText('goal (what this campaign is for)'), { target: { value: 'nerva launch' } });
    fireEvent.click(screen.getByText('plan'));

    await waitFor(() => expect(screen.getByText(/dropped · youtube, tiktok/)).toBeTruthy());
    expect(screen.getByText(/backend substituted · readme/)).toBeTruthy();

    // what was actually sent — no hardcoded platform list
    expect(bodyOf(fn, '/api/creative/plan').platforms).toEqual(['youtube', 'tiktok']);

    // the standing "nothing was produced" statement + the backend's own provenance note
    expect(screen.getByText('plan only · nothing generated · render and publish are owner-gated')).toBeTruthy();
    expect(screen.getByText(/plan only — render\/publish are owner-gated/)).toBeTruthy();
    // 5 stages + 1 export pack, each carrying generated:false read off the response
    expect(screen.getAllByText('not generated').length).toBe(6);
    // stage[0] had no inputs — that is stated, not left blank
    expect(screen.getByText(/script · no source inputs/)).toBeTruthy();
    // readme's max_seconds 0 is "not a timed medium", never "max 0s"
    expect(screen.getByText(/still image · not timed/)).toBeTruthy();
    expect(screen.queryByText(/max 0s/)).toBeNull();
  });

  it('plans the storyboard of a launch brief and shows its scenes in order with the key message', async () => {
    const cue = { start: 3, end: 7, text: 'Meet Nerva | your house, your model' };
    const fn = routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/creative/plan': {
        body: {
          goal: 'Launch teaser', format: 'short-video', slug: 'launch-teaser', stages: STAGES, exports: [README_PACK],
          provenance: { source_inputs: [], generated: false, note: 'plan only — render/publish are owner-gated' },
          storyboard: {
            runtime_seconds: 7, generated: false,
            assembly: { scenes: [{ id: 'hook', start: 0, end: 3 }, { id: 'reveal', start: 3, end: 7 }], unknown_transitions: [] },
            localization: { tracks: [
              { lang: 'en', needs_translation: false, cues: [cue] }, { lang: 'ro', needs_translation: true, cues: [cue] },
            ] },
          },
        },
      },
    });
    const { container } = render(<CreativePanel />);
    const scenes = screen.getByPlaceholderText(/^storyboard scenes/);

    // a line that is no scene is named here and nothing is sent
    fireEvent.change(scenes, { target: { value: 'hook | 3\nreveal' } });
    fireEvent.click(screen.getByText('plan'));
    expect(screen.getByText(/not sent · scene 2: expected "name \| seconds \| caption"/)).toBeTruthy();
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/creative/plan'))).toBe(false);

    fireEvent.change(scenes, { target: { value: 'hook | 3\nreveal | 4 | Meet Nerva | your house, your model' } });
    fireEvent.change(screen.getByPlaceholderText('caption languages'), { target: { value: 'en, ro' } });
    fireEvent.click(screen.getByText('plan'));
    await waitFor(() => expect(screen.getByText(/STORYBOARD · 7 s/)).toBeTruthy());
    expect(bodyOf(fn, '/api/creative/plan')).toMatchObject({
      scenes: [{ id: 'hook', seconds: 3, caption: '' }, { id: 'reveal', seconds: 4, caption: 'Meet Nerva | your house, your model' }],
      base_lang: 'en', target_langs: ['ro'],
    });
    const shown = container.textContent;
    expect(shown.indexOf('hook')).toBeLessThan(shown.indexOf('reveal'));
    expect(screen.getAllByText('3–7 s · Meet Nerva | your house, your model')).toHaveLength(2);
    expect(screen.getByText(/captions · ro · needs translation/)).toBeTruthy();
  });

  it('shows the linked records of a plan and sends its scenes and its brief with the storyboard', async () => {
    const chain = STAGES.map((stage, i) => ({ id: `teaser:${stage.id}`, stage: stage.id, content_hash: String(i).repeat(64),
      parent_id: i ? `teaser:${STAGES[i - 1].id}` : null, generator: stage.generator, generated: false }));
    const fn = routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/creative/plan': { body: {
        goal: 'Launch teaser', format: 'short-video', slug: 'teaser', stages: STAGES, exports: [README_PACK],
        provenance: { source_inputs: [], generated: false, note: 'plan only', plan_id: 'plan-0123456789abcdef', chain },
        storyboard: { runtime_seconds: 7, generated: false, localization: { tracks: [] }, assembly: { unknown_transitions: [],
          scenes: [{ id: 'hook', seconds: 3, start: 0, end: 3, transition: 'cut' }, { id: 'reveal', seconds: 4, start: 3, end: 7, transition: 'cut' }] } },
      } },
      '/api/creative/render': { body: { renders: [] } },
    });
    render(<CreativePanel />);
    fireEvent.change(screen.getByPlaceholderText('goal (what this campaign is for)'), { target: { value: 'Launch teaser' } });
    fireEvent.change(screen.getByPlaceholderText(/^storyboard scenes/), { target: { value: 'hook | 3\nreveal | 4 | Meet Nerva' } });
    fireEvent.click(screen.getByText('plan'));
    fireEvent.click(await screen.findByText('make a video of these scenes'));
    expect(screen.getByText('image_prompts · 111111111111 ← script')).toBeTruthy();
    expect(screen.getByLabelText('video title').value).toBe('Launch teaser');
    expect(screen.getByLabelText('scene 2 caption').value).toBe('Meet Nerva');
    fireEvent.change(screen.getByLabelText('scene 1 picture or clip'), { target: { value: 'md-aaaaaaaaaaaa' } });
    fireEvent.change(screen.getByLabelText('scene 2 picture or clip'), { target: { value: 'md-bbbbbbbbbbbb' } });
    fireEvent.click(screen.getByText('ask for the video'));
    const sent = () => fn.mock.calls.filter(([url, init]) => String(url).includes('/api/creative/render') && init?.method === 'POST').map(([, init]) => JSON.parse(init.body));
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(sent()[0]).toMatchObject({ title: 'Launch teaser', base_lang: 'en', target_langs: [], brief: bodyOf(fn, '/api/creative/plan'),
      scenes: [{ id: 'hook', seconds: 3, source: 'md-aaaaaaaaaaaa' }, { id: 'reveal', seconds: 4, caption: 'Meet Nerva', source: 'md-bbbbbbbbbbbb' }] });
    // Without the plan the scenes stay, and the video names no plan of somebody else.
    fireEvent.click(screen.getByText('leave the plan out'));
    fireEvent.click(await screen.findByText('ask for the video'));
    await waitFor(() => expect(sent()).toHaveLength(2));
    expect(sent()[1].brief).toBeUndefined();
    expect(sent()[1].scenes).toEqual(sent()[0].scenes);
  });

  it('sends the brief of the plan that is shown while a changed one is still being planned', async () => {
    const shown = { goal: 'First', format: 'short-video', slug: 'first', stages: STAGES, exports: [README_PACK],
      provenance: { source_inputs: [], generated: false, note: 'plan only', plan_id: 'plan-1111111111111111', chain: [] },
      storyboard: { runtime_seconds: 3, generated: false, localization: { tracks: [] },
        assembly: { unknown_transitions: [], scenes: [{ id: 'hook', seconds: 3, start: 0, end: 3, transition: 'cut' }] } } };
    const fn = routes({ '/api/market/watchlist/saved': SAVED([]), '/api/creative/plan': { body: shown }, '/api/creative/render': { body: { renders: [] } } });
    const answer = fn.getMockImplementation();
    let plans = 0;
    fn.mockImplementation((url, init) => (String(url).includes('/api/creative/plan') && ++plans > 1 ? new Promise(() => {}) : answer(url, init)));
    render(<CreativePanel />);
    const goal = screen.getByPlaceholderText('goal (what this campaign is for)');
    fireEvent.change(goal, { target: { value: 'First' } });
    fireEvent.change(screen.getByPlaceholderText(/^storyboard scenes/), { target: { value: 'hook | 3 | Meet Nerva' } });
    fireEvent.click(screen.getByText('plan'));
    await screen.findByText('make a video of these scenes');
    fireEvent.change(goal, { target: { value: 'Second' } });
    fireEvent.click(screen.getByText('plan'));
    await waitFor(() => expect(plans).toBe(2));
    fireEvent.click(screen.getByText('make a video of these scenes'));
    expect(screen.getByLabelText('video title').value).toBe('First');
  });

  it('renders a 422 from /api/creative/plan as a refusal with the pydantic msg intact', async () => {
    routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/creative/plan': {
        status: 422,
        body: { detail: [{ type: 'string_too_long', loc: ['body', 'goal'], msg: 'String should have at most 500 characters' }] },
      },
    });
    render(<CreativePanel />);
    fireEvent.click(screen.getByText('plan'));

    await waitFor(() => expect(screen.getByText(
      'refused · 422 · goal: String should have at most 500 characters',
    )).toBeTruthy());
    // the success branch is NOT taken: no stage, no substitution diff
    expect(screen.queryByText('not generated')).toBeNull();
    expect(screen.queryByText(/backend substituted/)).toBeNull();
  });

  it('renders an empty export-packs answer as a real 200 with no spec, not as an error', async () => {
    routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/creative/export-packs': { body: { packs: [] } },
    });
    const { container } = render(<CreativePanel />);

    fireEvent.click(screen.getByLabelText('target readme'));
    fireEvent.change(screen.getByPlaceholderText('other target (sent verbatim)'), { target: { value: 'tiktok' } });
    fireEvent.click(screen.getByText('+ target'));
    fireEvent.click(screen.getByText('specs'));

    await waitFor(() => expect(screen.getByText(
      /no export spec for tiktok — supported: instagram, readme, youtube/,
    )).toBeTruthy());
    expect(container.textContent).not.toContain('refused');
  });

  it('renders the files of one approved cut, shows what was measured, and prints a refused pack\'s reason', async () => {
    const fn = routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/media/catalog': { body: { enabled: true, items: [
        { id: 'md-0123456789ab', source: 'generated', kind: 'video', prompt: 'a red fox', available: true, backend: 'fal:x' },
        { id: 'md-ffffffffffff', source: 'generated', kind: 'video', prompt: 'export', available: true, backend: 'local:export-pack' },
      ] } },
      '/api/creative/export-packs': { body: { published: false, packs: [
        { ...README_PACK, generated: true, artifact_id: 'md-00000000000a',
          measured: { format: 'png', media_type: 'image/png', width: 1200, height: 630, seconds: null, bytes: 4096 } },
        { target: 'instagram', filename: 'a-instagram.mp4', aspect: '9:16', width: 1080, height: 1920, format: 'mp4',
          caption_kind: 'caption+hashtags', max_seconds: 90, generated: false,
          refused: { code: 'too_long', reason: 'The cut lasts 95 s, and Instagram takes at most 90 s.' } },
      ] } },
    });
    const { container } = render(<CreativePanel />);

    // without a cut nothing is sent
    fireEvent.click(screen.getByText('render files'));
    expect(screen.getByText('not sent · choose an approved cut first')).toBeTruthy();
    expect(fn.mock.calls.some((c) => String(c[0]).includes('export-packs'))).toBe(false);

    // the list offers the generated video, not an earlier export of it
    await waitFor(() => expect(container.querySelectorAll('datalist option').length).toBe(1));
    fireEvent.change(screen.getByLabelText('approved cut'), { target: { value: ' md-0123456789ab ' } });
    fireEvent.click(screen.getByLabelText('target instagram'));
    fireEvent.click(screen.getByText('render files'));

    await waitFor(() => expect(screen.getByText('generated')).toBeTruthy());
    expect(bodyOf(fn, '/api/creative/export-packs')).toEqual({ title: '', targets: ['readme', 'instagram'], cut: 'md-0123456789ab' });
    expect(container.textContent).toContain('measured in the file · 1200×630 · png');
    expect(screen.getByText('Load attachment')).toBeTruthy();
    expect(screen.getByText('instagram refused · The cut lasts 95 s, and Instagram takes at most 90 s.')).toBeTruthy();
    expect(screen.getAllByText('not generated').length).toBe(1);
  });

  it('shows why the hub refused a cut and claims no file', async () => {
    routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/creative/export-packs': { status: 409, body: { reason: 'cut_not_approved', error: 'No approval by a person is on record for this cut.' } },
    });
    render(<CreativePanel />);
    fireEvent.change(screen.getByLabelText('approved cut'), { target: { value: 'md-0123456789ab' } });
    fireEvent.click(screen.getByText('render files'));
    await waitFor(() => expect(screen.getByText(/refused · 409 · No approval by a person is on record/)).toBeTruthy());
    expect(screen.queryByText('generated')).toBeNull();
    expect(screen.getByText('render files')).toBeTruthy();
  });

  it('exports deterministic WebVTT cues via /api/creative/subtitles and rejects malformed cue lines locally', async () => {
    const fn = routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/creative/subtitles': {
        body: {
          format: 'vtt',
          lang: 'ro',
          cue_count: 1,
          content: 'WEBVTT\n\n00:00:00.000 --> 00:00:02.500\nSalut Nerva\n',
          sha256: 'deadbeef1234567890',
        },
      },
    });
    render(<CreativePanel />);

    fireEvent.change(
      screen.getByPlaceholderText(/timed cues — one per line/),
      { target: { value: 'bad-line-without-pipe' } },
    );
    fireEvent.click(screen.getByText('subtitles'));
    expect(screen.getByText(/not sent · line 1: expected "start-end \| text"/)).toBeTruthy();

    fireEvent.click(screen.getByLabelText('subtitle format vtt'));
    fireEvent.change(screen.getByPlaceholderText('lang (en)'), { target: { value: 'ro' } });
    fireEvent.change(
      screen.getByPlaceholderText(/timed cues — one per line/),
      { target: { value: '0-2.5 | Salut Nerva' } },
    );
    fireEvent.click(screen.getByText('subtitles'));

    await waitFor(() => expect(screen.getByText(/00:00:00\.000 --> 00:00:02\.500/)).toBeTruthy());
    expect(bodyOf(fn, '/api/creative/subtitles')).toEqual({
      format: 'vtt',
      lang: 'ro',
      cues: [{ start: 0, end: 2.5, text: 'Salut Nerva' }],
    });
    expect(screen.getByText('1 cue(s)')).toBeTruthy();
  });
});

describe('CreativePanel — what is too long is refused in words, before it is sent', () => {
  const many = (n) => Array.from({ length: n }, (_, i) => `one${i}`);
  const type = (placeholder) => (value) => fireEvent.change(screen.getByPlaceholderText(placeholder), { target: { value } });
  const press = (name) => fireEvent.click(screen.getByText(name));
  const add = (placeholder, button) => () => many(21).forEach((one) => { type(placeholder)(one); press(button); });
  const cut = () => { type('approved cut (catalog id, md-…)')('md-1'); };

  it.each([
    ['inputs', () => type(/^source inputs — one per line/)(many(201).join('\n')), 'plan', 'not sent · at most 200 inputs'],
    ['platforms', add('other platform (sent verbatim)', '+ platform'), 'plan', 'not sent · at most 20 platforms'],
    ['targets', add('other target (sent verbatim)', '+ target'), 'specs', 'not sent · at most 20 targets'],
    ['targets of a cut', () => { add('other target (sent verbatim)', '+ target')(); cut(); }, 'render files', 'not sent · at most 20 targets'],
    ['subtitle lines', () => type(/timed cues — one per line/)(many(2001).join('\n')), 'subtitles', 'not sent · at most 2000 subtitle lines'],
  ])('%s: the limit, and no name of a file or a field of the program', (_what, fill, button, said) => {
    const fn = routes({ '/api/': { body: {} } });
    const { container } = render(<CreativePanel />);
    fill();
    press(button);
    expect(screen.getByText(said)).toBeTruthy();
    expect(container.textContent).not.toMatch(/not sent[^·]*·[^·]*(\.py|max_length|Body)/);
    expect(fn.mock.calls.filter(([, init]) => init?.method === 'POST')).toEqual([]);
  });
});

describe('CreativePanel — the market brief reads the body, not the status', () => {
  const briefBody = (over) => ({
    headline: 'no market data', alerts: [], breached: 0, disclaimer: DISCLAIMER,
    snapshot: { net_worth: 0, positions: [], by_kind: {}, count: 0, disclaimer: DISCLAIMER },
    quotes: { live: false, source: 'provided' },
    ...over,
  });

  it('seeds watches from the saved list and renders a null price as "no quote", never 0', async () => {
    const fn = routes({
      '/api/market/watchlist/saved': SAVED([{ symbol: 'AAPL', low: 240, high: null, note: '' }]),
      '/api/market/brief': {
        body: briefBody({
          headline: '1 watch(es) · 0 breached · net worth 0',
          alerts: [{
            symbol: 'AAPL', price: null, low: 240, high: null, status: 'no_quote',
            breached: false, message: 'AAPL: no quote supplied', note: '', disclaimer: DISCLAIMER,
          }],
        }),
      },
    });
    render(<CreativePanel />);
    await waitFor(() => expect(screen.getByDisplayValue('AAPL')).toBeTruthy());

    fireEvent.click(screen.getByText('brief'));
    await waitFor(() => expect(screen.getByText('no quote')).toBeTruthy());
    // "no quote" is words, so it is not set in the figures' mono (contract §5).
    expect(screen.getByText('no quote').style.fontFamily).toBe('');

    expect(bodyOf(fn, '/api/market/brief').watches).toEqual([{ symbol: 'AAPL', low: 240, high: null, note: '' }]);
    expect(screen.getByText('AAPL: no quote supplied')).toBeTruthy();
    // never a zero standing in for a number nobody measured
    expect(screen.queryByText('0')).toBeNull();
    expect(screen.getByText('no positions priced')).toBeTruthy();
    // the disclaimer is a backend non-negotiable — verbatim, untruncated
    expect(screen.getByText(DISCLAIMER)).toBeTruthy();
  });

  it('prints quotes.degraded.reason VERBATIM when live was requested and the feed was not there', async () => {
    routes({
      '/api/market/watchlist/saved': SAVED([{ symbol: 'AAPL', low: 240, high: null, note: '' }]),
      '/api/market/brief': {
        body: briefBody({
          quotes: {
            live: false, source: 'provided', missing: ['AAPL'],
            degraded: { reason: 'stock-quotes plugin unavailable or disabled', needs: [] },
          },
        }),
      },
    });
    render(<CreativePanel />);
    await waitFor(() => expect(screen.getByDisplayValue('AAPL')).toBeTruthy());

    fireEvent.click(screen.getByLabelText(/fill missing quotes/));
    fireEvent.click(screen.getByText('brief'));

    await waitFor(() => expect(screen.getByText(
      /degraded · stock-quotes plugin unavailable or disabled/,
    )).toBeTruthy());
    expect(screen.getByText('live requested · served from provided quotes')).toBeTruthy();
    expect(screen.getByText(/no price for · AAPL/)).toBeTruthy();
    expect(screen.getByText('quotes · provided')).toBeTruthy();
    expect(screen.queryByText('quotes · live')).toBeNull();
  });

  it('counts the positions the snapshot silently dropped', async () => {
    routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/market/brief': { body: briefBody({}) },
    });
    render(<CreativePanel />);

    fireEvent.click(screen.getByText('+ position'));
    fireEvent.click(screen.getByText('+ position'));
    const syms = screen.getAllByPlaceholderText('position symbol');
    fireEvent.change(syms[0], { target: { value: 'BTC' } });
    fireEvent.change(syms[1], { target: { value: 'VWCE' } });   // both left unpriced
    fireEvent.click(screen.getByText('brief'));

    await waitFor(() => expect(screen.getByText(
      /2 position\(s\) dropped — qty and price must both be numbers; nothing is guessed/,
    )).toBeTruthy());
    expect(screen.getByText('no positions priced')).toBeTruthy();
    // the headline verbatim — it appears in the card sub AND in the result row
    expect(screen.getAllByText('no market data').length).toBeGreaterThan(0);
  });

  it('renders a 403 on the brief as a refusal and clears the previous success', async () => {
    routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/market/brief': {
        body: briefBody({
          headline: '0 watch(es) · 0 breached · net worth 120',
          snapshot: {
            net_worth: 120, count: 1, by_kind: { crypto: 120 }, disclaimer: DISCLAIMER,
            positions: [{ symbol: 'BTC', kind: 'crypto', qty: 2, price: 60, value: 120, weight: 1 }],
          },
        }),
      },
    });
    render(<CreativePanel />);
    fireEvent.click(screen.getByText('+ position'));
    fireEvent.change(screen.getByPlaceholderText('position symbol'), { target: { value: 'BTC' } });
    fireEvent.change(screen.getByPlaceholderText('qty'), { target: { value: '2' } });
    fireEvent.change(screen.getByPlaceholderText('price'), { target: { value: '60' } });
    fireEvent.click(screen.getByText('brief'));
    // 120 shows twice — the net-worth cell and the position's value
    await waitFor(() => expect(screen.getAllByText('120').length).toBe(2));

    routes({
      '/api/market/watchlist/saved': SAVED([]),
      '/api/market/brief': {
        status: 403,
        body: { detail: 'user routes disabled from network — set JARVIS_USER_TOKEN to enable remote access' },
      },
    });
    fireEvent.click(screen.getByText('brief'));

    await waitFor(() => expect(screen.getByText(
      'refused · 403 · user routes disabled from network — set JARVIS_USER_TOKEN to enable remote access',
    )).toBeTruthy());
    expect(screen.queryAllByText('120').length).toBe(0);
  });

  it('says the saved watchlist is unavailable instead of showing an empty editor', async () => {
    routes({ '/api/market/watchlist/saved': { status: 500, body: { error: 'store unreadable' } } });
    render(<CreativePanel />);
    await waitFor(() => expect(screen.getByText(/saved watchlist unavailable/)).toBeTruthy());
  });
});
