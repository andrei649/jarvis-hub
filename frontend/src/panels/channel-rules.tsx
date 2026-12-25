/* Who is answered on a channel, in one chat or in one topic, and at what hours (H111). The hub owns
   the rules (agents/core/channels/inbound_policy.py): it checks each one, says what holds in every
   place and where each value comes from, and counts what the rules left unanswered. A field left
   empty here takes the value of the wider place: a topic from its chat, a chat from its channel. */
import React, { useState } from 'react';
import { apiPut } from '../api/client';
import { SaidLine, inpS, mono, refusalReason, useApi, type Said } from '../panel-kit';
import { showDateTime } from '../clock';

export const CHANNEL_RULES_PATH = '/api/admin/channels/rules';

type Rule = { mention?: boolean; observe?: boolean; answer?: boolean; wake_words?: string[];
  senders?: 'any' | (string | number)[]; hours?: 'always' | string[] };
type Place = { place: string; own: Rule | null; applies: string[]; in_force: Required<Rule>; from: Record<string, string> };
type Ignored = { place: string; rule: string; count: number; last: number };

const small = { fontSize: 'var(--n-fs-meta)' };
const quiet = { ...small, color: 'var(--ink-2)' };
const CHANNEL: Record<string, string> = { '*': 'Every channel', telegram: 'Telegram', web: 'Browser channel', voice: 'Voice' };
/** The rules in the order the hub asks them. */
const WHY: Record<string, string> = { unknown_chat_type: 'a kind of chat Nerva does not know', chat_not_allowed: 'not one of the allowed chats',
  place_off: 'switched off there', sender_not_allowed: 'not one of the people heard there', not_addressed: 'did not name the bot',
  outside_hours: 'outside the hours', rules_unreadable: 'the rules could not be read' };

export function placeName(place: string): string {
  const [channel, chat, topic] = place.split(':');
  const name = CHANNEL[channel] || channel;
  return `${name}${chat ? ` chat ${chat}` : ''}${topic ? `, topic ${topic}` : ''}`;
}

/** What holds in a place, in one line. */
export function inWords(place: Place): string {
  const now = place.in_force;
  const parts: string[] = [];
  if (place.applies.includes('answer') && !now.answer) return 'no message is answered';
  if (place.applies.includes('mention')) {
    const woken = now.wake_words.length ? ` or with ${now.wake_words.join(', ')}` : '';
    parts.push(now.mention ? `in a group, answers when named${woken}` : 'in a group, answers every message');
    if (now.observe) parts.push('keeps the rest as context');
  }
  if (place.applies.includes('senders') && now.senders !== 'any') parts.push(`hears ${now.senders.join(', ')}`);
  parts.push(now.hours === 'always' ? 'at any hour' : (now.hours as string[]).join('; '));
  return parts.join(' · ');
}

type Form = { mention: string; observe: string; answer: string; wake_words: string; senders: string; hours: string };
const flag = (value?: boolean) => (value === undefined ? '' : value ? 'yes' : 'no');
const formOf = (rule: Rule | null): Form => ({
  mention: flag(rule?.mention), observe: flag(rule?.observe), answer: flag(rule?.answer),
  wake_words: rule?.wake_words ? rule.wake_words.join(', ') || 'none' : '',
  senders: rule?.senders ? (rule.senders === 'any' ? 'any' : rule.senders.join(', ')) : '',
  hours: rule?.hours ? (rule.hours === 'always' ? 'always' : rule.hours.join('\n')) : '' });

const split = (text: string, by: RegExp) => text.split(by).map((part) => part.trim()).filter(Boolean);

/** The rule to send, without the fields left to the wider place; null when none is set. */
export function ruleOf(form: Form, applies: string[]): Rule | null {
  const rule: Rule = {};
  for (const name of ['mention', 'observe', 'answer'] as const) if (form[name]) rule[name] = form[name] === 'yes';
  const words = form.wake_words.trim(); const people = form.senders.trim(); const hours = form.hours.trim();
  if (words) rule.wake_words = words.toLowerCase() === 'none' ? [] : split(words, /,/);
  if (people) rule.senders = people.toLowerCase() === 'any' ? 'any' : split(people, /[\s,]+/);
  if (hours) rule.hours = hours.toLowerCase() === 'always' ? 'always' : split(hours, /[\n;]+/);
  const kept = Object.entries(rule).filter(([name]) => applies.includes(name));
  return kept.length ? Object.fromEntries(kept) as Rule : null;
}

function Choice({ label, value, yes, no, onPick }:
  { label: string; value: string; yes: string; no: string; onPick: (value: string) => void }) {
  return (
    <label style={{ ...small, display: 'block', padding: '2px 0' }}>{label}{' '}
      <select value={value} onChange={(e) => onPick(e.target.value)} style={inpS}>
        <option value="">as in the wider place</option><option value="yes">{yes}</option><option value="no">{no}</option>
      </select>
    </label>
  );
}

function Editor({ place, zone, onSave, onClose }:
  { place: Place; zone: string; onSave: (rule: Rule | null) => Promise<boolean>; onClose: () => void }) {
  const [form, setForm] = useState<Form>(() => formOf(place.own));
  const [busy, setBusy] = useState(false);
  const pick = (name: keyof Form) => (value: string) => setForm((was) => ({ ...was, [name]: value }));
  const has = (name: string) => place.applies.includes(name);
  const save = () => { setBusy(true); onSave(ruleOf(form, place.applies)).then((ok) => { if (ok) onClose(); else setBusy(false); }); };
  return (
    <div role="group" aria-label={`rule for ${placeName(place.place)}`} style={{ padding: '4px 0 8px 12px' }}>
      {has('answer') && <Choice label="Answer in this chat" value={form.answer} yes="yes" no="no, never" onPick={pick('answer')} />}
      {has('mention') && <Choice label="In a group, answer" value={form.mention} yes="only when the bot is named" no="every message" onPick={pick('mention')} />}
      {has('wake_words') && (
        <label style={{ ...small, display: 'block', padding: '2px 0' }}>Words that call the bot (commas between them, or none){' '}
          <input value={form.wake_words} onChange={(e) => pick('wake_words')(e.target.value)} style={{ ...inpS, minWidth: 220 }} /></label>
      )}
      {has('observe') && <Choice label="Keep what it does not answer as context" value={form.observe} yes="yes" no="no" onPick={pick('observe')} />}
      {has('senders') && (
        <label style={{ ...small, display: 'block', padding: '2px 0' }}>People heard here (user ids, or any){' '}
          <input value={form.senders} onChange={(e) => pick('senders')(e.target.value)} style={{ ...inpS, minWidth: 220 }} /></label>
      )}
      {has('hours') && (
        <label style={{ ...small, display: 'block', padding: '2px 0' }}>Hours, one line each, such as mon-fri 08:00-20:00, or always ({zone})
          <textarea rows={2} value={form.hours} onChange={(e) => pick('hours')(e.target.value)} style={{ ...inpS, display: 'block', width: '100%', height: 'auto' }} /></label>
      )}
      <button className="tool-btn" disabled={busy} onClick={save}>save</button>{' '}
      <button className="tool-btn" onClick={onClose}>cancel</button>
    </div>
  );
}

export function ChannelRules() {
  const { d, e, reload } = useApi(CHANNEL_RULES_PATH, true, true);
  const [open, setOpen] = useState<string | null>(null);
  const [chat, setChat] = useState('');
  const [topic, setTopic] = useState('');
  const [said, setSaid] = useState<Said>(null);
  const body: any = d;
  const listed: Place[] = Array.isArray(body?.places) ? body.places : [];
  // The page's own chat is not a message on the browser channel: no rule holds for it.
  const places = listed.filter((p) => p.place !== 'web' || p.own);
  const ignored: Ignored[] = Array.isArray(body?.ignored) ? body.ignored : [];
  const wider = listed.find((p) => p.place === 'telegram');
  const adding = open?.startsWith('new:') ? open.slice(4) : null;
  const put = (place: string, rule: Rule | null) => apiPut(CHANNEL_RULES_PATH, { place, rule }, { admin: true })
    .then(() => { setSaid({ text: `${placeName(place)}: ${rule ? 'saved. The next message is judged by it' : 'no rule of its own any more'}.` }); reload(); return true; })
    .catch((err: any) => {
      setSaid({ text: `${placeName(place)} not changed · ${typeof err?.body?.detail === 'string' ? err.body.detail : refusalReason(err, String(err?.status || 'error'))}`, bad: true });
      return false;
    });
  const add = () => {
    if (!/^-?[1-9]\d{0,19}$/.test(chat.trim()) || (topic.trim() && !/^[1-9]\d{0,19}$/.test(topic.trim()))) {
      setSaid({ text: 'A chat id and a topic id are numbers. A group has a negative chat id: it is listed below once a message there was left unanswered.', bad: true });
      return;
    }
    const place = `telegram:${chat.trim()}${topic.trim() ? `:${topic.trim()}` : ''}`;
    setSaid(null);
    setOpen(listed.some((p) => p.place === place) ? place : `new:${place}`);
  };
  return (
    <section aria-label="who is answered, and when" style={{ marginTop: 8 }}>
      {e && <div role="alert" style={{ ...small, color: 'var(--amber)' }}>rules not loaded · {String(e)}</div>}
      {body?.problem && <div role="alert" style={{ ...small, color: 'var(--red)' }}>The stored rules are not valid: {body.problem}. No group is answered until they are. In a terminal: nerva config unset channels.inbound_rules</div>}
      {body && !body.problem && (
        <>
          <div style={quiet}>The narrowest place that sets something decides it. A person still has to be approved. You are always answered in your own chat, once its id is saved with the Telegram settings.</div>
          {(body.limits?.chats?.length > 0 || body.limits?.senders?.length > 0) && (
            <div style={quiet}>.env also limits Telegram groups{body.limits.chats.length > 0 ? ` to the chats ${body.limits.chats.join(', ')}` : ''}{body.limits.senders.length > 0 ? ` to the people ${body.limits.senders.join(', ')}` : ''}. No rule here goes past that.</div>
          )}
          <ul aria-label="places" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
            {places.map((p) => (
              <li key={p.place} style={{ borderBottom: '1px solid var(--panel-line)', padding: '4px 0' }}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span style={small}>{placeName(p.place)}</span>
                  <span style={quiet}>{inWords(p)}{p.own ? '' : ' · no rule of its own'}</span>
                  <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
                    <button className="tool-btn" aria-label={`change ${placeName(p.place)}`} onClick={() => setOpen(open === p.place ? null : p.place)}>change</button>
                    {p.own && <button className="tool-btn" aria-label={`remove the rule of ${placeName(p.place)}`} onClick={() => put(p.place, null)}>remove</button>}
                  </span>
                </div>
                {open === p.place && <Editor place={p} zone={String(body.zone || '')} onSave={(rule) => put(p.place, rule)} onClose={() => setOpen(null)} />}
              </li>
            ))}
          </ul>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', padding: '6px 0' }}>
            <label style={small}>Telegram chat id <input value={chat} onChange={(ev) => setChat(ev.target.value)} style={{ ...inpS, width: 150 }} /></label>
            <label style={small}>topic id, if one <input value={topic} onChange={(ev) => setTopic(ev.target.value)} style={{ ...inpS, width: 80 }} /></label>
            <button className="tool-btn" onClick={add}>make a rule for it</button>
          </div>
          {adding && wider && <Editor key={adding} zone={String(body.zone || '')} onClose={() => setOpen(null)} onSave={(rule) => (rule ? put(adding, rule) : Promise.resolve(true))}
            place={{ ...wider, place: adding, own: null, applies: ['mention', 'wake_words', 'observe', 'senders', 'answer', 'hours'] }} />}
        </>
      )}
      <SaidLine said={said} />
      {body && <div style={{ ...small, marginTop: 6 }}>Not answered since Nerva started{ignored.length ? '' : ': nothing'}</div>}
      <ul aria-label="not answered" style={{ listStyle: 'none', margin: 0, padding: 0, maxHeight: 200, overflow: 'auto' }}>
        {ignored.map((row) => (
          <li key={`${row.place}/${row.rule}`} style={quiet}>
            <span style={mono}>{placeName(row.place)}</span> · {WHY[row.rule] || row.rule} · {row.count} · last {showDateTime(row.last * 1000)}
          </li>
        ))}
      </ul>
    </section>
  );
}
