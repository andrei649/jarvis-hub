/* H307, H539, H612 — the parts of the Operator page that belong to the desktop: what a step needs beside its
   name, and who has the desktop now. The page itself (operator-panel.tsx) keeps the plan and submits it. */
import { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from './api/client';
import {
  DESKTOP_DIRECTIONS, DESKTOP_FOREGROUND_ACTIONS, DESKTOP_READ_ACTIONS, DESKTOP_SYSTEM_ACTIONS, DESKTOP_WINDOW_ACTIONS,
  type CanonicalDesktopAction, type CanonicalDesktopStep,
} from './operator-contract';
import { note } from './panel-kit';
import { say } from './romanian/words';
import { LABEL } from './theme/type';

/** What a desktop step can have beside its first argument, as it is typed. */
export interface DesktopDraft {
  window: string;
  /** Where a drag ends, or what a control is set to. */
  second: string;
  direction: string;
  notches: string;
  /** A volume or a brightness, in percent. */
  level: string;
  muted: boolean;
  foreground: boolean;
}

export const EMPTY_DESKTOP_DRAFT: DesktopDraft = {
  window: '', second: '', direction: 'down', notches: '3', level: '50', muted: true, foreground: false,
};

/** The name of an action's first field, or '' when it has none. */
export function desktopPrimaryLabel(action: CanonicalDesktopAction): string {
  if (action === 'list_apps' || action === 'list_windows' || DESKTOP_SYSTEM_ACTIONS.has(action)) return '';
  if (action === 'read' || action === 'locate') return 'Desktop query';
  if (action === 'launch') return 'Desktop app id';
  if (action === 'key') return 'Desktop keys';
  if (action === 'focus_app') return 'Desktop window';
  return 'Desktop element name';
}

const takesLevel = (action: string) => action === 'volume_set' || action === 'brightness_set';

/** The step the fields describe, still to be checked by `canonicalizeDesktopSteps`. */
export function draftedDesktopStep(
  action: CanonicalDesktopAction, primary: string, text: string, draft: DesktopDraft,
): { action: string; args: Record<string, unknown> } {
  const args: Record<string, unknown> = {};
  if (DESKTOP_SYSTEM_ACTIONS.has(action)) {
    if (action === 'volume_mute') args.on = draft.muted;
    // An empty field is no number: Number('') would be a level of 0.
    else if (takesLevel(action)) args.level = draft.level.trim() ? Number(draft.level) : NaN;
    return { action, args };
  }
  if (action === 'read' || action === 'locate') args.query = primary;
  else if (action === 'launch') args.app = primary;
  else if (action === 'key') args.chord = primary;
  else if (action === 'focus_app') args.window = primary;
  else if (action !== 'list_apps' && action !== 'list_windows') args.name = primary;
  if (action === 'type') args.text = text;
  if (action === 'set_value') args.value = draft.second;
  if (action === 'drag') args.to = draft.second;
  if (action === 'scroll') {
    args.direction = draft.direction;
    args.notches = Number(draft.notches);
  }
  if (DESKTOP_WINDOW_ACTIONS.has(action) && draft.window.trim()) args.window = draft.window;
  if (draft.foreground && action !== 'launch' && !DESKTOP_READ_ACTIONS.has(action)) args.foreground = true;
  return { action, args };
}

/** One step as a line of the plan. The text that is typed is not in it; the page counts it. */
export function describeDesktopStep(step: CanonicalDesktopStep): string {
  const { args } = step;
  const what = args.query ?? args.app ?? args.chord ?? args.name ?? (step.action === 'focus_app' ? args.window : undefined);
  const line = [step.action, what];
  if (takesLevel(step.action)) line.push(`${args.level}%`);
  if (step.action === 'volume_mute') line.push(args.on ? say('sound off') : say('sound on'));
  if (step.action === 'drag') line.push(`→ ${args.to}`);
  if (step.action === 'set_value') line.push(`= ${args.value}`);
  if (step.action === 'scroll') line.push(`${say(WAYS[String(args.direction)])} ${args.notches}`);
  if (args.window && step.action !== 'focus_app') line.push(`${say('in window')} ${args.window}`);
  if (args.foreground) line.push(say('takes the front of the screen'));
  return line.filter((part) => part !== undefined).join(' · ');
}

/** "left" alone has another meaning in the catalogue: what is left over. */
const WAYS: Record<string, string> = { up: 'up', down: 'down', left: 'to the left', right: 'to the right' };

const SMALL = { ...LABEL, fontSize: 'var(--n-fs-meta)' };

export function DesktopStepFields({ action, draft, disabled, inputStyle, onChange }: {
  action: CanonicalDesktopAction;
  draft: DesktopDraft;
  disabled: boolean;
  inputStyle: React.CSSProperties;
  onChange: (next: DesktopDraft) => void;
}) {
  const set = (part: Partial<DesktopDraft>) => onChange({ ...draft, ...part });
  const secondLabel = action === 'drag' ? 'Desktop drop target' : action === 'set_value' ? 'Desktop value' : '';
  const changes = !DESKTOP_READ_ACTIONS.has(action) && !DESKTOP_SYSTEM_ACTIONS.has(action) && action !== 'launch';
  return (
    <>
      {secondLabel && (
        <>
          <label style={SMALL} htmlFor="operator-desktop-second">{say(secondLabel)}</label>
          <input id="operator-desktop-second" value={draft.second} disabled={disabled} maxLength={512}
            onChange={(event) => set({ second: event.target.value })} style={inputStyle} />
        </>
      )}
      {takesLevel(action) && (
        <>
          <label style={SMALL} htmlFor="operator-desktop-level">Level in percent</label>
          <input id="operator-desktop-level" type="number" min={0} max={100} step={1} value={draft.level} disabled={disabled}
            onChange={(event) => set({ level: event.target.value })} style={inputStyle} />
        </>
      )}
      {action === 'volume_mute' && (
        <>
          <label style={SMALL} htmlFor="operator-desktop-sound">Sound</label>
          <select id="operator-desktop-sound" value={draft.muted ? 'off' : 'on'} disabled={disabled}
            onChange={(event) => set({ muted: event.target.value === 'off' })} style={inputStyle}>
            <option value="off">{say('sound off')}</option>
            <option value="on">{say('sound on')}</option>
          </select>
        </>
      )}
      {DESKTOP_SYSTEM_ACTIONS.has(action) && (
        <div style={{ ...note, gridColumn: '1 / -1', color: 'var(--ink-2)' }}>
          This changes the computer itself. Only Windows has it; on another system the plan is refused.
        </div>
      )}
      {action === 'scroll' && (
        <>
          <label style={SMALL} htmlFor="operator-desktop-direction">Scroll direction</label>
          <select id="operator-desktop-direction" value={draft.direction} disabled={disabled}
            onChange={(event) => set({ direction: event.target.value })} style={inputStyle}>
            {DESKTOP_DIRECTIONS.map((one) => <option key={one} value={one}>{say(WAYS[one])}</option>)}
          </select>
          <label style={SMALL} htmlFor="operator-desktop-notches">Scroll notches</label>
          <input id="operator-desktop-notches" type="number" min={1} max={20} step={1} value={draft.notches} disabled={disabled}
            onChange={(event) => set({ notches: event.target.value })} style={inputStyle} />
        </>
      )}
      {DESKTOP_WINDOW_ACTIONS.has(action) && (
        <>
          <label style={SMALL} htmlFor="operator-desktop-window">Only in window</label>
          <input id="operator-desktop-window" value={draft.window} disabled={disabled} maxLength={512}
            placeholder={say('its title, or empty for the whole desktop')}
            onChange={(event) => set({ window: event.target.value })} style={inputStyle} />
        </>
      )}
      {changes && (
        <label style={{ ...note, gridColumn: '1 / -1' }}>
          <input type="checkbox" checked={draft.foreground} disabled={disabled}
            onChange={(event) => set({ foreground: event.target.checked })} />{' '}
          May take the front of the screen, the keyboard focus and the pointer
          {DESKTOP_FOREGROUND_ACTIONS.has(action) && <> <span>(this action needs it)</span></>}
        </label>
      )}
    </>
  );
}

interface DesktopHold {
  state: 'idle' | 'agent' | 'human';
  running: boolean;
  step: number;
  steps: number;
  action: string;
  window: string;
}

function readHold(value: unknown): DesktopHold | null {
  if (typeof value !== 'object' || value === null) return null;
  const raw = value as Record<string, unknown>;
  if (raw.state !== 'idle' && raw.state !== 'agent' && raw.state !== 'human') return null;
  const count = (one: unknown) => (Number.isSafeInteger(one) && Number(one) >= 0 ? Number(one) : 0);
  const text = (one: unknown) => (typeof one === 'string' ? one.slice(0, 240) : '');
  return { state: raw.state, running: raw.running === true, step: count(raw.step), steps: count(raw.steps),
    action: text(raw.action), window: text(raw.window) };
}

/** Who has the desktop, with the owner's way to take it and to hand it back. */
export function DesktopHoldBar() {
  const [hold, setHold] = useState<DesktopHold | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');
  const asked = useRef(0);

  useEffect(() => {
    let live = true;
    const look = () => {
      const mine = asked.current;
      void apiGet('/api/desktop/session', { admin: true }).then((value) => {
        // An answer from before the owner pressed the button would show the old state again.
        if (live && mine === asked.current) setHold(readHold(value));
      }).catch(() => { if (live && mine === asked.current) setHold(null); });
    };
    look();
    const timer = window.setInterval(look, 2_000);
    return () => { live = false; window.clearInterval(timer); };
  }, []);

  const change = async (take: boolean) => {
    asked.current += 1;
    setBusy(true);
    setProblem('');
    try {
      const answer = await (take ? apiPost('/api/desktop/takeover', {}, { admin: true })
        : apiPost('/api/desktop/handback', {}, { admin: true }));
      setHold(readHold(answer));
    } catch {
      setProblem(take ? say('The hub did not confirm the takeover. Use Stop all agents at the top of the page.')
        : say('The hub did not confirm the handback. You still have the desktop.'));
    } finally {
      asked.current += 1;
      setBusy(false);
    }
  };

  if (!hold) return problem ? <div role="alert" style={{ ...note, color: 'var(--red)' }}>{problem}</div> : null;
  const human = hold.state === 'human';
  return (
    <div style={{ margin: '6px 0' }}>
      <div role="status" aria-label="who has the desktop" style={{ ...note, color: 'var(--ink-2)' }}>
        {human && !hold.running && <>You have the desktop. Nerva plans and does nothing on it until you hand it back.</>}
        {human && hold.running && <>You have the desktop. The last step is still ending.</>}
        {hold.state === 'agent' && [`Nerva is working on the desktop, step ${hold.step} of ${hold.steps}`, hold.action, hold.window]
          .filter(Boolean).join(' · ')}
        {hold.state === 'idle' && <>Nobody is working on the desktop.</>}
      </div>
      <button className="tool-btn" type="button" disabled={busy} onClick={() => { void change(!human); }} style={{ marginTop: 4 }}>
        {human ? say('Hand the desktop back') : say('Take control of the desktop')}
      </button>
      {problem && <div role="alert" style={{ ...note, color: 'var(--red)' }}>{problem}</div>}
    </div>
  );
}
