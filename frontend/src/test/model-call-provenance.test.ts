import { expect, it } from 'vitest';
import { modelCalls, replyUsage } from '../model-call-provenance';
import { turnOutcome } from '../turn-outcome';

it('keeps reported zero distinct from an absent cache count and rejects contradictory prices', () => {
  const u = { api_calls: 2, input_tokens: 21, output_tokens: 4, cache_read_tokens: 0,
    cost_basis: 'price_table', estimated_cost_usd: 0.00008, price_verified_at: '2026-08-18' };
  expect(replyUsage(u)).toEqual(u);
  expect(replyUsage({ ...u, cache_read_tokens: null })?.cache_read_tokens).toBeNull();
  expect(replyUsage({ ...u, committees: ['Committee moa:x'] })?.committees).toEqual(['Committee moa:x']);
  for (const committees of [[], [''], [7], 'text', Array(9).fill('x'), ['x'.repeat(4001)]]) expect(replyUsage({ ...u, committees })).toBeUndefined();
  for (const change of [{ input_tokens: true }, { cache_read_tokens: 22 }, { api_calls: -1 },
    { price_verified_at: 'arbitrary' }, { estimated_cost_usd: Infinity }, { cost_basis: 'unknown' },
    { cost_basis: 'local_zero', price_verified_at: null }, { extra: 'ignored' }]) {
    expect(replyUsage({ ...u, ...change })).toBeUndefined();
  }
});

it('accepts only a bounded, distinct, fully attributed per-turn receipt', () => {
  const receipt = [{provider:'lm-studio',model:'qwen3/8b'}, {provider:'openai',model:'gpt-5.1'}];
  expect(modelCalls(receipt)).toEqual(receipt);
  for (const invalid of [undefined, [], [...receipt, ...Array(7).fill(receipt[0])],
    [receipt[0], receipt[0]], [{provider:'ollama',model:''}],
    [{provider:'openai',model:'x//y'}], [{provider:'openai',model:'bad name'}],
    [{provider:null,model:'known'}],
    [{provider:'ollama',model:'known',residency:'local'}]]) {
    expect(modelCalls(invalid)).toEqual([]);
  }
});

it('accepts a cost at the owner\'s own rate only without a check date', () => {
  const u = { api_calls: 1, input_tokens: 21, output_tokens: 4, cache_read_tokens: null,
    cost_basis: 'owner_price', estimated_cost_usd: 0.002, price_verified_at: null };
  expect(replyUsage(u)).toEqual(u);
  expect(replyUsage({ ...u, estimated_cost_usd: 0 })).toBeDefined();
  expect(replyUsage({ ...u, price_verified_at: '2026-08-18' })).toBeUndefined();
  expect(replyUsage({ ...u, estimated_cost_usd: null })).toBeUndefined();
});

it('keeps every model name a named endpoint may have, and no address or longer name', () => {
  const provider = 'custom:' + 'k'.repeat(64);
  for (const model of ['qwen2.5-7b-instruct@q4_k_m', '@cf/meta/llama-3.1-8b-instruct', '~vendor/model-latest',
    '/srv/models/llama-3.1.gguf', 'C:\\models\\llama(1).gguf', '@' + 'm'.repeat(255)]) {
    expect(modelCalls([{ provider, model }])).toEqual([{ provider, model }]);
    expect(turnOutcome({ model })).toEqual({ model });
  }
  for (const model of ['http://someone:word@example.org/m', 'm'.repeat(257), 'two words', 'line\n', '\u202eabc']) {
    expect(modelCalls([{ provider, model }])).toEqual([]);
    expect(turnOutcome({ model })).toBeNull();
  }
  expect(modelCalls([{ provider: provider + 'k', model: 'm' }])).toEqual([]);
});
