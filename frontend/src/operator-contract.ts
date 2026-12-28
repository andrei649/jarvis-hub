export type DesktopOutcome = 'proposed' | 'queued' | 'blocked' | 'failed' | 'partial' | 'executed';
export type DesktopOutcomeContext = 'preview' | 'run';
export const DESKTOP_ACTIONS = [
  'read', 'locate', 'list_windows', 'list_apps', 'click', 'type', 'set_value', 'scroll', 'focus', 'focus_app', 'key',
  'double_click', 'right_click', 'middle_click', 'drag', 'launch',
  'volume_set', 'volume_mute', 'brightness_set', 'media_playpause', 'media_next', 'media_prev', 'lock_screen', 'sleep_display',
] as const;
export type CanonicalDesktopAction = typeof DESKTOP_ACTIONS[number];

export const DESKTOP_READ_ACTIONS: ReadonlySet<string> = new Set(['read', 'locate', 'list_windows', 'list_apps']);
/** These take the front of the screen or the pointer, and the step has to say so. */
export const DESKTOP_FOREGROUND_ACTIONS: ReadonlySet<string> = new Set(
  ['key', 'focus', 'focus_app', 'drag', 'double_click', 'right_click', 'middle_click']);
/** These can be held to one window. */
export const DESKTOP_WINDOW_ACTIONS: ReadonlySet<string> = new Set(['read', 'locate', 'click', 'type', 'set_value', 'scroll',
  'focus', 'key', 'drag', 'double_click', 'right_click', 'middle_click']);
/** These change the computer itself: no window, no control, and they do not take the front. Only on Windows. */
export const DESKTOP_SYSTEM_ACTIONS: ReadonlySet<string> = new Set(['volume_set', 'volume_mute', 'brightness_set',
  'media_playpause', 'media_next', 'media_prev', 'lock_screen', 'sleep_display']);
export const DESKTOP_DIRECTIONS = ['down', 'up', 'left', 'right'] as const;

/** The arguments of each action in the order the hub keeps them (agents/core/desktop_operator.py). */
const REQUIRED: Record<CanonicalDesktopAction, readonly string[]> = {
  read: ['query'], locate: ['query'], list_windows: [], list_apps: [], click: ['name'], type: ['name', 'text'],
  set_value: ['name', 'value'], scroll: ['name', 'direction'], focus: ['name'], focus_app: ['window'], key: ['chord'],
  double_click: ['name'], right_click: ['name'], middle_click: ['name'], drag: ['name', 'to'], launch: ['app'],
  volume_set: ['level'], volume_mute: ['on'], brightness_set: ['level'], media_playpause: [], media_next: [], media_prev: [],
  lock_screen: [], sleep_display: [],
};

export interface CanonicalDesktopStep {
  action: CanonicalDesktopAction;
  args: Record<string, string | number | boolean>;
}

export interface SafeDesktopElement {
  role?: string;
  name?: string;
}

export interface SafeDesktopStepResult {
  source?: string;
  text?: string;
  count?: number;
  truncated?: boolean;
  elements?: SafeDesktopElement[];
  element?: SafeDesktopElement;
  /** What is open: each window's text for a step, or each program with its windows. */
  open?: string[];
  /** Whether the front of the screen stayed as it was; null when this system does not say. */
  focusKept?: boolean | null;
}

export interface SafeDesktopRanStep {
  action?: string;
  status: string;
  reason?: string;
  /** What the reason means, when the hub says it. */
  detail?: string;
  result?: SafeDesktopStepResult;
}

export interface SafeDesktopResult {
  ok?: boolean;
  reason?: string;
  /** What to do about the reason, when the hub says it (which setting to fill in). */
  detail?: string;
  task_id?: string;
  approval_required?: boolean;
  ran: SafeDesktopRanStep[];
}

const MAX_STEPS = 20;
const MAX_ACTION = 64;
const MAX_ARGUMENT = 512;
const MAX_TYPE_TEXT = 4_000;
const MAX_REASON = 240;
const MAX_DETAIL = 300;
const MAX_TASK_ID = 128;
const MAX_SOURCE = 64;
const MAX_READ_TEXT = 1_000;
const MAX_ELEMENTS = 10;
const MAX_ELEMENT_FIELD = 120;
const MAX_OPEN = 64;
const MAX_WINDOW_FIELD = 240;
const APP_KEY = /^[a-z][a-z0-9_]{0,31}$/;

const GOVERNANCE_REASONS = new Set([
  'approval_required',
  'desktop_host_disabled',
  'desktop_app_launchers_not_set',
  'app_not_allowlisted',
  'desktop_proposal_unavailable',
  'kernel_required',
  'injection_detected',
  'unified_action_api_disabled',
  'action_kernel_disabled',
  'contract_denied',
  'contract_error',
  'kernel_refused',
  'foreground_grant_required',
  'chord_refused_by_policy',
  'human_control',
]);
const GOVERNANCE_STATUSES = new Set(['blocked', 'denied', 'refused']);
const SAFE_STEP_STATUSES = new Set(['ran', 'blocked', 'failed', 'skipped', 'queued', 'denied', 'refused', 'not_run']);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function exactKeys(value: Record<string, unknown>, expected: readonly string[]): boolean {
  const actual = Object.keys(value);
  return actual.length === expected.length && actual.every((key) => expected.includes(key));
}

function boundedString(value: unknown, cap: number): string | undefined {
  return typeof value === 'string' ? value.slice(0, cap) : undefined;
}

function normalizedRequiredString(value: unknown, label: string): string {
  if (typeof value !== 'string') throw new Error(`invalid_${label}`);
  const normalized = value.trim();
  if (!normalized || normalized.length > MAX_ARGUMENT) throw new Error(`invalid_${label}`);
  return normalized;
}

function canonicalizeStep(value: unknown): CanonicalDesktopStep {
  if (!isRecord(value) || !exactKeys(value, ['action', 'args'])) throw new Error('invalid_step');
  if (typeof value.action !== 'string' || value.action.length > MAX_ACTION) throw new Error('invalid_action');
  const action = value.action.trim().toLowerCase();
  if (!isRecord(value.args)) throw new Error('invalid_args');
  const given = value.args;
  if (!(DESKTOP_ACTIONS as readonly string[]).includes(action)) throw new Error('unsupported_action');
  const known = action as CanonicalDesktopAction;
  const required = REQUIRED[known];
  const optional = [
    ...(known === 'scroll' ? ['notches'] : []),
    ...(DESKTOP_WINDOW_ACTIONS.has(known) ? ['window'] : []),
    ...(DESKTOP_READ_ACTIONS.has(known) || DESKTOP_SYSTEM_ACTIONS.has(known) || known === 'launch' ? [] : ['foreground']),
  ];
  const keys = Object.keys(given);
  if (required.some((key) => !keys.includes(key)) || keys.some((key) => !required.includes(key) && !optional.includes(key))) {
    throw new Error('invalid_args');
  }
  if (DESKTOP_FOREGROUND_ACTIONS.has(known) && given.foreground !== true) throw new Error('foreground_grant_required');
  const args: CanonicalDesktopStep['args'] = {};
  for (const key of [...required, ...optional]) {
    if (key in given) args[key] = canonicalArgument(key, given[key]);
  }
  return { action: known, args };
}

function canonicalArgument(key: string, value: unknown): string | number | boolean {
  if (key === 'foreground') {
    if (value !== true) throw new Error('invalid_foreground');
    return true;
  }
  if (key === 'notches') {
    if (typeof value !== 'number' || !Number.isInteger(value) || value < 1 || value > 20) throw new Error('invalid_notches');
    return value;
  }
  if (key === 'level') {
    if (typeof value !== 'number' || !Number.isInteger(value) || value < 0 || value > 100) throw new Error('invalid_level');
    return value;
  }
  if (key === 'on') {
    if (typeof value !== 'boolean') throw new Error('invalid_on');
    return value;
  }
  if (key === 'text' || key === 'value') {
    if (typeof value !== 'string' || value.length > (key === 'text' ? MAX_TYPE_TEXT : MAX_ARGUMENT)) throw new Error(`invalid_${key}`);
    return value;
  }
  const text = normalizedRequiredString(value, key);
  if (key === 'app') {
    if (!APP_KEY.test(text.toLowerCase())) throw new Error('invalid_app');
    return text.toLowerCase();
  }
  if (key === 'direction' && !(DESKTOP_DIRECTIONS as readonly string[]).includes(text)) throw new Error('invalid_direction');
  return text;
}

export function canonicalizeDesktopSteps(steps: unknown): CanonicalDesktopStep[] {
  if (!Array.isArray(steps) || steps.length === 0 || steps.length > MAX_STEPS) {
    throw new Error('invalid_steps');
  }
  return steps.map(canonicalizeStep);
}

export function desktopPlanSignature(steps: unknown): string {
  return JSON.stringify(canonicalizeDesktopSteps(steps));
}

function boundedTaskId(value: unknown): string | undefined {
  if (typeof value === 'string') {
    const normalized = value.trim();
    return normalized ? normalized.slice(0, MAX_TASK_ID) : undefined;
  }
  if (typeof value === 'number' && Number.isFinite(value) && value > 0) {
    return String(value).slice(0, MAX_TASK_ID);
  }
  return undefined;
}

function isGovernanceRefusal(result: Record<string, unknown>): boolean {
  if (result.approval_required === true || result.blocked === true || result.denied === true || result.refused === true) {
    return true;
  }
  return (typeof result.reason === 'string' && GOVERNANCE_REASONS.has(result.reason))
    || (typeof result.status === 'string' && GOVERNANCE_STATUSES.has(result.status));
}

export function reduceDesktopOutcome(
  context: DesktopOutcomeContext,
  result: unknown,
  submitted: number | readonly CanonicalDesktopStep[],
): DesktopOutcome {
  if (context === 'preview') return 'proposed';
  const record = isRecord(result) ? result : {};
  const rawRan = Array.isArray(record.ran) ? record.ran : [];
  let ranCount = 0;
  for (const entry of rawRan) {
    if (isRecord(entry) && entry.status === 'ran') ranCount += 1;
  }
  const approvalRequired = record.approval_required === true || record.reason === 'approval_required';
  const taskId = boundedTaskId(record.task_id);
  let submittedSteps: CanonicalDesktopStep[] | null = null;
  if (Array.isArray(submitted)) {
    try {
      submittedSteps = canonicalizeDesktopSteps(submitted);
    } catch {
      submittedSteps = null;
    }
  }

  if (ranCount === 0 && approvalRequired && taskId) return 'queued';
  if (
    submittedSteps !== null
    && record.ok === true
    && rawRan.length === submittedSteps.length
    && ranCount === submittedSteps.length
    && rawRan.every((entry, index) => (
      isRecord(entry)
      && entry.status === 'ran'
      && entry.action === submittedSteps[index].action
    ))
  ) return 'executed';
  if (ranCount > 0) return 'partial';
  if (isGovernanceRefusal(record)) return 'blocked';
  return 'failed';
}

function sanitizeElement(value: unknown): SafeDesktopElement | undefined {
  if (!isRecord(value)) return undefined;
  const element: SafeDesktopElement = {};
  const role = boundedString(value.role, MAX_ELEMENT_FIELD);
  const name = boundedString(value.name, MAX_ELEMENT_FIELD);
  if (role !== undefined) element.role = role;
  if (name !== undefined) element.name = name;
  return Object.keys(element).length ? element : undefined;
}

function sanitizeNestedResult(value: unknown, action: string | undefined): SafeDesktopStepResult | undefined {
  if (!isRecord(value)) return undefined;
  const safe: SafeDesktopStepResult = {};
  const source = boundedString(value.source, MAX_SOURCE);
  if (source !== undefined) safe.source = source;
  if (action === 'read') {
    const text = boundedString(value.text, MAX_READ_TEXT);
    if (text !== undefined) safe.text = text;
  }
  if (
    typeof value.count === 'number'
    && Number.isSafeInteger(value.count)
    && value.count >= 0
  ) safe.count = value.count;
  if (typeof value.truncated === 'boolean') safe.truncated = value.truncated;
  if (Array.isArray(value.elements)) {
    const elements = value.elements.slice(0, MAX_ELEMENTS)
      .map(sanitizeElement)
      .filter((entry): entry is SafeDesktopElement => entry !== undefined);
    if (elements.length) safe.elements = elements;
  }
  // The element of a step that acted is its name alone.
  const element = typeof value.element === 'string' ? { name: value.element.slice(0, MAX_ELEMENT_FIELD) } : sanitizeElement(value.element);
  if (element) safe.element = element;
  const listed = Array.isArray(value.windows) ? value.windows : Array.isArray(value.apps) ? value.apps : [];
  const open = listed.slice(0, MAX_OPEN).filter(isRecord).map((row) => (
    boundedString(row.window, MAX_WINDOW_FIELD)
    ?? [boundedString(row.app, MAX_WINDOW_FIELD), typeof row.windows === 'number' ? row.windows : undefined]
      .filter((part) => part !== undefined).join(' · ')));
  if (open.length) safe.open = open;
  const kept = value.focus_kept;
  if (typeof kept === 'boolean') safe.focusKept = kept;
  else if (kept === null) safe.focusKept = null;
  return Object.keys(safe).length ? safe : undefined;
}

function sanitizeRanStep(value: unknown): SafeDesktopRanStep | undefined {
  if (!isRecord(value)) return undefined;
  const action = boundedString(value.action, MAX_ACTION);
  const normalizedStatus = typeof value.status === 'string' ? value.status.trim().toLowerCase() : '';
  const safe: SafeDesktopRanStep = {
    status: SAFE_STEP_STATUSES.has(normalizedStatus) ? normalizedStatus : 'unknown',
  };
  if (action !== undefined) safe.action = action;
  const reason = boundedString(value.reason, MAX_REASON);
  if (reason !== undefined) safe.reason = reason;
  const detail = boundedString(value.detail, MAX_DETAIL);
  if (detail) safe.detail = detail;
  const nested = sanitizeNestedResult(value.result, action?.trim().toLowerCase());
  if (nested) safe.result = nested;
  return safe;
}

export function sanitizeDesktopResult(result: unknown): SafeDesktopResult {
  const safe: SafeDesktopResult = { ran: [] };
  if (!isRecord(result)) return safe;
  if (typeof result.ok === 'boolean') safe.ok = result.ok;
  const reason = boundedString(result.reason, MAX_REASON);
  if (reason !== undefined) safe.reason = reason;
  const detail = boundedString(result.detail, MAX_DETAIL);
  if (detail) safe.detail = detail;
  const taskId = boundedTaskId(result.task_id);
  if (taskId !== undefined) safe.task_id = taskId;
  if (result.approval_required === true || result.reason === 'approval_required') {
    safe.approval_required = true;
  } else if (result.approval_required === false) {
    safe.approval_required = false;
  }
  if (Array.isArray(result.ran)) {
    safe.ran = result.ran.slice(0, MAX_STEPS)
      .map(sanitizeRanStep)
      .filter((entry): entry is SafeDesktopRanStep => entry !== undefined);
  }
  return safe;
}
