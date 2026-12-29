/* What a blueprint form can hold (H458). A link or a suggestion is read here before the form shows
   it, by the rules of `_value` in agents/core/autonomy/jobs_blueprints.py, so the form shows the
   very value arm sends. The hub checks again on arm. Its answers in test/fixtures/job-blueprint-values.json
   are the test of both. */

export type BlueprintField = {key: string; label: string; type: 'text' | 'number' | 'time' | 'weekdays' | 'enum';
  required?: boolean; default?: string | number | null; max_length?: number; minimum?: number; options?: string[]};
export type Blueprint = {id: string; title: string; description: string; schedule_text: string; params?: string[];
  fields?: BlueprintField[]; slash?: string; link?: string};
export type FormValues = Record<string, string | number>;

/** The whole form of a blueprint is its `fields`. An answer without them names only its parameters. */
export const fieldsOf = (blueprint: Blueprint): BlueprintField[] => blueprint.fields
  || (blueprint.params || []).map(key => ({key, label: key, type: 'text'}));

const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
const DAY_WORDS = new Map<string, string[]>([
  ...['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
    .flatMap((name, i): [string, string[]][] => [[name, [DAYS[i]]], [DAYS[i], [DAYS[i]]]]),
  ['daily', DAYS], ['weekdays', DAYS.slice(0, 5)], ['weekends', DAYS.slice(5)],
]);

/** One written value as the form shows and sends it. Throws the hub's own reason. */
function formValue({key, type, options = [], minimum = 0, max_length: limit = 500}: BlueprintField, raw: string): string | number {
  const written = raw.trim().replace(/\r\n?/g, '\n');   // a text area has one kind of line break
  if (type === 'number') {
    if (!/^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i.test(written)) throw new Error(`${key} must be a number`);
    const value = Number(written);
    if (!(value >= minimum && value <= 1e12)) throw new Error(`${key} must be a finite number between 0 and 1000000000000`);
    return value;
  }
  if (type === 'time') {
    const match = /^([01]?\d|2[0-3]):([0-5]\d)$/.exec(written);
    if (!match) throw new Error(`${key} must be HH:MM on the 24-hour clock, such as 07:30`);
    return `${match[1].padStart(2, '0')}:${match[2]}`;
  }
  if (type === 'weekdays') {
    const chosen = new Set<string>();
    for (const word of written.split(/[\s,]+/).filter(Boolean)) {
      const days = DAY_WORDS.get(word.toLowerCase());
      if (!days) throw new Error(`${key}: '${[...word].slice(0, 40).join('')}' is not a day; use ${DAYS.join(', ')}, daily, weekdays or weekends`);
      days.forEach(day => chosen.add(day));
    }
    if (!chosen.size) throw new Error(`${key} needs at least one day`);
    return DAYS.filter(day => chosen.has(day)).join(',');
  }
  if (type === 'enum') {
    if (!options.includes(written.toLowerCase())) throw new Error(`${key} must be ${options.slice(0, -1).join(', ')} or ${options[options.length - 1]}`);
    return written.toLowerCase();
  }
  // Characters, not UTF-16 halves: an emoji is one, as the hub counts it.
  if ([...written].length > limit) throw new Error(`${key} must be text of at most ${limit} characters`);
  if (key !== 'schedule_text') return written;   // a blank text stays blank on screen, for the owner to write
  if (!written) throw new Error('blueprint needs a schedule_text');
  return written.split(/\s+/).join(' ');         // its input has one line
}

/** Every written value of one form, or the reason none of them can be used. */
export function readFormValues(blueprint: Blueprint, written: Iterable<[string, string]>): FormValues {
  const fields = fieldsOf(blueprint);
  const values: FormValues = {};
  for (const [key, raw] of written) {
    const field = fields.find(f => f.key === key);
    if (!field) throw new Error(`${blueprint.title} does not take a field called ${key.slice(0, 60)}`);
    if (key in values) throw new Error(`${key} is given twice`);
    values[key] = formValue(field, raw);
  }
  const slots = ['time', 'days'].filter(key => key in values);
  if ('schedule_text' in values && slots.length) throw new Error(`give schedule_text or ${slots.join(' and ')}, not both`);
  return values;
}

/* Someone else may have written the link, and a model reads characters the owner cannot see. So a link
   with any of them is refused, by Unicode property: every control, format, private and unassigned
   character, every other one a font draws as nothing, line separators and the blank symbols. What may
   stay is SHOWN, EMOJI and JOINER below. */
const HIDDEN = /[\p{C}\p{Default_Ignorable_Code_Point}\p{Zl}\p{Zp}\u2800\ufffc\u{13441}\u{13442}\u{16fe4}\u{1d159}]/gu;
/* Read as visible: tab and line breaks, and the format characters that do have a shape (the Arabic,
   Syriac and Kaithi signs written around a number or a word). */
const SHOWN = /[\t\n\r\u0600-\u0605\u06dd\u070f\u0890\u0891\u08e2\u{110bd}\u{110cd}]/u;
/* What an emoji is spelled with: one variation selector after each symbol, one joiner between two,
   and a keycap such as 1\ufe0f\u20e3. Unicode calls many code points pictographic before it assigns them. */
const SYMBOL = '(?!\\p{Cn})\\p{Extended_Pictographic}[\\ufe0e\\ufe0f]?\\p{Emoji_Modifier}?';
const EMOJI = new RegExp(`${SYMBOL}(?:\\u200d${SYMBOL})*|[0-9#*]\\ufe0f\\u20e3`, 'gu');
/* One joiner between two letters of a script that is spelled with them, such as Persian or Hindi. */
const JOINED = `(?=[\\p{L}\\p{M}])[${['Arab', 'Syrc', 'Nkoo', 'Adlm', 'Deva', 'Beng', 'Guru', 'Gujr', 'Orya', 'Taml', 'Telu', 'Knda',
  'Mlym', 'Sinh', 'Khmr', 'Mymr'].map(script => `\\p{Script_Extensions=${script}}`).join('')}]`;
const JOINER = new RegExp(`(${JOINED})[\\u200c\\u200d](?=${JOINED})`, 'gu');
const hiddenIn = (text: string) => (text.replace(EMOJI, ' ').replace(JOINER, '$1').match(HIDDEN) || [])
  .find(char => !SHOWN.test(char));
/* Blanks that could carry a code in what looks like one gap: a rare width of space, two different blanks
   side by side, and any blank after the last word of a line. The ordinary, no-break, narrow no-break and
   ideographic space may stand alone or repeat themselves. */
const UNCLEAR = /(?![ \u00a0\u202f\u3000])\p{Zs}|([\p{Zs}\t])(?!\1)[\p{Zs}\t]|[\p{Zs}\t](?=\n)/u;
const unclearIn = (text: string) => {
  const gap = [...(UNCLEAR.exec(text)?.[0] || '')];
  return gap.find(char => char !== ' ') || gap[0];
};
const codeOf = (char: string) => `U+${char.codePointAt(0)!.toString(16).toUpperCase().padStart(4, '0')}`;

/** The form a blueprint link opens, or why it opens none. A link is used whole or not at all. */
export function readBlueprintLink(hash: string, blueprints: Blueprint[]): {id: string; values: FormValues} | {error: string} | null {
  const query = [...new URLSearchParams(hash.replace(/^#/, ''))];
  const named = query.filter(([key]) => key === 'blueprint');
  if (!named.length) return null;
  if (named.length > 1) return {error: 'The link names two blueprints'};
  const id = named[0][1];
  const found = blueprints.find(b => b.id === id);
  if (!found) return {error: `The link names a blueprint this hub does not have: ${id.slice(0, 60)}`};
  const written = query.filter(([key]) => key !== 'blueprint');
  for (const [key, raw] of written) {
    const hidden = hiddenIn(raw);
    if (hidden !== undefined) return {error: `${key.slice(0, 60)} has characters that do not show (${codeOf(hidden)})`};
  }
  try {
    const values = readFormValues(found, written);
    for (const [key, value] of Object.entries(values)) {
      const unclear = unclearIn(String(value));   // as the form shows it: the blanks around a value are gone
      if (unclear) return {error: `${key} has spaces that cannot be told apart on screen (${codeOf(unclear)})`};
    }
    return {id, values};
  } catch (error) {
    return {error: (error as Error).message};
  }
}
