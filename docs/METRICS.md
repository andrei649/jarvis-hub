# Metrics — North-Star & Counter-Metrics

The [MOONSHOT.md](../MOONSHOT.md) §6 metric set, computed in one place and exposed
read-only. This is the meter the review (`docs/REVIEW_YEAR_ONE.md` §9.5) asked for:
the thing that turns "prove value to a user" from a slogan into a number.

- **Computation:** `agents/core/observability/north_star.py` →
  `compute_north_star(queue, run_history, tracer, *, budget=None, days=7, now=None)`.
  A pure function over existing stores — no new tables, no behaviour change,
  unit-tested offline (`tests/test_north_star.py`).
- **Endpoint:** `GET /api/metrics/north-star?days=7` (default 7, clamped 1–90).
  Open, like the sibling `/api/analytics/locality`, `/api/traces`, `/api/cost`
  meters — non-sensitive aggregate counts, and the whole app is localhost-only
  until a token is set.

## Fields

```jsonc
{
  "period": "weekly",
  "days": 7,
  "north_star": {
    "accepted_per_active_user": 4.0, // total_accepted / active_users (the north-star)
    "total_accepted": 4,             // autonomy tasks that ended in the window and did their work
    "active_users": 1                // see the n=1 caveat below
  },
  "night_shift": {                   // P1 — "works while you sleep" as a number
    "done": 2,                       // accepted actions that COMPLETED in the night window
    "pct": 0.5,                      // overnight share of accepted; null if none accepted
    "window": [23, 6]                // local-time [start, end] used (autonomy.night_start/end)
  },
  "counter_metrics": {
    "interrupt_rate_per_day": 0.286, // tasks pushed to the inbox / days  (budget ≤4/day)
    "reject_rate": 0.2,              // rejected / (accepted + rejected); null if no decisions
    "local_pct": 80,                 // RunHistory.locality(since=cutoff) — % served on-device IN THE WINDOW; null if no routed runs
    "p95_latency_ms": 48.0           // 95th pct of per-turn non-LLM total_ms; null if no traces
  },
  "interrupt_budget": { "per_day": 4, "remaining": 3 }, // null if the budget isn't wired
  "proposal_funnel": {                  // P1 diagnostic — cohort over proposals CREATED in the window
    "proposed": 4, "surfaced": 2,       // surfaced = a decision card reached the inbox (pushed)
    "accepted": 2, "rejected": 1, "pending": 1,
    "guardian_denied": 0,               // refused by the opt-in model reviewer, not by the owner
    "not_counted": 0,                   // ended without doing work: a notice, a refusal, a failure
    "surface_rate": 0.5,                // surfaced / proposed  (null if none proposed)
    "accept_rate": 0.6667               // accepted / (accepted + rejected)  (null if none resolved)
  },                                     // null if no queue
  "guardian": { "approved": 1, "denied": 0 }, // decided by the opt-in model reviewer (H485) in the window
  "activation": {                       // a property of the install, not of the window
    "installed": true,                  // there is a clock
    "inferred_start": false,            // true: it started later than the installation could have
    "activated": false,
    "seconds": null,                    // installation → first action a person accepted
    "waiting_seconds": 259200.0         // how long an install without one has waited
  },
  "raw": { "accepted": 4, "rejected": 1, "decisions": 5, "interrupts": 2, "latency_samples": 5 }
}
```

> **Only a task that did its work is accepted.** The hub ends a task as `done` when its handler answered,
> whatever the answer was. A notice of the hub itself (a service that stopped or came back, a log spike)
> is only recorded, and a task can answer that it refused, failed or had nothing to do. None of these is in
> `total_accepted`, `night_shift`, `raw.accepted`, `guardian.approved` or `accept_rate`, and none changes
> `reject_rate`. The funnel has them as `not_counted`; Today's receipt lists them as "not counted", or as
> "failed" when the task said so. A request that was taken back before it began, by the hub or with **Cancel this
> picture**, is not in `rejected` either; the receipt lists it as "not counted", like a picture that was cancelled while it was
> being made. The rule is `AutonomyWorker.task_succeeded`: the task answered with a
> success. An approved tool call whose own answer is `ok: false`, and a task that no model answered, are not.
> A task that starts longer work, such as an agent that begins to answer another hub, counts when
> the work starts. Files saved before this rule count notices too, so do not compare them with newer ones.

> **`proposal_funnel` localizes a low north-star.** The north-star counts *accepted* actions; the
> funnel says **where proposals drop off** — too few proposed (watchers quiet), proposed-but-never-
> surfaced (policy auto-handling / not pushed), or surfaced-but-rejected (proposals not useful). It is
> a *created-in-window cohort* (so `proposed` uses `created_at`, unlike `raw.accepted` which is
> resolved-in-window by `updated_at`).

> **`guardian` keeps the model reviewer's decisions apart from yours.** With `JARVIS_SMART_APPROVALS`
> on, a second model can approve or deny some requests before they reach you. What it approved and
> ran is part of `total_accepted`, like what a policy let through, and is counted again here. What it
> denied is in no `rejected`, `reject_rate`, `decisions` or `accept_rate`: you never refused it.
> The same goes for a request the hub took back before you answered, such as one whose goal run ended.

> **`night_shift` makes "works while you sleep" a reported number.** Of the accepted actions, how many
> *completed* during the local night window — the headline P1 claim, now backed by a count and a share
> instead of a slogan. It buckets each accepted task by the **local** hour of its `updated_at` (the
> stored UTC stamp converted to the server's zone — the user's clock on a single-user box), reusing the
> worker's `is_night_window()` so the split matches the same window that gated the overnight tier caps.
> `window` echoes the `[start, end]` applied (from `autonomy.night_start`/`night_end`, default 23→6).

## Activation rate over several installs (GAP-0)

**Measure:** the share of installs with a first action accepted by a person within 30 minutes
and within 7 days of installation.

- **Start.** `scripts/bootstrap.py` starts the clock once the packages are installed, before its
  check. An install made another way (Docker, the packaged app) or from before this step gets its
  clock at the next start of the hub, with `inferred_start: true`. An update, a restart or a second
  run of the installer never resets a clock. Erasing the data does: that install then has an
  inferred clock.
- **Stop.** The first yes a person gives in the approval queue, on a card with session or always
  choices, on Telegram, or to a tool-call card; and the first yes to a job that Nerva suggested or
  proposed, or to a change it proposed to one, in the first-run window, under Scheduled jobs, in chat
  or with `nerva jobs`. A job a person sets up without being asked does not count, also when they
  fill it in step by step in chat. What a policy, a standing permission or the
  guardian model lets through does not count.
- **What a new person is offered.** The first-run window proposes one harmless action, the Morning
  brief: a yes schedules it for every day, runs it once at once and shows the result, the entry in
  the signed audit log and the time since installation. It needs no model, key or network. A no
  schedules nothing, is remembered, and leaves the clock running.
- **One install.** The Observe page and `GET /api/metrics/north-star` say how long the first
  accepted action took, or how long the install has waited for it.
- **Several installs.** Each partner runs `scripts/export_partner_feedback.py ./partner-packet`
  and sends the JSON file if they agree. Its `activation` block holds `activated`, `seconds`,
  `waiting_seconds` and `inferred_start`, and no install ID or task ID. Its `onboarding` block
  lists all five first-run steps as `done`, `started` or `not_started`. Put the files in one folder:

  ```bash
  .venv/bin/python scripts/partner_activation.py ./partner-files     # --json for a script
  ```

  It prints both shares and the last first-run step of the installs without an accepted action in
  7 days. Inferred starts are a group of their own. A file without a usable clock is counted apart,
  and an install exported before 30 minutes or 7 days had passed is named as too early to tell. A
  file it cannot read is listed and makes the exit status 1. The files carry no ID, so keep one
  file per install.

The step data starts with this version: an older one recorded only finished steps, and its export
called onboarding complete after one of them.

## Sources (reused, not duplicated)

| Metric | Source | File |
|---|---|---|
| accepted / rejected / interrupts | autonomy `TaskQueue` (`status`, `result`, `pushed`, `updated_at`) | `agents/core/autonomy/queue.py` |
| % local vs cloud | `RunHistory.locality()` | `agents/core/run_history.py` |
| p95 per-turn latency | `Tracer.list()` → `timings.total_ms` | `agents/core/observability/tracer.py` |
| interrupt budget | `InterruptBudget` (≤4/day) | `agents/core/autonomy/worker.py` |
| activation (time to first governed action) | `first_action.activation_state()` | `agents/core/first_action.py` |

## Honesty caveats (by design)

- **n = 1 today.** The system is single-user, so the meter does **not** fabricate a
  fleet: `active_users` is `1` only when there is real activity in the window, else
  `0`, and `accepted_per_active_user` collapses to the raw accepted count. The
  function signature already carries `now`/`days`, so a real multi-user split slots
  in later without a rewrite.
- **No fabricated splits.** Every counter is `null` rather than a made-up value when
  its source has no data (`local_pct` until a routed run exists; `p95_latency_ms`
  until a trace exists; `reject_rate` until a decision is made).
- **Window proxy.** Decisions are windowed by each task's `updated_at` (its
  terminal/decision time) — the best available proxy; no decision-time column was
  added.

## Evidence for making the Action Kernel the default

`GET /api/metrics/kernel` counts what the kernel decided since the hub started. The
[decision](decisions/2026-09-01-action-kernel-default-rail.md) needs four weeks in a row, so the hub
also keeps the counts per day in `security/kernel_evidence.db`. The file begins with the first time both
`JARVIS_ACTION_KERNEL` and `JARVIS_UNIFIED_ACTION_API` are on, and it holds action kinds, reasons and
counts, never a title or a payload. "Forget me" leaves it alone, as it does the rest of `security/`.

```
nerva kernel evidence              # every day, every denial with its reason, and how many days in a row count
nerva kernel mark expected 3       # denial 3 was right
nerva kernel mark wrong 4          # denial 4 stopped something that should have run
```

Both commands read the data folder and need no running hub. A day counts when the hub ran, both switches
were on every time it was seen that day, no action went around the kernel, and none of its denials is marked
wrong. An approval that comes late, or is edited, does not go around the kernel: it is asked about the exact
request again when you approve or edit a card, and once more when the task starts over 24 hours after its
last answer. Each answer is signed with the exact task, and one for a text that is too long for a signed
card holds its digest. So one card can add two or three to `queued`. Counted as around the kernel are a task
that never got an answer and one that was changed in the database afterwards. A task you approved before the
switches were on and that runs after is one of the first. A day on which the hub did not run is shown as
`no data` and starts the four weeks again; today does not until it is over. The hub is seen every ten minutes,
so `hub ran` is a sum of such steps. `--json` adds `ready`, which is true when 28 days in a row count and
each of their denials is reviewed.
The 72 hour soak is a separate condition. One command runs it on a private hub with both switches on:
`python scripts/soak_report.py --start`. The soak workflow does the same with its `kernel` input.
The release check reads the verdict that this command leaves in `soak-out/`, or beside a report in
`docs/research/`. Its `72h-soak` row says PASS only when the newest soak that was asked for 72 hours or
more ran that long with the verdict PASS, every report there has a readable verdict file beside it, and the
A2 row of `BACKLOG.md` is ticked.
