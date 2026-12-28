export { modelCalls, shownModel, type ModelCall } from '../../mobile/src/api/modelCallProvenance';

export type ReplyUsage = {
  api_calls: number;
  input_tokens: number | null;
  output_tokens: number | null;
  cache_read_tokens: number | null;
  estimated_cost_usd: number | null;
  cost_basis: 'price_table' | 'owner_price' | 'local_zero' | 'unknown';
  price_verified_at: string | null;
  /** H419: the receipt of each committee that worked on the reply, one model a line. */
  committees?: string[];
};

const count = (n: unknown): n is number =>
  typeof n === 'number' && Number.isSafeInteger(n) && n >= 0 && n <= 1e12;

const receipts = (value: unknown): value is string[] => Array.isArray(value) && value.length >= 1 && value.length <= 8
  && value.every(text => typeof text === 'string' && !!text.trim() && text.length <= 4000);

export function replyUsage(value: unknown): ReplyUsage | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return;
  if (Object.keys(value).length !== ('committees' in value ? 8 : 7)) return;
  if ('committees' in value && !receipts(value.committees)) return;
  const u = value as ReplyUsage;
  if (!count(u.api_calls) || u.api_calls < 1 || u.api_calls > 1e6) return;
  if (u.input_tokens === null) {
    if (u.output_tokens !== null || u.cache_read_tokens !== null || u.cost_basis !== 'unknown') return;
  } else if (!count(u.input_tokens) || !count(u.output_tokens)
    || (u.cache_read_tokens !== null && (!count(u.cache_read_tokens) || u.cache_read_tokens > u.input_tokens))) return;
  if (u.cost_basis === 'price_table' || u.cost_basis === 'owner_price') {
    const cost = u.estimated_cost_usd;
    if (typeof cost !== 'number' || !Number.isFinite(cost) || cost < 0 || cost > 1e9) return;
    // The owner's own rate has no check date; a price table always names one.
    if (u.cost_basis === 'owner_price' ? u.price_verified_at !== null
      : typeof u.price_verified_at !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(u.price_verified_at)) return;
  } else if (u.price_verified_at !== null || !(u.cost_basis === 'unknown' && u.estimated_cost_usd === null
    || u.cost_basis === 'local_zero' && u.estimated_cost_usd === 0)) return;
  return u;
}
