/* H284 — the Romanian words of the Jobs page for what the hub names by a code or in English: how a run ended,
   the ready-made automations and their fields. A name that is not here is shown as the hub wrote it. */
import type { Blueprint, BlueprintField } from './blueprint-values';

const STATUS: Record<string, string> = { ok: 'reușită', failed: 'eșuată', skipped: 'omisă', unknown: 'rezultat necunoscut',
  pending: 'în curs', completed: 'terminată', queued: 'în coadă', running: 'rulează', waiting: 'așteaptă', cancelled: 'anulată',
  complete: 'completă', done: 'gata', paused: 'în pauză', off: 'oprită', on: 'activă' };

export const statusWord = (status: string, ro: boolean): string => (ro && STATUS[status]) || status;

const SUMMARIES: Record<string, string> = { 'reminder held until quiet hours end': 'memento reținut până la sfârșitul orelor de liniște',
  'one-shot already ran': 'a rulat deja o dată', 'emergency stop engaged': 'oprirea de urgență este activă',
  'Text prepared for delivery': 'text pregătit pentru livrare' };

/** What a run says of itself, when it is one of the hub's own sentences; an agent's answer stays as it is. */
export function summaryWords(summary: string, ro: boolean): string {
  if (!ro) return summary;
  const sent = /^reminder delivered to ([\w-]+)$/.exec(summary);
  if (sent) return `memento trimis pe ${sent[1]}`;
  if (summary.startsWith('paused: ')) return `în pauză: ${summary.slice(8)}`;
  return SUMMARIES[summary] || summary;
}

const SOURCES = 'Folosește ce poate face agentul ales; sursele indisponibile sunt spuse explicit.';
const BLUEPRINTS: Record<string, [title: string, description: string]> = {
  morning_brief: ['Rezumatul de dimineață', 'Ce s-a întâmplat peste noapte și ce așteaptă de la tine, din coada de sarcini și din memorie.'],
  evening_retro: ['Bilanțul serii', 'Ce s-a livrat azi și ce te așteaptă încă.'],
  reminder: ['Memento', 'Un mesaj fix către tine, după un program. Nu folosește niciun model.'],
  ask_agent: ['Întreabă un agent după un program', 'O cerere către un agent, după un program. Agentul ține notițe între rulări, ca să spună ce s-a schimbat, nu aceleași lucruri în fiecare dimineață.'],
  inbox_watch: ['Urmărirea mesajelor importante', 'La fiecare două ore, Friday caută în inbox ce are nevoie de tine și spune doar ce e nou de la ultima notiță.'],
  price_watch: ['Urmărirea unui preț', SOURCES],
  competitor_watch: ['Urmărirea unui concurent', SOURCES],
  weekly_review: ['Bilanțul săptămânii', 'Îi dă agentului o listă, doar pentru citire, a ultimelor șapte zile din panoul de sarcini și din coada de aprobări: terminate, amânate, blocate cu motivul și ce urmează. Modelul care răspunde citește titlurile și motivele.'],
  calendar_preview: ['Privire în calendar', SOURCES],
  research_digest: ['Rezumat de documentare', SOURCES],
  project_checkin: ['Stadiul unui proiect', SOURCES],
  meeting_prep: ['Pregătirea unei întâlniri', SOURCES],
  learning_review: ['Recapitulare', SOURCES],
  habit_reminder: ['Memento pentru un obicei', 'Un memento fix. Fără model.'],
  subscription_review: ['Verificarea abonamentelor', SOURCES],
  backup_review: ['Verificarea copiilor de siguranță', SOURCES],
};
export const blueprintTitle = (b: Blueprint, ro: boolean): string => (ro && BLUEPRINTS[b.id]?.[0]) || b.title;
export const blueprintAbout = (b: Blueprint, ro: boolean): string => (ro && BLUEPRINTS[b.id]?.[1]) || b.description;

const FIELDS: Record<string, string> = { message: 'Mesaj', prompt: 'Cerere', agent: 'Agent', product: 'Produs sau adresă web',
  threshold: 'Prag de preț', competitor: 'Concurent sau site', focus: 'Ce urmărește bilanțul', horizon: 'Orizontul planificării',
  topic: 'Subiectul documentării', project: 'Proiect', meeting: 'Întâlnire sau participant', subject: 'Subiectul învățat', level: 'Nivel',
  habit: 'Obicei', beginner: 'începător', intermediate: 'mediu', advanced: 'avansat' };
export function fieldLabel(field: BlueprintField, blueprint: Blueprint, ro: boolean): string {
  if (ro && field.key === 'scope') return blueprint.id === 'backup_review' ? 'Sistemul de copii de siguranță' : 'Abonamentele de verificat';
  return (ro && FIELDS[field.key]) || field.label;
}
export const optionWord = (option: string, ro: boolean): string => (ro && FIELDS[option]) || option;
