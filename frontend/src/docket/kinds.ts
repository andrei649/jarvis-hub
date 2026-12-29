/* What a request's kind does, in words (PHASE_B_PLAN.md §1.4, §5.4).

   A hub kind ('restart_service', 'toolrpc.terminal_run', …) becomes words only through this
   fixed table — never through generated copy. Each entry is a whole sentence in both languages
   ("Restarts a local service."), so no translated fragment is ever spliced into another
   sentence. A kind the table does not know is said as itself, an identifier in mono:
   "Runs a request of kind `calendar.sync`."

   Also here, as fixed lists read from the hub's own code:
     - money: tier 3 with an amount, or a kind policy.py classes as money (pay, payment,
       purchase, buy, transfer, invoice, checkout, withdraw, submit_order);
     - the kinds whose approval takes effect only in Auto (agents/core/autonomy/mode.py
       RECEIPT_NOTE, an owner decision): terminal commands, checkpoint operations, browser
       steps, provider and endpoint changes (agents/core/kernel/registry.py names them). */
import { defineStrings, fmt, pick, type Lang } from '../frame/strings';
import type { DocketTask } from './types';

const SENTENCES = {
  restart_service: ['Restarts a local service.', 'Repornește un serviciu local.'],
  delete_file: ['Deletes a file.', 'Șterge un fișier.'],
  'toolrpc.file_delete': ['Deletes a file.', 'Șterge un fișier.'],
  'toolrpc.file_write': ['Writes a file.', 'Scrie un fișier.'],
  'file.write': ['Writes a file.', 'Scrie un fișier.'],
  'toolrpc.terminal_run': ['Runs a command in a terminal on this machine.', 'Rulează o comandă în terminal, pe acest calculator.'],
  'terminal.exec': ['Runs a command in a terminal on this machine.', 'Rulează o comandă în terminal, pe acest calculator.'],
  'toolrpc.browser_run': ['Takes steps in a browser.', 'Face pași într-un browser.'],
  'browser.step': ['Takes a step in a browser.', 'Face un pas într-un browser.'],
  'toolrpc.desktop_run': ['Acts on this computer’s desktop.', 'Acționează pe desktopul acestui calculator.'],
  'desktop.step': ['Acts on this computer’s desktop.', 'Acționează pe desktopul acestui calculator.'],
  'toolrpc.channel_send': ['Sends a message to one of your named channels.', 'Trimite un mesaj într-unul dintre canalele tale cu nume.'],
  'writeback.github.review_pull': ['Posts a comment-only review on a GitHub pull request.', 'Publică o recenzie, doar cu comentarii, la un pull request de pe GitHub.'],
  'toolrpc.skill_run': ['Runs a skill’s script in a closed container.', 'Rulează scriptul unei abilități într-un container închis.'],
  'toolrpc.outside_agent': ['Starts another agent’s program on a copy of your project.', 'Pornește programul altui agent pe o copie a proiectului tău.'],
  'toolrpc.execute_code_run': ['Runs code the model wrote in a closed container, here or on the machine it names.', 'Rulează cod scris de model într-un container închis, aici sau pe calculatorul pe care îl numește.'],
  'toolrpc.text_to_speech': ['Makes a sound clip; the text goes to a speech service.', 'Face un clip audio; textul ajunge la un serviciu de voce.'],
  'toolrpc.vision_analyze_cloud': ['Sends one picture and a question to an image model outside this computer.', 'Trimite o imagine și o întrebare unui model de imagini din afara acestui calculator.'],
  'toolrpc.speak': ['Speaks aloud in a room.', 'Vorbește cu voce tare într-o cameră.'],
  'toolrpc.a2a_call': ['Sends your message to another agent.', 'Trimite mesajul tău unui alt agent.'],
  'toolrpc.a2a_orchestrate': ['Sends your message to several other agents.', 'Trimite mesajul tău mai multor agenți.'],
  create_task: ['Creates a task in Todoist or Notion.', 'Creează o sarcină în Todoist sau Notion.'],
  'media.image': ['Asks for a cloud image. No provider makes one from this request yet.', 'Cere o imagine din cloud. Deocamdată niciun furnizor nu o face din această cerere.'],
  'media.thumbnail': ['Asks for a cloud thumbnail. No provider makes one from this request yet.', 'Cere o miniatură din cloud. Deocamdată niciun furnizor nu o face din această cerere.'],
  'media.video': ['Joins pictures and clips you have into one video on this computer. If it lists none, no provider makes a video from it yet.', 'Unește imagini și clipuri pe care le ai într-un singur videoclip, pe acest calculator. Dacă nu listează niciunul, deocamdată niciun furnizor nu face un videoclip din ea.'],
  'media.present': ['Plays or shows media on one of your devices.', 'Redă sau arată conținut media pe unul dintre dispozitivele tale.'],
  'media.restore': ['Brings back what a device played before, or stops it.', 'Readuce ce reda un dispozitiv înainte sau îl oprește.'],
  'a2a.task': ['Lets an agent answer a task that another agent sent.', 'Lasă un agent să răspundă la un task trimis de alt agent.'],
  'roompeer.invite': ['Invites a member on another machine into a room.', 'Invită într-o cameră un membru de pe alt calculator.'],
  'roompeer.confirm': ['Confirms the machine of a new room member.', 'Confirmă calculatorul unui membru nou al camerei.'],
  'roompeer.call': ['Runs a tool for a room member on another machine.', 'Rulează o unealtă pentru un membru al camerei de pe alt calculator.'],
  'toolrpc.image_generate': ['Generates an image.', 'Generează o imagine.'],
  'plugin.egress': ['Sends a request from a plugin to the internet.', 'Trimite o cerere de la un plugin către internet.'],
  'monitor.alert': ['Records a monitoring alert.', 'Înregistrează o alertă de monitorizare.'],
  'monitor.recovery': ['Records that a service recovered.', 'Înregistrează revenirea unui serviciu.'],
  'monitor.log_spike': ['Records a burst of errors in the log.', 'Înregistrează un val de erori din jurnal.'],
  'monitor.log_trend': ['Records the hourly log trend.', 'Înregistrează tendința din jurnal pe ultima oră.'],
  'monitor.log_daily': ['Records the daily log digest.', 'Înregistrează rezumatul zilnic al jurnalului.'],
  'tech_scout.finding': ['Records a web result that the technology scout found.', 'Înregistrează un rezultat web găsit de cercetașul tehnologic.'],
  'ambient.decision': ['Shows what an ambient monitor noticed.', 'Arată ce a observat un monitor ambiental.'],
  'ambient.action': ['Runs the action bound to an ambient monitor.', 'Rulează acțiunea legată de un monitor ambiental.'],
  draft_email: ['Drafts an email.', 'Redactează un e-mail.'],
  research_market: ['Researches a market.', 'Cercetează o piață.'],
  'channel.reply': ['Replies in a channel.', 'Răspunde pe un canal.'],
  'call.outbound': ['Places a phone call.', 'Inițiază un apel telefonic.'],
  payment: ['Makes a payment.', 'Face o plată.'],
  'session.purge': ['Erases the kept copies of deleted chats, so they cannot be brought back.', 'Șterge copiile păstrate ale chaturilor șterse, așa că nu mai pot fi aduse înapoi.'],
  'settings.retention': ['Changes how long data is kept.', 'Schimbă cât timp se păstrează datele.'],
  'settings.voice_command': ['Adds a voice command.', 'Adaugă o comandă vocală.'],
  'checkpoint.restore': ['Restores a checkpoint.', 'Restaurează un punct de salvare.'],
  'checkpoint.maintenance': ['Maintains the checkpoints.', 'Întreține punctele de salvare.'],
  'provider.credential': ['Changes a provider credential.', 'Schimbă un credențial de furnizor.'],
  'provider.selection': ['Changes the model provider.', 'Schimbă furnizorul de modele.'],
  'provider.custom_endpoint': ['Changes a custom model endpoint.', 'Schimbă un endpoint de model personalizat.'],
  'permission.grant': ['Grants a permission.', 'Acordă o permisiune.'],
  'skill.install': ['Installs a skill.', 'Instalează o abilitate.'],
  'model.pull': ['Downloads a local model.', 'Descarcă un model local.'],
  'report.export': ['Exports the day report to a file.', 'Exportă raportul zilei într-un fișier.'],
  'goal.approve': ['Starts a night of work on a goal.', 'Pornește o noapte de lucru pentru un obiectiv.'],
  'hub.update': ['Updates the hub.', 'Actualizează hubul.'],
  'hub.restart': ['Restarts the hub.', 'Repornește hubul.'],
  'host.control': ['Controls this machine’s services: restarts the hub.', 'Controlează serviciile acestui calculator: repornește hubul.'],
  'hub.update_rollback': ['Rolls the hub back to the version before the last update.', 'Readuce hubul la versiunea dinaintea ultimei actualizări.'],
  'hub.update_channel': ['Changes which branch hub updates come from.', 'Schimbă ramura din care vin actualizările hubului.'],
  'hub.update_trust': ['Changes which code the hub may update to.', 'Schimbă codul la care hubul se poate actualiza.'],
  'system.uninstall': ['Removes Nerva or its desktop app from this computer.', 'Elimină Nerva sau aplicația ei desktop de pe acest calculator.'],
  'backup.restore': ['Restores a backup over the current data.', 'Restaurează o copie de siguranță peste datele curente.'],
  'files.delete': ['Deletes a file, a link or an empty folder.', 'Șterge un fișier, un link sau un dosar gol.'],
  'files.move': ['Moves a file or a folder to another folder. A file it replaces goes to the trash.', 'Mută un fișier sau un dosar în alt dosar. Fișierul pe care îl înlocuiește ajunge la coșul de gunoi.'],
  'files.rename': ['Renames a file or a folder.', 'Redenumește un fișier sau un dosar.'],
  'files.trash': ['Moves a file or a folder to the trash of the computer Nerva runs on.', 'Mută un fișier sau un dosar la coșul de gunoi al calculatorului pe care rulează Nerva.'],
  'lsp.install': ['Installs a language server.', 'Instalează un server de limbaj.'],
  'extensions.install': ['Installs an extension.', 'Instalează o extensie.'],
  'extensions.source_add': ['Lists the extensions of a repository, at one commit.', 'Listează extensiile unui depozit, la un singur commit.'],
  'skills.tap_add': ['Trusts a new source of skills.', 'Acordă încredere unei surse noi de abilități.'],
  'skills.publish_target': ['Allows skills to be published to a GitHub repository.', 'Permite publicarea abilităților într-un depozit GitHub.'],
  'skills.publish': ['Opens or closes a pull request with a skill on GitHub.', 'Deschide sau închide un pull request cu o abilitate pe GitHub.'],
  'ui_plugins.install': ['Installs a page made by somebody else, shown in a sealed frame.', 'Instalează o pagină făcută de altcineva, arătată într-un cadru izolat.'],
  'git.action': ['Discards, commits, pushes or opens a pull request, or takes one of these back.', 'Renunță la modificări, face un commit, trimite sau deschide un pull request, ori anulează una dintre acestea.'],
  'hooks.define': ['Activates a hook program.', 'Activează un program de tip hook.'],
  'note.write': ['Writes a note.', 'Scrie o notă.'],
  'comms.send': ['Sends a message.', 'Trimite un mesaj.'],
  'social.post': ['Publishes a post.', 'Publică o postare.'],
  'calendar.move': ['Moves a calendar event.', 'Mută un eveniment din calendar.'],
} as const;

type KindKey = keyof typeof SENTENCES;
const KEYS = Object.keys(SENTENCES) as KindKey[];
const column = (i: 0 | 1) => Object.fromEntries(KEYS.map((k) => [k, SENTENCES[k][i]])) as Record<KindKey, string>;

/** The kind sentences, plus the sentence for a kind the table does not know. */
export const KIND_STRINGS = defineStrings({
  en: { ...column(0), unknownKind: 'Runs a request of kind {kind}.', noKind: 'Runs a request the hub did not name.' },
  ro: { ...column(1), unknownKind: 'Rulează o cerere de tipul {kind}.', noKind: 'Rulează o cerere fără tip declarat.' },
});

export const KNOWN_KINDS: readonly string[] = KEYS;

/** The sentence for a kind, or null when the table does not know it (say it with unknownKind). */
export function kindSentence(kind: string | null | undefined, lang: Lang | string = 'en'): string | null {
  if (!kind || !Object.prototype.hasOwnProperty.call(SENTENCES, kind)) return null;
  return pick(KIND_STRINGS, lang)[kind as KindKey];
}

/** The unknown-kind sentence with its `{kind}` placeholder left for the caller to draw in mono,
 *  split into the text before and after it. */
export function unknownKindParts(lang: Lang | string = 'en'): [string, string] {
  const template = pick(KIND_STRINGS, lang).unknownKind;
  const at = template.indexOf('{kind}');
  return [template.slice(0, at), template.slice(at + '{kind}'.length)];
}

/** For a test or a plain-text caller: the whole sentence with the kind written in. */
export function kindWords(kind: string | null | undefined, lang: Lang | string = 'en'): string {
  if (!kind) return pick(KIND_STRINGS, lang).noKind;
  return kindSentence(kind, lang) ?? fmt(pick(KIND_STRINGS, lang).unknownKind, { kind });
}

// ---- fixed lists from the hub's code --------------------------------------------------------------

/** The words of a kind, lower-case ('toolrpc.file_delete' → toolrpc, file, delete). */
export function kindTokens(kind: unknown): string[] {
  return typeof kind === 'string' ? kind.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean) : [];
}

/** policy.py _MONEY_OR_IRREVERSIBLE's money words. */
const MONEY_WORDS = new Set(['pay', 'payment', 'payments', 'purchase', 'buy', 'transfer', 'invoice', 'checkout', 'withdraw']);

const DIGITS = /^\d+(?:\.\d+)?$/;

/** The amount a request carries, in digits ("4200", "12.5"), or null — also for a number
 *  JavaScript would write with an exponent (1e+21, 1e-7): that is not something to type. */
export function amountDigits(raw: unknown): string | null {
  if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
    const written = String(raw);
    return DIGITS.test(written) ? written : null;
  }
  if (typeof raw === 'string' && DIGITS.test(raw.trim()) && Number(raw) > 0) return raw.trim();
  return null;
}

/** Money (§5.4): tier 3 with an amount in the payload, or a money kind. */
export function isMoney(task: DocketTask): boolean {
  if (task.risk_tier !== 3) return false;
  const payload = task.payload as Record<string, unknown> | undefined;
  if (payload && typeof payload === 'object' && amountDigits(payload.amount) !== null) return true;
  if (typeof task.kind === 'string' && task.kind.toLowerCase().includes('submit_order')) return true;
  return kindTokens(task.kind).some((word) => MONEY_WORDS.has(word));
}

/** The kinds whose approval the kernel honours only in Auto (mode.py RECEIPT_NOTE). */
export function runsOnlyInAuto(kind: unknown): boolean {
  if (typeof kind !== 'string') return false;
  return kind === 'toolrpc.terminal_run' || kind === 'terminal.exec' || kind === 'toolrpc.browser_run'
    || kind.startsWith('browser.') || kind.startsWith('checkpoint.') || kind.startsWith('provider.');
}
