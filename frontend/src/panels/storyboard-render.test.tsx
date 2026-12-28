// @ts-nocheck
/* The storyboard render over a mocked fetch: what is sent for each kind of scene, what a refusal says,
   and that a stopped render says why and asks again only when it is told to. */
import { describe, it, expect, vi, afterEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import { StoryboardRender } from './storyboard-render';

const SCENES = [
  { id: 'scene 1', start: 0, end: 2, transition: 'cut', kind: 'picture', media: 'md-aaaaaaaaaaaa', state: 'ready', cost: null, prompt: '' },
  { id: 'scene 2', start: 1.5, end: 6.5, transition: 'dissolve', kind: 'clip', media: '', state: 'declined', cost: { usd: 0.3 }, prompt: 'a red fox runs' },
];
const JOB = {
  id: 'vr-0123456789abcdef', title: 'Launch teaser', created_at: 1798000000, width: 1280, height: 720, seconds: 6.5, state: 'stopped',
  why: 'The clip of scene 2 was declined.', can_continue: true, clips_cost_usd: 0.3, scenes: SCENES, video: null, captions: [],
};
const MEDIA = { items: [
  { id: 'md-aaaaaaaaaaaa', source: 'generated', available: true, mime: 'image/png', prompt: 'a red square' },
  { id: 'md-bbbbbbbbbbbb', source: 'generated', available: true, mime: 'video/mp4', prompt: 'a fox' },
] };

const hub = (answers) => {
  const fn = vi.fn().mockImplementation((url, init) => {
    const method = init?.method || 'GET';
    const [status, body] = answers(method, String(url)) || [404, { detail: `no mock for ${method} ${url}` }];
    return Promise.resolve({ ok: status < 400, status, json: async () => body });
  });
  global.fetch = fn;
  return fn;
};
const posts = (fn) => fn.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url, init]) => [String(url), JSON.parse(init.body)]);
const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

afterEach(() => vi.useRealTimers());

describe('StoryboardRender', () => {
  it('sends each scene with what it shows, and the transition into it', async () => {
    const fn = hub((method, url) => (url.includes('/api/media/catalog') ? [200, MEDIA]
      : method === 'POST' ? [202, JOB] : [200, { renders: [] }]));
    render(<StoryboardRender />);
    type('video title', 'Launch teaser');
    type('shape of the video', '9:16');
    type('scene 1 picture or clip', 'md-aaaaaaaaaaaa');
    type('scene 1 seconds', '2');
    type('scene 1 caption', 'Meet Nerva');
    fireEvent.click(screen.getByText('+ scene'));
    type('scene 2 shows', 'words');
    type('scene 2 words', 'a red fox runs');
    type('scene 2 pictures to follow', 'md-aaaaaaaaaaaa, md-cccccccccccc');
    type('scene 2 seconds', '5');
    type('transition into scene 2', 'dissolve');
    expect(screen.queryByLabelText('transition into scene 1')).toBeNull();
    fireEvent.click(screen.getByText('ask for the video'));
    await waitFor(() => expect(posts(fn)).toHaveLength(1));
    expect(posts(fn)[0][0]).toContain('/api/creative/render');
    expect(posts(fn)[0][1]).toEqual({
      title: 'Launch teaser', aspect: '9:16', scenes: [
        { seconds: 2, caption: 'Meet Nerva', transition: 'cut', source: 'md-aaaaaaaaaaaa' },
        { seconds: 5, caption: '', transition: 'dissolve', prompt: 'a red fox runs', image: '', model: '', references: ['md-aaaaaaaaaaaa', 'md-cccccccccccc'] },
      ],
    });
  });

  it('shows the refusal of the hub in its own words, and sends no scene without a length', async () => {
    const refusal = "The renderer cannot make the transition 'spiral'.";
    const fn = hub((method, url) => (url.includes('/api/media/catalog') ? [200, MEDIA]
      : method === 'POST' ? [422, { error: refusal, reason: 'transition_unsupported' }] : [200, { renders: [] }]));
    render(<StoryboardRender />);
    type('scene 1 seconds', 'soon');
    fireEvent.click(screen.getByText('ask for the video'));
    expect(screen.getByRole('alert').textContent).toBe('Scene 1 needs a length in seconds.');
    expect(posts(fn)).toEqual([]);
    type('scene 1 seconds', '3');
    fireEvent.click(screen.getByText('ask for the video'));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(refusal));
  });

  it('says why a render stopped and asks again only when Continue is pressed', async () => {
    const fn = hub((method, url) => (url.includes('/api/media/catalog') ? [200, MEDIA] : method === 'POST' ? [202, JOB] : [200, { renders: [JOB] }]));
    render(<StoryboardRender />);
    const shown = within(await screen.findByRole('group', { name: 'render Launch teaser' }));
    expect(shown.getByRole('status').textContent).toBe('The clip of scene 2 was declined.');
    expect(shown.getByText(/scene 2 · 1.5–6.5 s · dissolve · “a red fox runs” · declined · up to \$0.30/)).toBeTruthy();
    expect(posts(fn)).toEqual([]);
    fireEvent.click(shown.getByText('Continue'));
    await waitFor(() => expect(posts(fn).map(([url]) => url)).toEqual([expect.stringContaining('/api/creative/render/vr-0123456789abcdef/continue')]));
  });

  it('says which stages no longer match the plan, and reads the files only when asked', async () => {
    const stage = (title, matches) => ({ stage: title, title, matches });
    const origin = { plan_id: 'plan-0123456789abcdef', goal: 'Launch teaser', matches: true, files: null, video: null,
      stages: [stage('Script & beats', true), stage('Assemble cut', true)] };
    const job = { ...JOB, state: 'done', why: '', can_continue: false, provenance: origin };
    let one = { ...job, provenance: { ...origin, video: true, files: [{ scene: 'hook', media: 'md-aaaaaaaaaaaa', matches: true }] } };
    const fn = hub((_method, url) => (url.includes('/api/media/catalog') ? [200, MEDIA] : url.includes('/api/creative/render/vr-') ? [200, one] : [200, { renders: [job] }]));
    render(<StoryboardRender />);
    const shown = within(await screen.findByRole('group', { name: 'where it comes from' }));
    expect(shown.getByText('plan-0123456789abcdef')).toBeTruthy();
    expect(shown.getByText('each stage matches the plan')).toBeTruthy();
    expect(fn.mock.calls.some(([url]) => String(url).includes('/api/creative/render/vr-'))).toBe(false);
    fireEvent.click(shown.getByText('check its files'));
    expect(await shown.findByText('the video and the files of its scenes are the ones it was made with')).toBeTruthy();
    one = { ...job, provenance: { ...origin, matches: false, video: false, files: [{ scene: 'hook', media: 'md-aaaaaaaaaaaa', matches: false }],
      stages: [stage('Script & beats', true), stage('Assemble cut', false)] } };
    fireEvent.click(shown.getByText('check its files'));
    expect(await shown.findByText('no longer matches the plan: Assemble cut')).toBeTruthy();
    expect(shown.getByText('the file of hook (md-aaaaaaaaaaaa) is gone or another one')).toBeTruthy();
    expect(shown.getByText('the video is gone from the media store or is another file')).toBeTruthy();
    expect(shown.queryByText('each stage matches the plan')).toBeNull();
  });

  it('names each file that is gone when two scenes have one name', async () => {
    const origin = { plan_id: 'plan-0123456789abcdef', goal: '', matches: false, stages: [], video: true,
      files: [{ scene: 'hook', media: 'md-aaaaaaaaaaaa', matches: false }, { scene: 'hook', media: 'md-bbbbbbbbbbbb', matches: false }] };
    hub((_method, url) => (url.includes('/api/media/catalog') ? [200, MEDIA] : [200, { renders: [{ ...JOB, state: 'done', provenance: origin }] }]));
    const said = vi.spyOn(console, 'error').mockImplementation(() => {});
    render(<StoryboardRender />);
    expect(await screen.findByText('the file of hook (md-aaaaaaaaaaaa) is gone or another one')).toBeTruthy();
    expect(screen.getByText('the file of hook (md-bbbbbbbbbbbb) is gone or another one')).toBeTruthy();
    expect(said.mock.calls.filter(([message]) => /same key/.test(String(message)))).toEqual([]);
    said.mockRestore();
  });

  it('looks again while a card waits, and then offers the video', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let done = false;
    const video = { artifact_id: 'md-dddddddddddd', bytes: 1234, seconds: 6.5 };
    hub((_method, url) => (url.includes('/api/media/catalog') ? [200, MEDIA] : [200, { renders: [done
      ? { ...JOB, state: 'done', why: '', can_continue: false, video } : { ...JOB, state: 'waiting_for_your_yes', why: '', can_continue: false }] }]));
    render(<StoryboardRender />);
    expect(await screen.findByText('waits for your yes')).toBeTruthy();
    expect(screen.getByText('Open Decision Inbox').getAttribute('href')).toContain('/v2/console/decision-inbox');
    done = true;
    await vi.advanceTimersByTimeAsync(3100);
    expect(await screen.findByText('done')).toBeTruthy();
    expect(screen.getByText(/md-dddddddddddd/)).toBeTruthy();
    expect(screen.queryByText('Continue')).toBeNull();
  });
});
