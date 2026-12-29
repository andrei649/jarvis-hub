/* In whose voice, with which skills and how talkatively Nerva answers on a channel, in one chat or in one
   topic (H114). The hub owns it (agents/core/channels/profile.py): it says what is in force in every place,
   where each value comes from and why a skill is not read. A field left empty here takes the value of the
   wider place: a topic from its chat, a chat from its channel. */
import React, { useState } from 'react';
import { apiPut } from '../api/client';
import { SaidLine, inpS, refusalReason, useApi, type Said } from '../panel-kit';
import { placeName } from './channel-rules';

export const CHANNEL_PROFILES_PATH = '/api/admin/channels/profiles';

type From<T> = { value: T; from: string };
type Skill = { name: string; loaded: boolean; why: string; agents: string[] };
export type Profile = {
  place: string; own: { personality?: string; skills?: string[]; verbosity?: string };
  personality: From<string | null> & { problem: string }; skills: From<Skill[]>;
  verbosity: From<string> & { can_set: boolean }; instructions: From<boolean>;
  shows: { in_place?: From<boolean>; working?: From<string>; learning?: From<string> };
};
type Fields = { personality?: string | null; skills?: string[] | null; verbosity?: string | null };
type Body = { problem: string | null; personalities: string[]; skills: string[]; max_skills: number; places: Profile[] };

const small = { fontSize: 'var(--n-fs-meta)' };
const quiet = { ...small, color: 'var(--ink-2)' };
const FROM: Record<string, string> = { topic: 'set for this topic', chat: 'set for this chat', channel: 'set for the channel',
  session: 'chosen in the conversation with /personality', once: 'for the next message only', global: 'the hub-wide setting',
  derived: 'follows from what the channel can do', policy: 'nothing is set', verbose: 'set in the chat with /verbose',
  platform: 'the setting for this channel in Admin, Settings' };
const LEVEL: Record<string, string> = { quiet: 'the answer alone', normal: 'normal', detailed: 'detailed' };
const WORKING: Record<string, string> = { off: 'a long answer says nothing before it is there', quiet: 'a long answer says that it is still being worked on',
  tools: 'a long answer also names its tools', log: 'a long answer says that it is still being worked on, and its tools go to a file' };
const LEARNING: Record<string, string> = { held: 'what was learned is told elsewhere', off: 'what was learned is not told',
  on: 'one line says what was learned', verbose: 'what was learned is told fact by fact' };

const from = (row: { from: string }) => <span style={quiet}> · {FROM[row.from] || row.from}</span>;

/** What is in force in one place, a line for each part, each with where it comes from. */
function InForce({ row }: { row: Profile }) {
  const { personality, skills, verbosity, shows } = row;
  return (
    <ul aria-label={`in force for ${placeName(row.place)}`} style={{ listStyle: 'none', margin: 0, padding: '2px 0 2px 12px', ...small }}>
      <li>Personality: {personality.value || 'none'}{from(personality)}
        {personality.problem && <span style={{ color: 'var(--amber)' }}> · not applied: {personality.problem}</span>}</li>
      <li>Skills: {skills.value.length === 0 && 'none'}
        {skills.value.map((skill, i) => (
          <span key={skill.name}>{i > 0 && ', '}{skill.name}
            {skill.why && <span style={{ color: 'var(--amber)' }}> (not loaded: {skill.why})</span>}
            {!skill.why && skill.agents.length > 0 && <span style={quiet}> (only when {skill.agents.join(', ')} answers)</span>}</span>
        ))}{from(skills)}</li>
      <li>Beside the answer: {LEVEL[verbosity.value] || verbosity.value}{from(verbosity)}</li>
      {shows.in_place && <li style={{ paddingLeft: 12 }}>{shows.in_place.value ? 'the answer grows as it is written' : 'the answer comes whole'}{from(shows.in_place)}</li>}
      {shows.working && <li style={{ paddingLeft: 12 }}>{WORKING[shows.working.value] || shows.working.value}{from(shows.working)}</li>}
      {shows.learning && <li style={{ paddingLeft: 12 }}>{LEARNING[shows.learning.value] || shows.learning.value}{from(shows.learning)}</li>}
      {row.instructions.value && <li>Instructions of their own{from(row.instructions)}</li>}
    </ul>
  );
}

const WIDER = '', NONE = 'none';

/** Only what the owner changed is sent: null gives a field back to the wider place. */
export function changedFields(own: Profile['own'], form: { personality: string; skills: string[] | null; verbosity: string }): Fields {
  const out: Fields = {};
  if (form.personality !== (own.personality ?? WIDER)) out.personality = form.personality || null;
  if (form.verbosity !== (own.verbosity ?? WIDER)) out.verbosity = form.verbosity || null;
  if (JSON.stringify(form.skills) !== JSON.stringify(own.skills ?? null)) out.skills = form.skills;
  return out;
}

function Editor({ row, body, onSave, onClose }:
  { row: Profile; body: Body; onSave: (fields: Fields) => Promise<boolean>; onClose: () => void }) {
  const [form, setForm] = useState({ personality: row.own.personality ?? WIDER, skills: row.own.skills ?? null, verbosity: row.own.verbosity ?? WIDER });
  const [busy, setBusy] = useState(false);
  const chosen = form.skills || [];
  const presets = [...new Set([...body.personalities, ...(row.own.personality && row.own.personality !== NONE ? [row.own.personality] : [])])];
  const left = body.skills.filter((name) => !chosen.includes(name));
  const save = () => {
    const fields = changedFields(row.own, form);
    if (!Object.keys(fields).length) { onClose(); return; }
    setBusy(true);
    onSave(fields).then((ok) => { if (ok) onClose(); else setBusy(false); });
  };
  return (
    <div role="group" aria-label={`change ${placeName(row.place)}`} style={{ padding: '4px 0 8px 12px' }}>
      <label style={{ ...small, display: 'block', padding: '2px 0' }}>Personality{' '}
        <select value={form.personality} onChange={(e) => setForm({ ...form, personality: e.target.value })} style={inpS}>
          <option value={WIDER}>as in the wider place</option><option value={NONE}>no personality</option>
          {presets.map((name) => <option key={name} value={name}>{name}</option>)}
        </select>
      </label>
      <div style={{ ...small, padding: '2px 0' }}>
        <label>Skills for every message{' '}
          <select value={form.skills === null ? WIDER : 'own'} style={inpS}
            onChange={(e) => setForm({ ...form, skills: e.target.value === WIDER ? null : chosen })}>
            <option value={WIDER}>as in the wider place</option><option value="own">these, and no others</option>
          </select>
        </label>
        {form.skills !== null && (
          <span>{' '}
            {chosen.map((name) => (
              <button key={name} className="tool-btn" aria-label={`take ${name} away`}
                onClick={() => setForm({ ...form, skills: chosen.filter((other) => other !== name) })}>{name} ×</button>
            ))}{' '}
            {chosen.length < body.max_skills && (
              <select aria-label="add a skill" value="" style={inpS} onChange={(e) => e.target.value && setForm({ ...form, skills: [...chosen, e.target.value] })}>
                <option value="">{chosen.length ? 'add another' : 'none; choose one'}</option>
                {left.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
            )}
          </span>
        )}
        {form.skills !== null && <div style={quiet}>Its text goes with every message there to the model that answers, also for a guest and also to a cloud model.</div>}
      </div>
      {row.verbosity.can_set && (
        <label style={{ ...small, display: 'block', padding: '2px 0' }}>Beside the answer{' '}
          <select value={form.verbosity} onChange={(e) => setForm({ ...form, verbosity: e.target.value })} style={inpS}>
            <option value={WIDER}>as in the wider place</option>
            <option value="quiet">quiet: the answer alone, sent whole</option>
            <option value="normal">normal: as the hub-wide settings say</option>
            <option value="detailed">detailed: also the tools, the skills and what was learned</option>
          </select>
        </label>
      )}
      <button className="tool-btn" disabled={busy} onClick={save}>save</button>{' '}
      <button className="tool-btn" onClick={onClose}>cancel</button>
    </div>
  );
}

export function ChannelProfiles() {
  const [also, setAlso] = useState('');
  const { d, e, reload } = useApi(also ? `${CHANNEL_PROFILES_PATH}?also=${encodeURIComponent(also)}` : CHANNEL_PROFILES_PATH, true, true);
  const [open, setOpen] = useState<string | null>(null);
  const [chat, setChat] = useState('');
  const [topic, setTopic] = useState('');
  const [said, setSaid] = useState<Said>(null);
  const body = d as unknown as Body | null;
  const places = Array.isArray(body?.places) ? body.places : [];
  const put = (place: string, fields: Fields) => apiPut(CHANNEL_PROFILES_PATH, { place, fields }, { admin: true })
    .then(() => { setSaid({ text: `${placeName(place)}: saved. The next message there runs with it.` }); reload(); return true; })
    .catch((err: any) => {
      setSaid({ text: `${placeName(place)} not changed · ${typeof err?.body?.detail === 'string' ? err.body.detail : refusalReason(err, String(err?.status || 'error'))}`, bad: true });
      return false;
    });
  const show = () => {
    if (!/^-?[1-9]\d{0,19}$/.test(chat.trim()) || (topic.trim() && !/^[1-9]\d{0,19}$/.test(topic.trim()))) {
      setSaid({ text: 'A chat id and a topic id are numbers. A private chat has the number of the person; a group has a negative one.', bad: true });
      return;
    }
    const place = `telegram:${chat.trim()}${topic.trim() ? `:${topic.trim()}` : ''}`;
    setSaid(null); setAlso(place); setOpen(place);
  };
  return (
    <section aria-label="voice, skills and detail" style={{ marginTop: 8 }}>
      {e && <div role="alert" style={{ ...small, color: 'var(--amber)' }}>not loaded · {String(e)}</div>}
      {body?.problem && <div role="alert" style={{ ...small, color: 'var(--red)' }}>What is stored is not valid: {body.problem}. Nothing of it is in force, and conversations stay on local models, until llm.channel_overrides is corrected in Admin, Settings.</div>}
      {body && (
        <>
          <div style={quiet}>The narrowest place that sets something decides it. What a conversation chose with /personality comes first. Requests for your yes, refusals and failures are always shown.</div>
          <ul aria-label="profiles" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
            {places.map((row) => (
              <li key={row.place} style={{ borderBottom: '1px solid var(--panel-line)', padding: '4px 0' }}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <span style={small}>{placeName(row.place)}</span>
                  {!body.problem && <button className="tool-btn" style={{ marginLeft: 'auto' }} aria-expanded={open === row.place}
                    aria-label={`change the profile of ${placeName(row.place)}`} onClick={() => setOpen(open === row.place ? null : row.place)}>change</button>}
                </div>
                <InForce row={row} />
                {open === row.place && !body.problem && <Editor key={row.place} row={row} body={body} onSave={(fields) => put(row.place, fields)} onClose={() => setOpen(null)} />}
              </li>
            ))}
          </ul>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', padding: '6px 0' }}>
            <label style={small}>Telegram chat id <input value={chat} onChange={(ev) => setChat(ev.target.value)} style={{ ...inpS, width: 150 }} /></label>
            <label style={small}>topic id, if one <input value={topic} onChange={(ev) => setTopic(ev.target.value)} style={{ ...inpS, width: 80 }} /></label>
            <button className="tool-btn" onClick={show}>show this chat</button>
          </div>
        </>
      )}
      <SaidLine said={said} />
    </section>
  );
}
