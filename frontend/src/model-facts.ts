/* What the hub knows of one cloud model (agents/core/llm/model_facts.py), as one line of words.
   A fact nobody recorded reads "unknown": it is never drawn as zero or as "no". */
export type ModelAbout = { context_tokens?: number; vision?: boolean | null; tools?: boolean | null; efforts?: string[] | null;
  input_usd?: number | null; output_usd?: number | null; price_checked?: string | null; retired?: boolean;
  long_prices?: LongPrice[] | null };
/** What a whole request costs once its prompt is above a size, where the vendor asks more then. */
export type LongPrice = { above_tokens: number; input_usd: number; output_usd: number };

const usd = (amount: number) => `$${amount.toLocaleString('en-US', { maximumFractionDigits: 3 })}`;
export const priced = (about: ModelAbout | null | undefined): about is ModelAbout & { input_usd: number; output_usd: number } =>
  typeof about?.input_usd === 'number' && typeof about?.output_usd === 'number';

/** "; above 200,000 tokens $4 in, $18 out", or nothing. */
export function longPriceWords(rows: LongPrice[] | null | undefined, lang = 'en'): string {
  return (rows ?? []).map((row) => lang === 'ro'
    ? `; peste ${row.above_tokens.toLocaleString('ro-RO')} de tokeni ${usd(row.input_usd)} intrare, ${usd(row.output_usd)} ieșire`
    : `; above ${row.above_tokens.toLocaleString('en-US')} tokens ${usd(row.input_usd)} in, ${usd(row.output_usd)} out`).join('');
}

/** "$3 in, $15 out per million tokens", or that nobody knows. */
export function priceWords(about: ModelAbout | null | undefined, lang = 'en'): string {
  if (!priced(about)) return lang === 'ro' ? 'preț necunoscut' : 'price unknown';
  return (lang === 'ro' ? `${usd(about.input_usd)} intrare, ${usd(about.output_usd)} ieșire la un milion de tokeni`
    : `${usd(about.input_usd)} in, ${usd(about.output_usd)} out per million tokens`) + longPriceWords(about.long_prices, lang);
}

/** What the model can do, each part said or said to be unknown. */
export function abilityWords(about: ModelAbout | null | undefined, lang = 'en'): string[] {
  const ro = lang === 'ro';
  const unknown = ro ? 'necunoscut' : 'unknown';
  const say = (value: boolean | null | undefined) => value === true ? (ro ? 'da' : 'yes') : value === false ? (ro ? 'nu' : 'no') : unknown;
  const context = about?.context_tokens ? about.context_tokens.toLocaleString(ro ? 'ro-RO' : 'en-US') : unknown;
  return [
    `${ro ? 'context' : 'context'} ${context}`,
    `${ro ? 'imagini' : 'images'} ${say(about?.vision)}`,
    `${ro ? 'unelte' : 'tools'} ${say(about?.tools)}`,
    `${ro ? 'efort' : 'effort'} ${!about?.efforts ? unknown : about.efforts.length ? about.efforts.join('/') : ro ? 'nu se poate alege' : 'not adjustable'}`,
  ];
}

export const modelFacts = (about: ModelAbout | null | undefined, lang = 'en') =>
  [priceWords(about, lang), ...abilityWords(about, lang)].join(' · ');
