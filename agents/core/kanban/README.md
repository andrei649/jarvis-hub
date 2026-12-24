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
the default board; explicit requests can target another board.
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

This is an integration in progress. Proposing by itself on boards other than the default, FileScope workspaces/projects, goal judging,
channel delivery and the board/dashboard/native
consumers still need their Nerva bindings. Unsupported effects return errors;
the private upstream launcher/Git implementations are not activated. Dead
launcher bodies after explicit unresolved seams were removed; the pinned
reference remains the source for the remaining adapters.

A dispatch pass has four phases: reclaim, wake, promote, propose. The first three are
`KanbanDispatcher.watch()`: every board, off the event loop, whenever `llm.kanban` is on, whatever
the dispatch switches say. `AutonomyCoordinator.watch_boards()` runs it once a tick beside the
worker loop, which can be busy with a turn for half an hour; under the emergency stop it waits.
A board that cannot be read is named once in the log and does not hold up the others.

A date (`schedule --at`, `wake_at` in the task PATCH) is part of the `scheduled` event that parked the
card, so it survives a restart and a board archive, and the newest event replaces an older date.
`wakes.wake_due` lets the card go through `unblock_task`, which looks at its parents again, and records
`deadline_woken` in the same write. An import wakes what is overdue before it holds the cards.

`boards pause` (PATCH `dispatch_paused`) is kept in `nerva_board_state` in the board's database, not in
`board.json`, which an approval covers. A paused board proposes nothing; its approved rows stay approved
(`AutonomyWorker.hold_kind`) and take no capacity from other boards. The archive carries the pause.
A board that cannot be read counts as paused; lists show `dispatch_paused: null` for it.

Reclaim lets go of
every card whose worker is provably gone: the OS lock of its receipt is free, or,
for a claim without a usable receipt, the claim ran out and no heartbeat came for
15 minutes. `tick()` proposes on the default board only. `recover_interrupted()` is the one way a card leaves a run from outside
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
