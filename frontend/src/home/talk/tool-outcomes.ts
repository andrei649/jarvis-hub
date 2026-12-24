const OUTCOMES = ['unknown', 'read_only', 'applied', 'refused', 'pending', 'not_run', 'started'] as const;

export type SavedToolOutcome = {
  readonly tool: string;
  readonly outcome: typeof OUTCOMES[number];
  readonly taskId?: number;
};

export function savedToolOutcomes(value: unknown): SavedToolOutcome[] {
  if (!Array.isArray(value)) return [];
  return value.slice(0, 32).flatMap((entry): SavedToolOutcome[] => {
    if (!entry || typeof entry !== 'object' || typeof entry.tool !== 'string' || !entry.tool.trim()) return [];
    const outcome = OUTCOMES.includes(entry.outcome)
      ? entry.outcome as SavedToolOutcome['outcome'] : 'unknown';
    return [{ tool: entry.tool, outcome,
      ...(Number.isSafeInteger(entry.task_id) && entry.task_id > 0 ? { taskId: entry.task_id } : {}) }];
  });
}

/** H678: what the hub keeps of a reply that was cut off, `text: ''` when only that it was. */
export function cutOffReply(value: any): { text: string; truncated: boolean; live?: boolean } | null {
  return value && typeof value === 'object' && typeof value.text === 'string'
    ? { text: value.text, truncated: value.truncated === true, ...(value.live === true ? { live: true } : {}) } : null;
}
