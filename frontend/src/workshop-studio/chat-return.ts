import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { readChatView } from '../chat-window';
import { changeWorkshopTaskCorrection, type BoardTask } from './api';

export interface ReturnChat {
  principal: string;
  session: string;
  instance: string;
  agent: string;
  current: () => boolean;
  hold: (text: string) => void;
}

const identity = (chat: ReturnChat) => JSON.stringify([chat.principal, chat.session, chat.instance, chat.agent]);
const saltName = 'hud.workshop.returnSalt';
const hex = (bytes: Uint8Array) => Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');

// Only a routing hint crosses the board boundary. Keep the random salt in this browser.
export async function chatKey(chat: ReturnChat): Promise<string | null> {
  try {
    let salt = localStorage.getItem(saltName);
    if (!salt) {
      salt = hex(crypto.getRandomValues(new Uint8Array(32)));
      localStorage.setItem(saltName, salt);
    }
    if (!/^[a-f0-9]{64}$/.test(salt)) return null;
    const bytes = new TextEncoder().encode(salt + identity(chat));
    return hex(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)));
  } catch { return null; }
}

export async function returnCorrection(chat: ReturnChat, task: BoardTask): Promise<boolean> {
  const { correction, return_key } = task;
  if (!return_key || correction?.status !== 'held' || !correction.text.trim()) return false;
  const checkChat = async () => {
    if (!chat.current()) return false;
    await readChatView(chat.session, chat.instance);
    return await chatKey(chat) === return_key && chat.current();
  };
  try {
    if (!await checkChat()) return false;
    const result = await changeWorkshopTaskCorrection(task.board_id, task.id, {
      action: 'return', expected_revision: correction.revision, return_key,
    });
    const saved = result.task.correction;
    if (!result.ok || result.task.id !== task.id || result.task.board_id !== task.board_id ||
        result.task.return_key !== return_key || saved?.status !== 'returned' ||
        saved.revision !== correction.revision + 1 || saved.text !== correction.text || !await checkChat()) return false;
    chat.hold(saved.text);
    return true;
  } catch {
    // A lost receipt may already have consumed the return. The board keeps a readable copy.
    return false;
  }
}

export function useChatReturn(chat?: ReturnChat) {
  const id = chat && identity(chat);
  const latest = useRef(chat);
  useLayoutEffect(() => { latest.current = chat; });
  const [binding, setBinding] = useState<{id: string; key: string | null}>();
  useEffect(() => {
    const target = latest.current;
    if (!id || !target) { setBinding(undefined); return; }
    let live = true;
    const refresh = (event?: StorageEvent) => {
      if (event?.key && event.key !== saltName) return;
      void chatKey(target).then(key => { if (live) setBinding({id, key}); });
    };
    refresh();
    window.addEventListener('storage', refresh);
    return () => { live = false; window.removeEventListener('storage', refresh); };
  }, [id]);
  return {
    chatReturnKey: id && binding?.id === id ? binding.key : null,
    onReturnCorrection: (task: BoardTask, stillCurrent: () => boolean) => chat ? returnCorrection({
      ...chat, current: () => stillCurrent() && !!latest.current && identity(latest.current) === id && chat.current(),
    }, task) : Promise.resolve(false),
  };
}
