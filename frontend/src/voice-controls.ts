/* H532 · what steers a voice conversation: the words that end it, whether tones are played, the talk key
   and the thresholds. They are the owner's settings (Settings → voice) and the hub gives them to every
   client in one form (GET /api/voice/config, agents/core/voice/client_config.py); a page that cannot
   read them goes on with the shipped ones. Both sides are held to test/voice-control-cases.json. */
import { appUrl } from './base-path';
import { getToken } from './api/client';

export interface VoiceConfig {
  talk_key: string; cues: boolean; stop_phrases: string[]; silence_ms: number;
  speech_level: number; max_utterance_ms: number; wait_speech_ms: number;
  wake_words: string[];
}

export const SHIPPED: VoiceConfig = {
  talk_key: 'mod+shift+m', cues: true, stop_phrases: ['stop', 'gata', 'oprește-te', 'stop listening'],
  silence_ms: 1100,        // the pause (after speech) that ends what somebody says
  speech_level: 0.025,     // how loud (RMS) somebody speaks into the microphone
  max_utterance_ms: 15000, // the longest sentence
  wait_speech_ms: 7000,    // how long to wait for one to begin
  wake_words: ['nerva', 'jarvis', 'hub'],
};

/** The words of *text* alone: small letters, no accents, no punctuation. */
const fold = (text: string) => (text.normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? []).join(' ');

/** Whether *text* is one of the stop phrases and nothing else. "stop the backup" is not. */
export function isStopPhrase(text: unknown, phrases: readonly string[]): boolean {
  if (typeof text !== 'string' || text.trim().startsWith('[')) return false;   // "[silence]" is the engine speaking
  const said = fold(text);
  return !!said && phrases.some((phrase) => fold(phrase) === said);
}

/** What the hub answered, field by field; the shipped value where one is missing or of another kind. */
export function readVoiceConfig(raw: any): VoiceConfig {
  const out: any = { ...SHIPPED };
  for (const key of ['silence_ms', 'speech_level', 'max_utterance_ms', 'wait_speech_ms'] as const) {
    if (typeof raw?.[key] === 'number' && raw[key] > 0) out[key] = raw[key];
  }
  if (typeof raw?.talk_key === 'string') out.talk_key = raw.talk_key;
  if (typeof raw?.cues === 'boolean') out.cues = raw.cues;
  if (Array.isArray(raw?.stop_phrases)) out.stop_phrases = raw.stop_phrases.filter((phrase: unknown) => typeof phrase === 'string');
  if (Array.isArray(raw?.wake_words)) out.wake_words = raw.wake_words.filter((word: unknown) => typeof word === 'string');
  return out;
}

/** The hub's answer, or null when it gives none. */
export async function loadVoiceConfig(): Promise<VoiceConfig | null> {
  try {
    const user = getToken();
    const res = await fetch(appUrl('/api/voice/config'), user ? { headers: { 'X-User-Token': user } } : undefined);
    return res.ok ? readVoiceConfig(await res.json()) : null;
  } catch { return null; }
}
