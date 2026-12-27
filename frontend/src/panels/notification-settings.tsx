/* H181 — Settings → Personalisation → Notifications: whether this browser tells the owner about a
   decision, a question or a reply while they look elsewhere (src/notifications.ts). The choice is
   this browser's alone, and the browser's own permission is asked only from the switch here. */
import React, { useId, useState, useSyncExternalStore } from 'react';
import { defineStrings, pick, type Lang } from '../frame/strings';
import { NOTE_KINDS, noteSupport, onNotePrefs, readNotePrefs, saveNotePrefs, testNotification, type NotePrefs } from '../notifications';

const STRINGS = defineStrings({
  en: {
    title: 'Notifications in this browser',
    hint: 'Nerva tells you when you look at another page or application. A click brings you to the conversation or the decision. A notification never approves or sends anything, and its text names no conversation or request. An open Nerva page is needed: with none open, nothing is shown.',
    on: 'Show notifications', approval: 'An action waits for my decision', input: 'Nerva asks me a question',
    finished: 'A reply is ready', failed: 'A reply did not finish', sound: 'Let the system play its sound',
    test: 'Send a test', sent: 'The test was handed to this browser. If you see nothing, look at your system\'s notification settings and at its do-not-disturb mode.',
    notSent: 'The browser did not show the test. Reload this page and try again.',
    shell: 'The Nerva desktop application shows its own notifications for decisions, so these settings do nothing in it.',
    insecure: 'This browser allows notifications only over https or on the computer that runs Nerva (localhost).',
    missing: 'This browser cannot show notifications for a page.',
    blocked: 'Notifications from Nerva are blocked in this browser. Allow them in the browser\'s settings for this site, then turn them on here.',
    refused: 'The browser did not allow notifications, so they stay off.', unsaved: 'This browser keeps no settings, so the choice was not saved.',
  },
  ro: {
    title: 'Notificări în acest browser',
    hint: 'Nerva te anunță când te uiți la altă pagină sau aplicație. Un clic te duce la conversație sau la decizie. O notificare nu aprobă și nu trimite nimic, iar textul ei nu numește nicio conversație sau cerere. Este nevoie de o pagină Nerva deschisă: fără ea nu apare nimic.',
    on: 'Arată notificări', approval: 'O acțiune așteaptă decizia mea', input: 'Nerva îmi pune o întrebare',
    finished: 'Un răspuns este gata', failed: 'Un răspuns nu s-a terminat', sound: 'Lasă sistemul să redea sunetul lui',
    test: 'Trimite un test', sent: 'Testul a fost predat browserului. Dacă nu vezi nimic, verifică setările de notificări ale sistemului și modul „nu deranja”.',
    notSent: 'Browserul nu a arătat testul. Reîncarcă pagina și încearcă din nou.',
    shell: 'Aplicația Nerva de pe desktop arată propriile notificări pentru decizii, așa că setările de aici nu au efect în ea.',
    insecure: 'Acest browser permite notificări doar prin https sau pe calculatorul pe care rulează Nerva (localhost).',
    missing: 'Acest browser nu poate arăta notificări pentru o pagină.',
    blocked: 'Notificările de la Nerva sunt blocate în acest browser. Permite-le din setările browserului pentru acest site, apoi pornește-le aici.',
    refused: 'Browserul nu a permis notificările, așa că rămân oprite.', unsaved: 'Acest browser nu păstrează setări, așa că alegerea nu a fost salvată.',
  },
});

const snapshot = () => JSON.stringify(readNotePrefs());

export function NotificationSettings({ lang }: { lang: Lang }) {
  const s = pick(STRINGS, lang), id = useId();
  const prefs: NotePrefs = JSON.parse(useSyncExternalStore(onNotePrefs, snapshot));
  const [said, setSaid] = useState<'sent' | 'notSent' | 'refused' | 'unsaved' | null>(null);
  const support = noteSupport();
  const reason = support === 'ready' || support === 'ask' ? null : s[support];
  const working = prefs.on && support === 'ready';
  const save = (next: NotePrefs) => setSaid(saveNotePrefs(next) ? null : 'unsaved');
  const turn = async (on: boolean) => {
    if (on && noteSupport() === 'ask' && await Notification.requestPermission().catch(() => 'denied') !== 'granted') {
      setSaid('refused');
      return;
    }
    save({ ...readNotePrefs(), on });
  };
  const box = (name: 'on' | 'sound' | typeof NOTE_KINDS[number], checked: boolean, disabled: boolean, change: (on: boolean) => void) =>
    <label className="ap-tick"><input type="checkbox" checked={checked} disabled={disabled}
      onChange={event => change(event.target.checked)} /> <span>{s[name]}</span></label>;
  return (
    <section className="ap-section" aria-labelledby={id} data-notification-settings="">
      <div className="ap-section-head"><h3 id={id} className="ap-section-title">{s.title}</h3></div>
      <p className="ap-hint">{s.hint}</p>
      {reason && <p className="ap-hint ap-reason">{reason}</p>}
      {/* it can always be turned off, also where it can no longer be shown */}
      {box('on', prefs.on && support !== 'ask', !!reason && !prefs.on, on => { void turn(on); })}
      {NOTE_KINDS.map(kind => <React.Fragment key={kind}>{box(kind, prefs[kind], !working, on => save({ ...readNotePrefs(), [kind]: on }))}</React.Fragment>)}
      {box('sound', prefs.sound, !working, on => save({ ...readNotePrefs(), sound: on }))}
      <div><button type="button" className="ap-btn" disabled={!working}
        onClick={() => { void testNotification(lang).then(shown => setSaid(shown ? 'sent' : 'notSent')); }}>{s.test}</button></div>
      <p className="ap-hint" aria-live="polite">{said ? s[said] : ''}</p>
    </section>
  );
}
