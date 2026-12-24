/* The per-turn learning loop in words: is it on, when did it last review a turn, and why was the
   last turn not reviewed. Shared by the COGNITION and SELF-IMPROVEMENT panels; the reason codes are
   BackgroundReviewer's (agents/core/learning/background_review.py). */

export type ReviewOutcome = { ran?: boolean; reason?: string; trigger?: string; kept?: number; ts?: number | null };
export type LearningState = {
  /** the two switches; undefined = not known, so nothing is claimed about them */
  enabled?: boolean;
  reviewEnabled?: boolean;
  outcome?: ReviewOutcome | null;
  lastReviewAt?: number | null;
};

const REASONS: Record<string, string> = {
  llm_error: 'the review needs a local model and none answered. Reviews never leave this machine.',
  llm_timeout: 'the local model did not finish in time.',
  daily_budget: 'the daily limit was reached (learning.review_daily_budget).',
  reviews_off: 'the daily limit is set to 0 (learning.review_daily_budget), which switches reviews off.',
  daily_budget_cut_off: 'the daily limit was reached, and at least half of it went to answers the local model cut off or left malformed. If they were cut off, raise learning.review_max_tokens.',
  review_cut_off: 'the local model spent its whole answer thinking and wrote no review. Raise learning.review_max_tokens.',
  review_unparsed: 'the local model’s answer was cut off or malformed, so nothing was kept. If it was cut off, raise learning.review_max_tokens.',
  superseded: 'a new message arrived before the review finished, so it was stopped.',
  reply_failed: 'the reply was an error message or opened like one, so there was nothing to review.',
  approvals_off: 'the approval mode is off, which pauses Nerva’s own work.',
  no_tools: 'learning.review_tools lets the review use nothing.',
  paused: 'the emergency stop is on.',
  images: 'its conversation holds an image, and such conversations are not reviewed.',
  imported: 'its conversation was imported or continues an imported one, and those are not reviewed.',
};

const when = (ts?: number | null) => {
  const seconds = Number(ts);
  if (!Number.isFinite(seconds) || seconds <= 0) return '';
  return new Date(seconds * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
};

export function learningSentences({ enabled, reviewEnabled, outcome, lastReviewAt }: LearningState): string {
  const said: string[] = [];
  if (enabled === false) said.push('The learning loop is off: Cognition is switched off (cognition.enabled).');
  else if (reviewEnabled === false) said.push('The learning loop is off: the per-turn review is switched off (cognition.review_enabled).');
  const at = when(outcome?.ts);
  if (outcome && outcome.ran) {
    said.push(`Last review${at ? `: ${at}` : ''}${outcome.trigger === 'refine' ? ', asked for with /refine' : ''}. ${
      outcome.kept ? `${outcome.kept} change(s) kept or put up for approval.` : outcome.kept === 0 ? 'Nothing was kept.' : ''}`.trim());
  } else if (outcome) {
    const reason = REASONS[outcome.reason || ''] || `the reason given is “${outcome.reason || 'unknown'}”.`;
    said.push(`${outcome.trigger === 'refine' ? 'The last /refine did not finish' : 'The last turn was not reviewed'}${at ? ` (${at})` : ''}: ${reason}`);
  }
  if (!outcome || !outcome.ran) {
    const last = when(lastReviewAt);
    said.push(last ? `Last review: ${last}.` : 'No turn has been reviewed since the hub started.');
  }
  return said.join(' ');
}

/** "3/20 reviews today", or without the limit when the hub does not send it. */
export const reviewsToday = (count?: number, limit?: number) =>
  `${count ?? 0}${limit == null ? '' : `/${limit}`} reviews today`;

export function LearningNote(state: LearningState) {
  return <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '2px 0 6px' }}>{learningSentences(state)}</div>;
}
