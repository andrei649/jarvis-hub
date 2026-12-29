import React, { useState } from 'react';
import { agentDisplayName } from './RecipientPicker';
import { HeldEdit, heldEditWords, type HeldDraft } from './HeldEdit';
import type { HubHeld } from './held-on-hub';
import { defineStrings, pick } from '../../frame/strings';

/* H060 — the messages the hub keeps unsent in this conversation, above the message box. */

const HELD_ON_HUB_STRINGS = defineStrings({
  en: {
    title: 'Messages waiting on the hub',
    paused: 'You stopped a reply here. New messages wait on the hub until you send them or resume the chat.',
    resume: 'Resume chat', one: '1 message waits unsent.', many: '{n} messages wait unsent.',
    same: 'This list is the same in every window, in the terminal and in Telegram, also after a restart.',
    send: 'Send this message', drop: 'Discard', review: 'Message',
    steer: 'Steer with this',
    recipient: 'Written for {agent}. Choose {agent} as the recipient to send it.',
    cut: 'This message was sent, and its reply was cut off. It may have had effects: check the conversation and activity. It is not sent again.',
    failed: 'The hub did not confirm that. The list shows what it last said.',
  },
  ro: {
    title: 'Mesaje în așteptare pe hub',
    paused: 'Ai oprit un răspuns aici. Mesajele noi așteaptă pe hub până le trimiți sau reiei conversația.',
    resume: 'Reia conversația', one: 'Un mesaj așteaptă netrimis.', many: '{n} mesaje așteaptă netrimise.',
    same: 'Lista este aceeași în orice fereastră, în terminal și în Telegram, și după o repornire.',
    send: 'Trimite acest mesaj', drop: 'Șterge', review: 'Mesajul',
    steer: 'Ghidează cu acesta',
    recipient: 'Scris pentru {agent}. Alege {agent} ca destinatar ca să îl trimiți.',
    cut: 'Mesajul a fost trimis, iar răspunsul s-a întrerupt. Poate a avut efecte: verifică conversația și activitatea. Nu se trimite din nou.',
    failed: 'Hubul nu a confirmat. Lista arată ultimul lui răspuns.',
  },
});

export interface HeldOnHubProps {
  readonly held?: HubHeld; readonly lang: string; readonly agent: string; readonly agents: readonly { id: string; name?: string }[];
  /** A reply is being written, or this window cannot send right now. */
  readonly busy: boolean;
  readonly onSend?: (id: string) => Promise<boolean>;
  /** H193: the open edit of this window, wherever its message waits. */
  readonly editing?: HeldDraft | null;
  readonly onEdit?: (draft: HeldDraft | null) => void;
  readonly saving?: boolean;
  readonly onSaveEdit?: (shown: string) => void;
  /** Set while a reply that takes guidance runs: gives it these words instead of sending them after. */
  readonly onSteer?: (text: string) => Promise<boolean>;
}

export function HeldOnHub({ held, lang, agent, agents, busy, onSend, editing, onEdit, saving = false, onSaveEdit, onSteer }: HeldOnHubProps) {
  const [working, setWorking] = useState(false);
  const [failed, setFailed] = useState(false);
  const list = held?.list;
  if (!held || !list || (!list.paused && !list.items.length)) return null;
  const s = pick(HELD_ON_HUB_STRINGS, lang);
  const waiting = list.items.filter(item => item.state === 'held').length;
  const run = (work: () => Promise<boolean>) => {
    setWorking(true);
    setFailed(false);
    work().catch(() => false).then(ok => { setFailed(!ok); setWorking(false); });
  };
  return <section className="n-composer__staged" data-staged="held-on-hub" aria-label={s.title}>
    {list.paused && <p role="status">{s.paused}{' '}
      <button type="button" className="tool-btn" data-held-resume="" disabled={working} onClick={() => run(held.resume)}>{s.resume}</button></p>}
    {!!waiting && <p role="status">{waiting === 1 ? s.one : s.many.replace('{n}', String(waiting))}</p>}
    {list.items.map(item => {
      const name = agentDisplayName(item.agent, agents as never) || item.agent;
      const mine = editing?.where === 'hub' && editing.id === item.id ? editing : null;
      return <div key={item.id} className="n-composer__held-item" data-held-message={item.state}>
        <details>
          <summary>{s.review} #{item.number}: {item.text.replace(/\s+/g, ' ').slice(0, 60)}</summary>
          <pre>{item.text}</pre><small>{name}{item.surface ? ` · ${item.surface}` : ''}</small>
        </details>
        {item.state === 'unconfirmed' && <p role="alert">{s.cut}</p>}
        {item.state === 'held' && item.agent !== agent && <p>{s.recipient.replace(/\{agent\}/g, name)}</p>}
        {mine && item.state === 'held' && onEdit && onSaveEdit && <HeldEdit draft={mine} lang={lang} saving={saving}
          onChange={text => onEdit({ ...mine, text })} onSave={() => onSaveEdit(item.text)} onClose={() => onEdit(null)}/>}
        <div className="n-composer__held-actions">
          {item.state === 'held' && <button type="button" className="tool-btn" disabled={working || busy || !!mine || !onSend || item.agent !== agent}
            onClick={() => run(() => onSend!(item.id))}>{s.send}</button>}
          {item.state === 'held' && onEdit && <button type="button" className="tool-btn" data-held-edit-open="" disabled={working || !!editing}
            onClick={() => onEdit({ where: 'hub', id: item.id, number: item.number, was: item.text, text: item.text })}>{heldEditWords(lang).edit}</button>}
          {item.state === 'held' && onSteer && <button type="button" className="tool-btn" data-held-steer="" disabled={working || !!mine || item.agent !== agent}
            onClick={() => run(async () => await onSteer(item.text) && await held.drop(item.id))}>{s.steer}</button>}
          <button type="button" className="tool-btn" disabled={working || !!mine} onClick={() => run(() => held.drop(item.id))}>{s.drop}</button>
        </div>
      </div>;
    })}
    {failed && <p role="alert">{s.failed}</p>}
    <p>{s.same}</p>
  </section>;
}
