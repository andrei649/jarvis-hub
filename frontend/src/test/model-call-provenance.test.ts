import { expect, it } from 'vitest';
import { modelCalls, replyUsage } from '../model-call-provenance';

it('keeps reported zero distinct from an absent cache count and rejects contradictory prices', () => {
  const u = { api_calls: 2, input_tokens: 21, output_tokens: 4, cache_read_tokens: 0,
    cost_basis: 'price_table', estimated_cost_usd: 0.00008, price_verified_at: '2026-08-18' };
  expect(replyUsage(u)).toEqual(u);
  expect(replyUsage({ ...u, cache_read_tokens: null })?.cache_read_tokens).toBeNull();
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
