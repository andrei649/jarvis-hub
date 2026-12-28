/* H190 — the Maintenance section of the Command Center: every upkeep operation in one list, each
   with what it does, whether it can be undone and what it asks for, before anything is pressed.

   maintenance-operations.json holds the facts (tests/test_h190_maintenance.py compares them with
   the routes and with what the Action Kernel knows of each); the words are here, in both languages.
   A row opens the page part that already does the work: nothing is done twice. Two operations had
   no control anywhere and have it here: the rebuild of the code index as part of upkeep, and
   closing the conversations the hub holds open. */
import React, { useId, useState } from 'react';
import { apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { inTwo, useRomanian } from '../page-lang';
import { Card, SaidLine, Tag, note, notDone, type Said } from '../panel-kit';
import FACTS from './maintenance-operations.json';

type Undo = 'nothing' | 'yes' | 'while_kept' | 'no';
type Asks = 'press' | 'card' | 'word';
type Fact = { id: string; group: string; undo: Undo; asks: Asks; kinds: string[]; route: string };
type Two = { en: string; ro: string };
type Words = { name: Two; does: Two; back: Two };
export const OPERATIONS = FACTS as Fact[];

const GROUPS: { id: string; name: Two }[] = [
  { id: 'diagnostics', name: { en: 'Diagnostics and copies', ro: 'Diagnostic și copii' } },
  { id: 'curator', name: { en: 'Skill curator', ro: 'Curatorul de abilități' } },
  { id: 'memory', name: { en: 'Memory and data', ro: 'Memorie și date' } },
];
const UNDO: Record<Undo, Two & { c: string }> = {
  nothing: { en: 'nothing to undo', ro: 'nimic de anulat', c: 'var(--ink-2)' },
  yes: { en: 'can be undone', ro: 'se poate anula', c: 'var(--green)' },
  while_kept: { en: 'can be undone while the copy is kept', ro: 'se poate anula cât se păstrează copia', c: 'var(--amber)' },
  no: { en: 'cannot be undone', ro: 'nu se poate anula', c: 'var(--red)' },
};
const ASKS: Record<Asks, Two> = {
  press: { en: 'starts when you press it', ro: 'pornește când apeși' },
  card: { en: 'waits for your approval on a card', ro: 'așteaptă aprobarea ta pe un card' },
  word: { en: 'you type a word first', ro: 'scrii întâi un cuvânt' },
};
export const WORDS: Record<string, Words> = {
  support_bundle: {
    name: { en: 'Support bundle', ro: 'Pachet de asistență' },
    does: { en: 'Gathers version, health and counts into one file that you can attach to a request for help. It holds none of your content, unless you add lines of the log.',
      ro: 'Adună versiunea, starea și numărătorile într-un fișier pe care îl poți atașa la o cerere de ajutor. Nu are nimic din conținutul tău, dacă nu adaugi linii din jurnal.' },
    back: { en: 'It only reads.', ro: 'Doar citește.' },
  },
  backup: {
    name: { en: 'Make or check a backup', ro: 'Fă sau verifică o copie de siguranță' },
    does: { en: 'Copies the data folder into one encrypted file, or unpacks a copy apart from your data and tests it.',
      ro: 'Copiază folderul de date într-un fișier criptat sau despachetează o copie separat de datele tale și o testează.' },
    back: { en: 'Your data stays as it is.', ro: 'Datele tale rămân cum sunt.' },
  },
  restore: {
    name: { en: 'Restore a backup', ro: 'Restaurează o copie de siguranță' },
    does: { en: 'Puts the data of a copy in the place of the present data, when Nerva next starts.',
      ro: 'Pune datele dintr-o copie în locul celor de acum, la următoarea pornire a Nervei.' },
    back: { en: 'The present state is saved first; restore that copy to come back.', ro: 'Starea de acum se salvează întâi; restaurează acea copie ca să revii.' },
  },
  code_reindex: {
    name: { en: 'Rebuild the code index', ro: 'Reconstruiește indexul codului' },
    does: { en: 'Reads Nerva’s own source again, so that a search for a function finds what is there now.',
      ro: 'Citește din nou codul Nervei, ca o căutare de funcție să găsească ce există acum.' },
    back: { en: 'The index is made from the files and can be made again.', ro: 'Indexul se face din fișiere și se poate face din nou.' },
  },
  curator: {
    name: { en: 'Retire, restore or pin skills', ro: 'Retrage, readu sau fixează abilități' },
    does: { en: 'Puts away skills that nobody uses, brings one back, or keeps one from being retired. You see the list before you ask for it.',
      ro: 'Pune deoparte abilitățile pe care nu le folosește nimeni, readuce una sau o ferește de retragere. Vezi lista înainte s-o ceri.' },
    back: { en: 'Press undo beside its entry in the history. A skill whose retirement you undid is simply retired again.',
      ro: 'Apasă anulare lângă intrarea ei din istoric. O abilitate a cărei retragere ai anulat-o se retrage pur și simplu din nou.' },
  },
  curator_purge: {
    name: { en: 'Delete old retired skills', ro: 'Șterge abilitățile retrase demult' },
    does: { en: 'Deletes the archives of skills retired more than so many days ago.', ro: 'Șterge arhivele abilităților retrase cu mai mult de atâtea zile în urmă.' },
    back: { en: 'Their files are saved first; press undo beside the entry in the history.', ro: 'Fișierele lor se salvează întâi; apasă anulare lângă intrarea din istoric.' },
  },
  export: {
    name: { en: 'Export my data', ro: 'Exportă datele mele' },
    does: { en: 'Writes what Nerva holds about you into one readable file on this computer, without keys.',
      ro: 'Scrie ce știe Nerva despre tine într-un fișier lizibil pe acest calculator, fără chei.' },
    back: { en: 'Your data stays as it is.', ro: 'Datele tale rămân cum sunt.' },
  },
  memory_remove: {
    name: { en: 'Remove faded memories', ro: 'Șterge amintirile estompate' },
    does: { en: 'Lists what Nerva has not used for long and removes the ones you pick, with what depends on them.',
      ro: 'Arată ce nu a mai folosit Nerva de mult și șterge ce alegi, cu ce depinde de ele.' },
    back: { en: 'Conversations and backups keep their own copy.', ro: 'Conversațiile și copiile de siguranță își păstrează exemplarul.' },
  },
  memory_reset: {
    name: { en: 'Reset the long-term memory', ro: 'Resetează memoria de lungă durată' },
    does: { en: 'Erases Nerva’s own notes, what it wrote down about you, or both.', ro: 'Șterge notițele Nervei, ce și-a scris despre tine sau ambele.' },
    back: { en: 'Only a backup from before still has them.', ro: 'Doar o copie de siguranță dinainte le mai are.' },
  },
  memory_clear: {
    name: { en: 'Close all open conversations', ro: 'Închide toate conversațiile deschise' },
    does: { en: 'Empties the hub’s working memory and stops an answer that is being written in the app. Saved conversations stay and load again when you go on with them. Messages that wait to be sent, unfinished answers and the steps shown under replies are removed in every conversation.',
      ro: 'Golește memoria de lucru a hub-ului și oprește un răspuns care se scrie în aplicație. Conversațiile salvate rămân și se încarcă din nou când le continui. Mesajele care așteaptă să plece, răspunsurile neterminate și pașii de sub răspunsuri se șterg în toate conversațiile.' },
    back: { en: 'What is removed does not come back.', ro: 'Ce se șterge nu mai revine.' },
  },
  forget: {
    name: { en: 'Forget everything about me', ro: 'Uită tot despre mine' },
    does: { en: 'Erases conversations, memory, notes and the backups in the data folder. Settings, keys and skills stay. In a named profile or a container, the skills you added and your own texts for the agents are erased too.',
      ro: 'Șterge conversațiile, memoria, notițele și copiile din folderul de date. Setările, cheile și abilitățile rămân. Într-un profil cu nume sau într-un container se șterg și abilitățile adăugate de tine și textele tale pentru agenți.' },
    back: { en: 'One copy is made first, in a folder beside the data folder. The next forget replaces it.',
      ro: 'Se face întâi o copie, într-un folder de lângă cel de date. Următoarea uitare o înlocuiește.' },
  },
};
/** Where a row's tool is, when it is not done in the row itself. Rows may share one. */
export type ToolId = 'support' | 'backup' | 'curator' | 'hygiene' | 'memory';
const TOOL: Record<string, ToolId> = {
  support_bundle: 'support', backup: 'backup', restore: 'backup', export: 'backup', forget: 'backup',
  curator: 'curator', curator_purge: 'curator', memory_remove: 'hygiene', memory_reset: 'memory',
};
const meta = { ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };

function CodeReindex() {
  const t = inTwo(useRomanian());
  const [said, setSaid] = useState<Said>(null);
  const [busy, setBusy] = useState(false);
  const run = () => {
    setBusy(true); setSaid(null);
    apiPost('/api/codeintel/reindex', {}, { admin: true })
      .then((r: any) => setSaid({ text: t(`rebuilt · ${r?.files_indexed} files · ${r?.symbol_count} symbols`, `reconstruit · ${r?.files_indexed} fișiere · ${r?.symbol_count} simboluri`) }))
      .catch((err: any) => setSaid({ text: notDone(t('not rebuilt', 'nu s-a reconstruit'), err), bad: true }))
      .finally(() => setBusy(false));
  };
  return <><button className="tool-btn" disabled={busy} onClick={run}>{busy ? t('rebuilding…', 'se reconstruiește…') : t('Rebuild now', 'Reconstruiește acum')}</button><SaidLine said={said} /></>;
}

function CloseConversations() {
  const t = inTwo(useRomanian());
  const [said, setSaid] = useState<Said>(null);
  const run = () => {
    setSaid(null);
    return apiPost('/api/admin/memory/clear', {}, { admin: true })
      .then((r: any) => setSaid({ text: t(`closed: ${r?.closed}`, `închise: ${r?.closed}`)
        + (r?.left_open ? t(` · left open (with pictures, imported, taken back to an earlier message, or not saved whole): ${r.left_open}`,
          ` · lăsate deschise (cu imagini, importate, întoarse la un mesaj anterior sau nesalvate întregi): ${r.left_open}`) : '') }))
      .catch((err: any) => { setSaid({ text: notDone(t('not closed', 'nu s-au închis'), err), bad: true }); return false; });
  };
  return <><ConfirmAction tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} phrase="CLEAR" label={t('Close them…', 'Închide-le…')} armedLabel={t('confirm', 'confirmă')}
    prompt={t('type CLEAR to close every conversation:', 'scrie CLEAR ca să închizi toate conversațiile:')} style={{ color: 'var(--red)' }} onConfirm={run} /><SaidLine said={said} /></>;
}

export function MaintenanceSection({ tools }: { tools: Record<ToolId, React.ComponentType> }) {
  const ro = useRomanian();
  const t = inTwo(ro);
  const say = (two: Two) => t(two.en, two.ro);
  const base = useId();
  const [open, setOpen] = useState('');
  return <>{GROUPS.map((group) => (
    <Card key={group.id} title={say(group.name)}>
      <ul aria-label={say(group.name)} style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {OPERATIONS.filter((op) => op.group === group.id).map((op) => {
          const words = WORDS[op.id];
          const Tool = TOOL[op.id] ? tools[TOOL[op.id]] : null;
          const shown = open === op.id;
          return <li key={op.id} data-operation={op.id} style={{ padding: 'var(--n-s-2) 0', borderBottom: '1px solid var(--panel-line)' }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <strong>{say(words.name)}</strong>
              <Tag c={UNDO[op.undo].c}>{say(UNDO[op.undo])}</Tag>
              {Tool && <button className="tool-btn" style={{ marginLeft: 'auto' }} aria-expanded={shown} aria-controls={shown ? `${base}-${op.id}` : undefined}
                aria-label={`${shown ? t('Close', 'Închide') : t('Open', 'Deschide')}: ${say(words.name)}`}
                onClick={() => setOpen(shown ? '' : op.id)}>{shown ? t('Close', 'Închide') : t('Open', 'Deschide')}</button>}
            </div>
            <div style={note}>{say(words.does)}</div>
            <div style={meta}>{say(words.back)} · {say(ASKS[op.asks])}</div>
            {op.id === 'code_reindex' && <div style={{ marginTop: 6 }}><CodeReindex /></div>}
            {op.id === 'memory_clear' && <div style={{ marginTop: 6 }}><CloseConversations /></div>}
            {Tool && shown && <div id={`${base}-${op.id}`} style={{ marginTop: 8 }}><Tool /></div>}
          </li>;
        })}
      </ul>
    </Card>))}
  </>;
}
