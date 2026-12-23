export type ModelCall = { provider: string; model: string };

const ID = /^[A-Za-z0-9][A-Za-z0-9._:/+\-]*$/;
/** What a server may call its model: `name@quant`, `@vendor/name` or the path of a file. */
const MODEL = /^[\x21-\x7e]{1,256}$/;

/** A model name a receipt can repeat; `//` would be an address. The hub's rule: turn_usage.shown_model. */
export const shownModel = (value: unknown): value is string =>
  typeof value === 'string' && MODEL.test(value) && !value.includes('//');

/** One optional, per-turn receipt from the server; invalid receipts stay invisible. */
export function modelCalls(value: unknown): ModelCall[] {
  if (!Array.isArray(value) || value.length < 1 || value.length > 8) return [];
  const seen = new Set<string>();
  for (const row of value) {
    if (!row || typeof row !== 'object' || Object.keys(row).length !== 2 ||
        !Object.prototype.hasOwnProperty.call(row, 'provider') ||
        !Object.prototype.hasOwnProperty.call(row, 'model') ||
        typeof row.provider !== 'string' || row.provider.length > 71 ||
        !ID.test(row.provider) || row.provider.includes('//') || !shownModel(row.model)) return [];
    const key = row.provider + '\0' + row.model;
    if (seen.has(key)) return [];
    seen.add(key);
  }
  return value.map(({ provider, model }) => ({ provider, model }));
}
