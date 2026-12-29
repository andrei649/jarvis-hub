# Pinned Hermes Kanban integration

Source: NousResearch/hermes-agent at
`59b2aeef6c7a3ecbb2625a54c66111a56eb64e3e`. The copied SQLite, graph, run,
review, attachment and notification-storage algorithms retain the MIT notice
in `upstream/LICENSE`; the copied tools and schemas carry that notice too.

`llm.kanban` is a boolean setting, default false. With the agent tool loop
enabled, the owner on the operator surface can edit board metadata through the
existing chat/ToolRPC surface. The fourteen pinned schemas are registered;
URL attachments require the separate default-off
`llm.kanban_network_attachments` flag. The tool proposes a signed network
approval; it does not fetch in the caller's turn. Each redirect requires a new
approval. Approved requests use DNS-pinned public HTTP(S), credential-free URLs,
identity bytes, the donor's 25 MiB cap and a 30-second deadline. Revoked settings,
kernel denial or changed worker ownership prevent publication.
The database lives under Nerva's private `data_path('kanban')`, never `~/.hermes`.
The copied CLI argument tree is available through `nerva kanban ...` and the
typed owner `/kanban ...` command. Both share the scoped state service with the
admin-only `/api/kanban` board/file APIs. The event WebSocket authenticates host,
origin and current admin authority; credentials are never accepted in its URL.
Owner board selection persists across CLI/API requests. Explicit owner chat
dispatch proposes work through the same signed queue; inbound model tools keep
their existing operator restriction. Unsupported effects return failures.
Handlers use the real caller identity and session, not model-provided identity
or ambient `HERMES_*` values. A worker needs a live scoped task/run; it cannot
switch boards, change another task's dependencies or borrow a successor's run.
Ordinary delegates and late inherited scopes cannot recreate owner authority.

A running worker can open the files attached to its own card, by the paths its
prompt names, with `file_read` only and only while its run is current; a run
resumed after an approved step has them too. They are not copied into its
workspace, cannot be listed, searched or changed there, and are read as
untrusted text. Another card's files, a symbolic link and a secret-looking name
stay refused.

A board moves between computers as one archive (`transfer.py`, `boards export|import`). Before it is
written, and again when one arrives, everything of the computer is taken out: claims, processes,
heartbeats, sessions, workspace paths, chat subscriptions, the `nerva_*` queue and approval tables.
An arriving board is put together in `kanban/importing` (one import at a time) and renamed into place,
so a killed import leaves no board; the next import clears what it left. It is always a new one, its rows are read into a database made here, and every card a
dispatcher would start is held (`needs_input`) until the owner unblocks it.

The preserved state API includes boards, durable task/review lifecycle,
dependencies, atomic claims, stale-run refusal, comments/events, inline
attachments and notification records. Metadata tools execute off the event
loop, and results are fenced as untrusted board content by the existing loop.

`llm.kanban_dispatch` separately enables durable worker intake, default false.
The existing coordinator and admin-only `POST /api/autonomy/kanban/dispatch`
share one dispatcher. Each proposal carries the exact worker prompt in the
existing signed approval queue. Approval never claims the board until actual
execution; changed task input/dependencies refuse the old approval. Workers
use isolated sessions, task-owned model pins, exact run ownership, heartbeat,
timeout/cancellation accounting and review reservation. Total and per-agent
capacity includes pending proposals on every board. The default watcher intakes
the default board, and on every other board the cards that a date let go on (see below);
explicit requests can target any board.
The enabled coordinator runs approved board turns concurrently through the same
signed queue claims and execution permits. Total and per-agent budgets include
durable running queue rows; excess approvals wait. A strict host worker lock
prevents overlapping dispatcher batches. Ordinary kinds retain serial execution.
While an approved board turn runs, a later signed board approval can use a free
slot within the tick's admission limit. The same live gates, total cap and
per-agent cap apply.
A zero total or per-agent budget withholds board execution and new proposals
rather than substituting a larger default. Safe mode disables both
board, dispatch and network opt-ins and clamps these budgets to the stricter
shipped value. Cancelling a live board worker releases its owned board claim
and atomically settles the same running queue execution as failed, so new work
does not wait for crash recovery. A successor or externally settled queue row
is preserved; unavailable storage retains the existing crash-reaper fallback.

This is an integration in progress. FileScope workspaces/projects
and the native consumers still need their Nerva bindings. Unsupported effects return errors;
the private upstream launcher/Git implementations are not activated. Dead
launcher bodies after explicit unresolved seams were removed; the pinned
reference remains the source for the remaining adapters.

**A goal card is finished by a judge** (`judge.py`, H323). The rule is `judge.settle`, called inside the write
transaction of `complete_task` and `request_review`: it raises `VerdictNeeded` unless the caller holds a verdict
(`goal_judged` event) on exactly this hand-off (card text, attachments, summary, result, metadata, run) that nothing
used yet, or the owner's acceptance (`goal_accepted`). Whoever calls these two through a door goes through
`judge.hand_in`, which asks the model and calls again: the board tools, the CLI and `/kanban`, the task PATCH and
the bulk move. A new door that does not is refused, not waved through. The judge is one `run_oneshot` on the strict
local rail in an empty context, so a card's model pin or effort does not reach it. No answer, or no single JSON
verdict, is not a yes. A worker whose hand-off nobody could judge, or that spent its refusals, is blocked
(`needs_input`); a turn that ends without a hand-in is followed by another in the same conversation
(`KanbanDispatcher._turns`), up to `goal_max_turns` and within the card's runtime limit. A hand-in outlives the turn that
made it, since a turn has two minutes by default and a judge may be slower; `_turns` waits for it (`judge.settled`) and the next turn
starts with the reason of a refusal. `accept_unjudged` and `complete --accept` exist for the owner only; no tool has them.
They also finish a goal card in `triage`, where the donor's block counter puts it the second time nobody could judge it.

**Review is a state** (H468, H167). `request_review`, `request_changes` and `reopen_review_task` compare the card in
their own write transaction. A claim that starts with `nerva:` counts as live there whatever `force` says: only the
run itself (`expected_run_id`) ends it, or `KanbanDispatcher.force_review`, which takes the road of
`recover_interrupted(stop_active=True)` with a `ReviewHandoff`. The end of the run, the move, `nerva_hub_recovery` and
`review_forced` (`by`, `reason`, `run_id`, `worker`, `how`, `submission_id`) are one write; the worker's turn is stopped
after it. `by` is the profile of the scope, never text of the caller, and no board tool can force. The owner's verdict
is `request_changes(owner=...)` on a card that waits in `review`; it never ends a reviewer's run. A hand-in that names no
reviewer goes to the one before it (`_prior_reviewer`), also after a plain reopen. A verdict writes its
event, its run and the `CHANGES REQUESTED:` comment together. `reviewed_event` binds a decision to the
`review_requested` event that was read. After a move through review `withdraw_proposals` rejects what the queue still
asks the owner for the lane the card has left. An owner who finishes or archives a card with a folder passes
`keep_workspace`: nothing is removed.

**Triage** (H469). `planner.py` holds the prompts and the clamp behind `estimate`, `specify` and `decompose`: one
`run_oneshot` each on the local rail, 1024 tokens at most, an answer of another shape changes nothing. `decompose` gets
the agents with their descriptions (`agent_card.description`) and answers with 2 to 5 cards or with the card written
out; an unknown agent becomes the default assignee, a repeated title or a need of a later card is no plan. `triage.py`
is the one way there for the routes, the CLI, `/kanban` and the hub's own pass: it reads the card, spends one request of
`llm.kanban_planning_daily`, asks, and writes only when title and body are still the ones that were read (compared
inside the write). The count is one row of `nerva_board_state` in the default board, taken before the request and given
back when no model server was reached with it (`PlannerUnavailable.counts`). A model that thought until its answer was
used up, or that failed on its server, was reached. `AutoPass` runs at the end of
`KanbanDispatcher.tick()` when `auto_decompose` is on, asks `_admission_limits` before each card and again before
the write, and skips cards with a run, a block or an earlier plan. A card it has no plan for gets `triage_declined` with a
digest of its text and is left alone while that is the same; an import marks every card in triage that way. Without a
model it waits 5 minutes, doubled up to an hour. With `auto_promote_children` off the new cards are blocked in the write that makes
them (`hold`); left in `todo` the next pass would promote them.

**A swarm** (`swarm.py`, H470) is a graph of ordinary cards, made in one transaction through `task_creation`: a root
that is done, the workers under it, the verifier under all of them, the synthesizer under the verifier. They share
`workflow_template_id = 'swarm:<root>'`, with the part in `current_step_key`. No table, no scheduler: gate, dispatch,
approval and recovery are the board's. `swarm.settle`, inside `complete_task`, refuses the end of a verifier's run
without `{"verified": true}` in the metadata; a call without a run id is the owner's and passes. The blackboard is the
comments on the root that start with `[swarm:blackboard]`; the first one is the plan. `swarm.allows` is the only case
in which a worker reaches another card: it reads cards of its own swarm and adds a bounded entry to that blackboard.

**Updates** (`notifier.py`, H323) go out from `watch_boards()`, after the watch. A `kanban_notify_subs` row holds a
name in `chat_id` (`home` or `#name` of `channels.directory`), never a chat; the chat is resolved when a message
leaves. `_claim` moves the donor's cursor and writes `sending` to `nerva_board_updates` in one write; `_settle` puts
the cursor back only after a refusal that proves non-delivery and waits longer each time (up to an hour). A pass
holds `nerva-host-updates.dispatch.lock`, so a `sending` it finds belongs to a dead hub: it becomes `unknown` and is
not sent again. Subscriptions of cards that were done or
blocked for 30 days are removed once a day. The row of a card in `nerva_board_updates` goes with its subscription
or with the card (`notifier.forget`).

**Chats** (`chats.py`, H472). A row with platform `session` and `session:<id>` in `chat_id` is a conversation of this hub;
its route is in `delivery_metadata`, and `_tick_principal` confirms the owner again before anything is said there. The
scheduler job `board-chats` makes the pass under its own lock (`nerva-host-chats`): lines first, then the turns, one at a
time. `last_ping_event_id` moves before a line leaves, `last_event_id` before a turn starts (`session.board_wake` in the
kernel, one delivery of the interrupt budget, `session_heartbeat.run_turn` with the card as attached content). A held turn
moves nothing and is written down as `held` with its reason. `metadata.card` names the card the owner subscribed, so an
inherited row starts no turn. `chats.follow` notes a conversation that goes on under another id; the next pass,
or a `notify-` command before it, rewrites the rows, because it is called on the hub's loop and a board can be locked by another process.

A dispatch pass has four phases: reclaim, wake, promote, propose. The first three are
`KanbanDispatcher.watch()`: every board, off the event loop, whenever `llm.kanban` is on, whatever
the dispatch switches say. `AutonomyCoordinator.watch_boards()` runs it once a tick beside the
worker loop, which can be busy with a turn for half an hour; under the emergency stop it waits.
A board that cannot be read is named once in the log and does not hold up the others.

A date (`schedule --at`, `wake_at` in the task PATCH) is part of the `scheduled` event that parked the
card, so it survives a restart and a board archive, and the newest event replaces an older date.
`wakes.wake_due` lets the card go through `unblock_task`, which looks at its parents again, and records
`deadline_woken` in the same write. An import wakes what is overdue before it holds the cards.

`tick()` proposes on the default board, and on the others only the cards of `wakes.gone_on`: a date let them go on, and
they are not done. A card that cannot start (`start_refusal`, or `store.worker_input` raises: a folder outside the file
roots, an archived project; or the kernel or the policy refuses to ask) is left with its reason in `skipped` and does not stop the pass for the others; a dated one
gets a `start_held` event, once for each reason in a row. `preview_board` asks the same questions. A pass nobody asked
for (`by_hub`) leaves a card alone whose proposal the owner rejected, until its input or its history changes.

`GET /api/kanban/events` is the event socket read page by page, for `nerva kanban watch|tail` (`agents/cli/kanban_watch.py`).
A reader holds only its cursor; nothing is stored for it.

`boards pause` (PATCH `dispatch_paused`) is kept in `nerva_board_state` in the board's database, not in
`board.json`, which an approval covers. A paused board proposes nothing; its approved rows stay approved
(`AutonomyWorker.hold_kind`) and take no capacity from other boards. The archive carries the pause.
A board that cannot be read counts as paused; lists show `dispatch_paused: null` for it.

Reclaim lets go of
every card whose worker is provably gone: the OS lock of its receipt is free, or,
for a claim without a usable receipt, the claim ran out and no heartbeat came for
15 minutes. `recover_interrupted()` is the one way a card leaves a run from outside
(HTTP `reclaim`, `runs/{id}/terminate`, `reassign` and `bulk` with `reclaim_first`,
CLI `reclaim`, `reassign --reclaim`): it compares the run id in the board's write
transaction and holds the card as `needs_input`; the pinned `reclaim_task`, which
signals by process id and requeues, is not bound. With `stop_active` a live run is
ended on the board first and its turn is cancelled after that, or at its next
heartbeat when it runs in another process. Every board tool of a worker checks
that its run is still the current one. Recovery needs `llm.kanban` and the queue,
not the dispatch switches.

The circuit breaker is `_record_task_failure`: a card's `max_retries`, else the
limit of its dispatch (`dispatch --failure-limit`), else `llm.kanban_failure_limit`.
A card stays stopped at the limit it stopped at, whatever is set later, until the
owner unblocks or reassigns it. Cancelling a turn (shutdown) does not count.

Diagnostics are stateless rules (`upstream/kanban_diagnostics.py`) that write nothing. `diagnostic_actions.py`
adds to each action what the page does with it (`does`, `tab`, `needs`), whether it can be done now
(`enabled`, `disabled_reason`) and the `state` of the card that was read. `POST /tasks/{id}/diagnostic-action`
works the warnings out again, refuses an older `state` or an action that is not offered or is off, and goes
through the same recovery, dispatch and board writes as the other routes: a worker is stopped by
`recover_interrupted` with its run id, and `dispatch` only proposes. Giving a card to another agent takes back
the question about the old agent's start.

Restart recovery reconnects an interrupted proposal-to-queue handoff by its
durable submission identity. A terminal queue attempt releases only its own
still-current run on the next intake. Existing queue reaping handles stranded
executions; no queue ID is represented as a worker PID. Synthetic tests verify
this adaptation; no real provider, live worker or service was activated.

Static review: dynamic SQL uses parameter-bound values, fixed placeholder
lists and allowlisted identifiers. Internal graph/table/workspace identifier
guards reject injected names. Narrow Bandit annotations document these
expressions, read-only bounded process probes and best-effort bookkeeping;
no global scan exclusion or baseline relaxation was introduced.

Rollback: revert the optional package, setting, ToolRPC registration and new
profile/guidance branches together. Existing Nerva queues, sessions and user
data are not migrated or deleted by this port.
