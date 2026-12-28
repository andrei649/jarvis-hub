import { webcrypto } from 'node:crypto';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { readChatView } from '../chat-window';
import { changeWorkshopTaskCorrection, type BoardTask } from '../workshop-studio/api';
import { chatKey, returnCorrection } from '../workshop-studio/chat-return';

vi.mock('../chat-window', () => ({ readChatView: vi.fn() }));
vi.mock('../workshop-studio/api', () => ({ changeWorkshopTaskCorrection: vi.fn() }));

const chat = { principal: 'private identity', session: 'private chat', instance: 'original', agent: 'local agent',
  current: () => true, hold: vi.fn() };
const held = { revision: 3, text: 'keep the heading', status: 'held' as const };
let task: BoardTask;
beforeEach(async () => {
  vi.stubGlobal('crypto', webcrypto);
  localStorage.clear();
  task = { id: 5, board_id: 'board', return_key: await chatKey(chat), correction: held } as BoardTask;
  vi.mocked(changeWorkshopTaskCorrection).mockResolvedValue({ ok: true, task: { ...task,
    correction: { ...held, revision: 4, status: 'returned' } } });
});
afterEach(() => { vi.restoreAllMocks(); vi.resetAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

it('binds only the same browser, identity, agent and exact chat instance without storing those inputs', async () => {
  expect(task.return_key).toMatch(/^[a-f0-9]{64}$/);
  expect(await chatKey({ ...chat })).toBe(task.return_key);
  for (const field of ['principal', 'session', 'agent', 'instance'] as const) {
    expect(JSON.stringify(localStorage)).not.toContain(chat[field]);
    expect(await chatKey({ ...chat, [field]: 'other' })).not.toBe(task.return_key);
  }
  localStorage.clear();
  expect(await chatKey(chat)).not.toBe(task.return_key);
  expect(await returnCorrection(chat, task)).toBe(false);
  expect(changeWorkshopTaskCorrection).not.toHaveBeenCalled();
});

it('leaves manual recovery available when browser storage is blocked', async () => {
  vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw Error('blocked'); });
  expect(await chatKey(chat)).toBeNull();
  expect(await returnCorrection(chat, task)).toBe(false);
  expect(changeWorkshopTaskCorrection).not.toHaveBeenCalled();
});

it('holds only the confirmed text once, after checking the original conversation before and after the claim', async () => {
  expect(await returnCorrection(chat, task)).toBe(true);
  expect(readChatView).toHaveBeenCalledTimes(2);
  expect(readChatView).toHaveBeenCalledWith(chat.session, chat.instance);
  expect(changeWorkshopTaskCorrection).toHaveBeenCalledWith('board', 5,
    { action: 'return', expected_revision: 3, return_key: task.return_key });
  vi.mocked(changeWorkshopTaskCorrection).mockRejectedValueOnce(Error('conflict'));
  expect(await returnCorrection(chat, task)).toBe(false);
  expect(chat.hold.mock.calls).toEqual([[held.text]]);
});

it('does not claim a replaced chat or deliver after navigation, a lost receipt or a different revision', async () => {
  vi.mocked(readChatView).mockRejectedValueOnce(Error('replaced'));
  expect(await returnCorrection(chat, task)).toBe(false);
  expect(changeWorkshopTaskCorrection).not.toHaveBeenCalled();
  let active = true;
  const claim = vi.mocked(changeWorkshopTaskCorrection);
  const receipt = await claim('board', 5, {action:'return', expected_revision:3});
  claim.mockImplementationOnce(async () => { active = false; return receipt; })
    .mockRejectedValueOnce(Error('lost'))
    .mockResolvedValueOnce({ok:true, task:{...receipt.task, correction:{...receipt.task.correction!, revision:5}}});
  expect(await returnCorrection({...chat, current:()=>active}, task)).toBe(false);
  expect(await returnCorrection(chat, task)).toBe(false);
  expect(await returnCorrection(chat, task)).toBe(false);
  expect(chat.hold).not.toHaveBeenCalled();
});
