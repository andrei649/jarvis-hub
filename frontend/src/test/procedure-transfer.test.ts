import { expect, it } from 'vitest';
import { parseProcedureTransfer, procedureTransferText } from '../procedure-transfer';
import type { ProcedureTransfer } from '../procedure-transfer';

const valid: ProcedureTransfer = { version: 1, agent: 'frigga', description: 'Count weekly stock',
  steps: ['Count items', 'Record totals'], original_skill: 'Weekly Stock', base_hash: 'a'.repeat(64) };

it('round trips a bounded data-only procedure file', () => {
  expect(parseProcedureTransfer(procedureTransferText(valid))).toEqual(valid);
  const maximum = { ...valid, description: '😀'.repeat(300), steps: Array(20).fill('😀'.repeat(300)) };
  expect(parseProcedureTransfer(procedureTransferText(maximum))).toEqual(maximum);
});

it.each([
  { ...valid, version: 2 }, { ...valid, steps: [] }, { ...valid, steps: ['run\ncommand'] },
  { ...valid, description: '' }, { ...valid, base_hash: 'bad' },
  { ...valid, main_py: 'print(1)' }, { ...valid, steps: Array(21).fill('step') },
  { ...valid, base_hash: ['a'.repeat(64)] }, { ...valid, steps: ['step\u2028next'] },
  { ...valid, description: 'Step\u0000' }, { ...valid, original_skill: 'Bad\u200bName' },
])('rejects invalid or executable-bearing files', file => {
  expect(() => parseProcedureTransfer(JSON.stringify(file))).toThrow();
});

it('rejects oversized text before parsing', () => {
  expect(() => parseProcedureTransfer(' '.repeat(32769))).toThrow();
});
