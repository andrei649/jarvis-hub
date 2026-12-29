/* STORYBOARD RENDER (H516): the scenes of a storyboard become one video on this computer.
   POST /api/creative/render checks them and asks; every yes is given in the Decision Inbox, one for each
   clip a service has to make and one for the render. This panel approves nothing and says what each
   scene waits for, in the hub's words when it was refused. The scenes can come from a plan of the
   Creative page: the video then names that plan, and the hub says which stages still match it. */
import React, { useEffect, useState } from 'react';
import { useApi, arr, note, Row, Tag, act, inpS, taS } from '../panel-kit';
import { apiGet } from '../api/client';
import { IDENT, LABEL } from '../theme/type';
import { appUrl } from '../base-path';
import { showDateTime } from '../clock';
import { BinaryCard } from './binary-artifacts';

type Scene = {
  from: 'media' | 'words'; media: string; words: string; image: string; follow: string; model: string;
  seconds: string; transition: string; caption: string; id?: string;
};
/** A plan of the Creative page: its name, what it was asked with, and its scenes. */
export type PlannedStoryboard = { planId: string; brief: any; scenes: { id: string; seconds: number; transition: string; caption: string }[] };
const TRANSITIONS: [string, string][] = [
  ['cut', 'cut'], ['dissolve', 'dissolve, 0.5 s'], ['fade', 'fade, 1 s'], ['fadeblack', 'fade through black, 1 s'],
  ['wipe', 'wipe, 0.5 s'], ['slide', 'slide, 0.5 s'],
];
const SHAPES = [['16:9', 'wide'], ['9:16', 'tall'], ['1:1', 'square']];
const EMPTY: Scene = { from: 'media', media: '', words: '', image: '', follow: '', model: '', seconds: '4', transition: 'cut', caption: '' };
const STATE: Record<string, string> = {
  waiting_for_clips: 'waits for its clips', clips_ready: 'its clips are ready', waiting_for_your_yes: 'waits for your yes',
  rendering: 'is being rendered', done: 'done', stopped: 'stopped',
};
const SCENE: Record<string, string> = {
  ready: 'ready', waiting: 'the clip waits for your yes', making: 'the clip is being made', declined: 'declined',
  expired: 'waited too long for an answer', failed: 'failed', not_asked: 'not asked for yet',
};
const BUSY = new Set(['waiting_for_clips', 'waiting_for_your_yes', 'rendering']);
const LOOK_MS = 3000;
const small = { ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', padding: '3px 0', lineHeight: 1.5 };
const line = { display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' as const, padding: '3px 0' };

const said = (err: any): string => {
  const detail = err?.body?.detail;
  return String(err?.body?.error || (Array.isArray(detail) ? detail.map((row: any) => row?.msg).join('; ') : detail)
    || err?.message || 'The hub does not answer.');
};

/* Which stages of the plan still match. The files are read only when asked, one after the other. */
function WhereFrom({ job }: { job: any }) {
  const [read, setRead] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const from = read || job.provenance;
  if (!from?.plan_id) return null;
  const changed = arr(from, 'stages').filter((stage: any) => !stage.matches).map((stage: any) => String(stage.title));
  const files = arr(from, 'files').filter((file: any) => !file.matches);
  const check = async () => {
    setBusy(true); setError('');
    try {
      setRead((await apiGet<any>(`/api/creative/render/${encodeURIComponent(String(job.id))}`)).provenance);
    } catch (err) { setRead(null); setError(said(err)); }
    setBusy(false);
  };
  return (
    <div role="group" aria-label="where it comes from" style={small}>
      <div>
        from <span style={IDENT}>{String(from.plan_id)}</span>{from.goal ? ` · ${String(from.goal)}` : ''}
        {' · '}
        {changed.length > 0
          ? <span style={{ color: 'var(--amber)' }}>no longer matches the plan: {changed.join(', ')}</span>
          : from.matches === false && from.video !== false && files.length === 0
            ? <span style={{ color: 'var(--amber)' }}>the record of the plan was changed</span>
            : <span>each stage matches the plan</span>}
      </div>
      {files.map((file: any, index: number) => (
        <div key={index} style={{ color: 'var(--amber)' }}>the file of {String(file.scene)} ({String(file.media)}) is gone or another one</div>
      ))}
      {from.video === false && <div style={{ color: 'var(--amber)' }}>the video is gone from the media store or is another file</div>}
      {from.video === true && files.length === 0 && <div>the video and the files of its scenes are the ones it was made with</div>}
      {job.state === 'done' && <button className="tool-btn" disabled={busy} onClick={check}>{busy ? 'reading the files…' : 'check its files'}</button>}
      {error && <div role="alert" style={{ color: 'var(--amber)' }}>{error}</div>}
    </div>
  );
}

function Render({ job, onContinue, busy, reload }: { job: any; onContinue: () => void; busy: boolean; reload: () => void }) {
  const video = job.video;
  return (
    <div role="group" aria-label={`render ${job.title}`} style={{ borderTop: '1px solid var(--panel-line)', padding: '6px 0' }}>
      <Row>
        <b>{String(job.title)}</b>
        <span style={small}>{showDateTime(Number(job.created_at) * 1000)} · {job.width}×{job.height} · {job.seconds} s</span>
        <span style={{ marginLeft: 'auto' }}>
          <Tag c={job.state === 'done' ? 'var(--green)' : 'var(--amber)'}>{STATE[job.state] || String(job.state)}</Tag>
        </span>
      </Row>
      {job.why && <div role="status" style={{ ...small, color: 'var(--amber)' }}>{String(job.why)}</div>}
      {arr(job, 'scenes').map((scene: any, index: number) => (
        <div key={index} style={small}>
          {index + 1} · {String(scene.id)} · {scene.start}–{scene.end} s
          {index > 0 && scene.transition !== 'cut' ? ` · ${scene.transition}` : ''}
          {' · '}{scene.media ? `${scene.kind} ${scene.media}` : `“${scene.prompt}”`} · {SCENE[scene.state] || String(scene.state)}
          {scene.cost ? ` · up to $${Number(scene.cost.usd).toFixed(2)}` : ''}
        </div>
      ))}
      <WhereFrom job={job} />
      {job.clips_cost_usd > 0 && <div style={small}>its clips together · up to ${Number(job.clips_cost_usd).toFixed(2)}</div>}
      {(job.state === 'waiting_for_your_yes' || arr(job, 'scenes').some((scene: any) => scene.state === 'waiting')) && (
        <div style={small}><a href={appUrl('/v2/console/decision-inbox')} style={{ color: 'var(--accent-light)' }}>Open Decision Inbox</a></div>
      )}
      {job.can_continue && (
        <div style={line}>
          <button className="tool-btn" disabled={busy} onClick={onContinue}>Continue</button>
          <span style={small}>asks again for what was declined, failed or not asked for; nothing runs without your yes</span>
        </div>
      )}
      {video?.artifact_id && (
        <BinaryCard refresh={reload} item={{
          id: String(video.artifact_id), mime: 'video/mp4', size: Number(video.bytes), agent: 'rendered here', pinned: false,
          filename: `${String(job.title)}.mp4`,
        }} />
      )}
      {arr(job, 'captions').map((track: any) => (
        <details key={String(track.lang)} style={small}>
          <summary>captions · {String(track.lang)}{track.needs_translation ? ' · needs translation' : ''}</summary>
          <pre style={{ whiteSpace: 'pre-wrap', margin: 0 }}>{String(track.srt)}</pre>
        </details>
      ))}
    </div>
  );
}

export function StoryboardRender({ planned = null }: { planned?: PlannedStoryboard | null }) {
  const [title, setTitle] = useState('');
  const [aspect, setAspect] = useState('16:9');
  const [scenes, setScenes] = useState<Scene[]>([{ ...EMPTY }]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [plan, setPlan] = useState<PlannedStoryboard | null>(null);
  useEffect(() => {
    if (!planned) return;
    setPlan(planned); setError('');
    setTitle(String(planned.brief?.goal || '').slice(0, 120));
    setScenes(planned.scenes.map((scene) => ({ ...EMPTY, ...scene, seconds: String(scene.seconds) })));
  }, [planned]);
  const media = useApi('/api/media/catalog?limit=200');
  const renders = useApi('/api/creative/render');
  const jobs = arr(renders.d, 'renders');
  const looking = jobs.some((job: any) => BUSY.has(job?.state));
  const { reload } = renders;
  useEffect(() => {
    if (!looking) return undefined;
    const timer = setInterval(() => { if (!document.hidden) reload(); }, LOOK_MS);
    return () => clearInterval(timer);
  }, [looking, reload]);

  const items = arr(media.d, 'items').filter((item: any) => item?.source === 'generated' && item?.available
    && /^(image\/(png|jpeg|webp)|video\/)/.test(String(item?.mime || '')));
  const pictures = items.filter((item: any) => String(item.mime).startsWith('image/'));
  const change = (index: number, part: Partial<Scene>) =>
    setScenes((all) => all.map((scene, at) => (at === index ? { ...scene, ...part } : scene)));
  const post = (path: string, body: any) => {
    setBusy(true); setError('');
    act(path, body, () => { setBusy(false); reload(); }, (err: any) => { setBusy(false); setError(said(err)); reload(); });
  };
  const ask = () => {
    const wrong = scenes.findIndex((scene) => !(Number(scene.seconds) > 0));
    if (wrong >= 0) { setError(`Scene ${wrong + 1} needs a length in seconds.`); return; }
    post('/api/creative/render', {
      title: title.trim(), aspect,
      ...(plan ? { brief: plan.brief, base_lang: plan.brief.base_lang, target_langs: plan.brief.target_langs } : {}),
      scenes: scenes.map((scene, index) => ({
        ...(scene.id ? { id: scene.id } : {}),
        seconds: Number(scene.seconds), caption: scene.caption.trim(), transition: index ? scene.transition : 'cut',
        ...(scene.from === 'media' ? { source: scene.media.trim() } : {
          prompt: scene.words.trim(), image: scene.image.trim(), model: scene.model.trim(),
          references: scene.follow.split(',').map((id) => id.trim()).filter(Boolean),
        }),
      })),
    });
  };

  return (
    <section aria-label="Render a storyboard">
      <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 12, paddingTop: 7, borderTop: '1px solid var(--panel-line)' }}>
        RENDER A STORYBOARD
      </div>
      <div style={small}>
        Joins pictures and clips into one video, with ffmpeg on this computer. A scene shows something from the media
        gallery, or a clip that a video service makes from your words. Each such clip and the render wait for your yes.
      </div>
      <div style={line}>
        <input style={{ ...inpS, flex: '1 1 180px' }} aria-label="video title" placeholder="title" maxLength={120} value={title}
          onChange={(e) => setTitle(e.target.value)} />
        <select style={inpS} aria-label="shape of the video" value={aspect} onChange={(e) => setAspect(e.target.value)}>
          {SHAPES.map(([value, name]) => <option key={value} value={value}>{name} {value}</option>)}
        </select>
      </div>
      {plan && (
        <div style={line}>
          <span style={small}>
            Scenes of <span style={IDENT}>{plan.planId}</span>. Give each its picture or clip. The video names this plan, and
            says which stages you changed.
          </span>
          <button className="tool-btn" onClick={() => setPlan(null)}>leave the plan out</button>
        </div>
      )}
      <datalist id="storyboard-media">
        {items.map((item: any) => <option key={String(item.id)} value={String(item.id)}>{String(item.prompt || item.id)}</option>)}
      </datalist>
      <datalist id="storyboard-pictures">
        {pictures.map((item: any) => <option key={String(item.id)} value={String(item.id)}>{String(item.prompt || item.id)}</option>)}
      </datalist>
      {scenes.map((scene, index) => {
        const n = index + 1;
        return (
          <fieldset key={index} style={{ border: '1px solid var(--panel-line)', margin: '6px 0', padding: '4px 8px' }}>
            <legend style={small}>Scene {n}{scene.id ? ` · ${scene.id}` : ''}</legend>
            <div style={line}>
              <select style={inpS} aria-label={`scene ${n} shows`} value={scene.from}
                onChange={(e) => change(index, { from: e.target.value as Scene['from'] })}>
                <option value="media">a picture or clip from the gallery</option>
                <option value="words">a new clip from words</option>
              </select>
              {scene.from === 'media' && (
                <input style={{ ...inpS, flex: '1 1 180px' }} aria-label={`scene ${n} picture or clip`} placeholder="its id in the gallery"
                  maxLength={64} list="storyboard-media" value={scene.media} onChange={(e) => change(index, { media: e.target.value })} />
              )}
              <input style={{ ...inpS, width: 80 }} aria-label={`scene ${n} seconds`} inputMode="decimal" value={scene.seconds}
                onChange={(e) => change(index, { seconds: e.target.value })} />
              <span style={small}>seconds</span>
              {index > 0 && (
                <select style={inpS} aria-label={`transition into scene ${n}`} value={scene.transition}
                  onChange={(e) => change(index, { transition: e.target.value })}>
                  {TRANSITIONS.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
                </select>
              )}
              {scenes.length > 1 && (
                <button className="tool-btn" aria-label={`remove scene ${n}`}
                  onClick={() => setScenes(scenes.filter((_scene, at) => at !== index))}>remove</button>
              )}
            </div>
            {scene.from === 'words' && (
              <>
                <textarea style={{ ...taS, minHeight: 48 }} aria-label={`scene ${n} words`} placeholder="what the clip shows: subject, motion, camera, style"
                  maxLength={2000} value={scene.words} onChange={(e) => change(index, { words: e.target.value })} />
                <div style={line}>
                  <input style={{ ...inpS, flex: '1 1 150px' }} aria-label={`scene ${n} picture to animate`} placeholder="animate this picture (id, optional)"
                    maxLength={64} list="storyboard-pictures" value={scene.image} onChange={(e) => change(index, { image: e.target.value })} />
                  <input style={{ ...inpS, flex: '1 1 150px' }} aria-label={`scene ${n} pictures to follow`} placeholder="follow these pictures (ids, xAI only)"
                    value={scene.follow} onChange={(e) => change(index, { follow: e.target.value })} />
                  <input style={{ ...inpS, flex: '1 1 120px' }} aria-label={`scene ${n} model`} placeholder="model (DeepInfra needs one)" maxLength={128}
                    value={scene.model} onChange={(e) => change(index, { model: e.target.value })} />
                </div>
              </>
            )}
            <input style={{ ...inpS, width: '100%' }} aria-label={`scene ${n} caption`} placeholder="caption (optional)" maxLength={500}
              value={scene.caption} onChange={(e) => change(index, { caption: e.target.value })} />
          </fieldset>
        );
      })}
      <div style={line}>
        <button className="tool-btn" disabled={scenes.length >= 32} onClick={() => setScenes([...scenes, { ...EMPTY, from: scenes[scenes.length - 1].from }])}>+ scene</button>
        <button className="tool-btn" disabled={busy} onClick={ask}>{busy ? 'checking…' : 'ask for the video'}</button>
      </div>
      {!items.length && (
        <div style={small}>No picture or clip is listed. The list needs NERVA_MEDIA_CATALOG=1. An id works without it, also the one under a picture on the Images page.</div>
      )}
      {error && <div role="alert" style={{ ...small, color: 'var(--amber)' }}>{error}</div>}
      {renders.e && <div style={{ ...small, color: 'var(--amber)' }}>The renders cannot be shown: {String(renders.refusal?.error || renders.e)}</div>}
      {jobs.map((job: any) => (
        <Render key={String(job.id)} job={job} busy={busy} reload={reload}
          onContinue={() => post(`/api/creative/render/${encodeURIComponent(String(job.id))}/continue`, {})} />
      ))}
    </section>
  );
}
