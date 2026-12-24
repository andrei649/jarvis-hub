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
