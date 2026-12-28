# Sub-Agent Delegation Patterns & Lifecycle API

Nerva provides two governed entry points for delegating bounded work to isolated sub-agents on top of `agents/core/subagents.py` (`SubAgentManager`):

1. **Model-callable tool (`delegate_task`)** — implemented in `agents/core/delegate_tool.py` (opt-in via `llm.delegate_task`, default `false`). Available only to an owner operator turn (`operator/owner`) and dynamically advertises live concurrency slots (`cap`, `active`, `free`), per-turn spawn limits, recursion depth, and child timeout.
2. **Plugin & Extension Lifecycle API (`SubagentLifecycleAPI`)** — implemented in `agents/core/subagent_lifecycle_api.py`. Gives plugins and host workflows a stable Python facade (`spawn`, `spawn_batch`, `list`, `get`, `steer`, `stop`, `collect`, `stats`) without importing `delegate_tool` or touching private `SubAgentManager` internals.

---

## Core Security & Isolation Guarantees

Every sub-agent started through `delegate_task` or `SubagentLifecycleAPI` obeys five non-negotiable rules:

1. **Never more privilege than its parent**: A child's tool allowlist is computed by `child_tool_allowlist(registered, parent_offer, blocked)` — strictly a subset of the parent turn's offered tools minus `DELEGATE_BLOCKED_CAPABILITIES` (no further delegation, no long-term memory writes, no skill proposals, no user prompts/messages, no scheduled jobs, and no board mutations). Any attempt in `SubagentLifecycleAPI` to request a tool outside `parent_offer` or inside the blocked set raises `SubagentLifecycleError("privilege_escalation_refused")`.
2. **Fresh session, zero parent transcript leakage**: Each child runs in `session::<spawn_id>` with only its explicit `goal`, optional `context`, and optional `output_schema`.
3. **Inherited taint & principal**: Children inherit the parent turn's `Principal`, `action_origin` (so tainted recall or web input stays tainted inside the child), and model/locality constraints (`JARVIS_STRICT_LOCAL` / `LOCAL_ONLY_AGENTS`).
4. **Untrusted output fencing**: Everything a child returns to a parent turn is marked `untrusted_output=True`, wrapped inside Nerva's untrusted-data fence, and validated against `output_schema` when supplied.
5. **Conversation-scoped supervision**: `list`, `steer`, `stop`, and `collect` only see and act upon children spawned by the same `(parent_agent, parent_session)`. Agent-origin steers (`origin="agent"`) guide the worker's next step and can never approve human inbox tasks (`SubAgentManager.decide` requires `origin="user"`).

### When a sub-agent needs an approval

Nobody can answer a prompt inside a sub-agent's turn, so it never waits there. Its gated call becomes one card in the owner's inbox, titled with the action and "asked by sub-agent `<id>` of `<parent>`". Its run ends as `waiting`, its slot is free, and the parent receives `status: "waiting"` with `pending_approvals: [{task_id, title}]` instead of a sentence to interpret.

When the owner has settled every request it made (approved and run, refused, expired), the next autonomy tick (60 s by default) starts one continuation: the same agent, principal, room, model pin and worktree, no tool the first run did not have, and the same brief with what was decided and what the action returned. The action itself is run by the approval queue, once; the continuation is told not to repeat it. Everything the continuation does with an effect asks again, because a tool's answer is outside data. Its result comes back once, like any background result, with `decisions`.

- The hand-over is one conditional write in the queue's database, so a restart or a second hub process does not continue it twice. A hub that dies during the continuation reports that run `lost`; it is not run again by itself (see below).
- It keeps waiting while the approval mode is `off`, spawning is paused or halted, every slot is taken, or the spawns of this boot are used up (`autonomy.max_subagent_spawns_per_boot`; a continuation counts as one). It ends without continuing when its agent is no longer on the hub, when the owner stops it (`POST /api/subagents/{id}/stop`; its request stays in the inbox), or after eight stops for an approval.
- A sub-agent that a desktop or voice turn delegated goes on for the person of that turn. One started outside a turn (the Sub-agents panel, the API) runs as the hub's own turn, before and after the decision: it is offered tools that need approval only with `llm.internal_actuation` on. One whose turn came in from outside goes on with a guest's tools.

### Watching the children

**Console › Sub Agents** draws every spawn of this boot as a tree, the newest first: a child under the sub-agent that started it, a continuation under the run it continues, the children of one batch under one header (`batch_id` and `batch_size` in `GET /api/subagents`). A running child has a line that says what it is doing: the tool it runs, or that it is asking its model, with the last words of what that model is writing (models whose tool turns stream; keys are masked, and a word that is not finished is left out). An open transcript follows a running child by itself.

**files** lists what one child touched, the newest first, with at most 50 of its own calls:

- what it read with `file_read`, and the files whose lines a `file_search` gave it;
- each edit and command it asked for, with the number of its request and what became of it: it waits for your answer, it is done, it failed, you refused it, nobody answered. An edit that has not run is never shown as a change;
- the folders an approved command changed, when the child works for a conversation (the checkout record of D05), and for a child with its own worktree the files git says it changed.

What a command or script read is not known, and other tools that open files are not listed. The list is kept with the durable row, so it is still there after a restart, under **show retained jobs**. Paths are given to the admin token only (`files` and `files_more` in `GET /api/subagents/{id}/transcript`); the user token sees their number (`files_total`).

### A child with its own copy of the project

With `autonomy.subagent_worktrees` on, a child works in a git worktree of its own, and so do the commands it asks for: the card names the copy and the branch, and the approved command can write nowhere else, has no network and cannot commit ([FLAGS.md](FLAGS.md) has the whole rule). Give such a child work that needs neither: fetch packages and commit from the parent, or after you looked at its branch.

### Limits of one child

`limits` on `POST /api/subagents/spawn`, on each task of `/batch` and of `delegate_task`, and in `SubagentLifecycleAPI` holds up to three numbers. Each can only be lower than what the hub allows; a value that means nothing is refused before anything starts (`422 invalid_limits`).

| Limit | At most | When it is used up |
|---|---|---|
| `timeout_seconds` (1 to 3600) | `autonomy.subagent_timeout_seconds` | `failed`, `error: timeout` |
| `max_turns` (1 to 32 rounds of the tool loop) | `llm.tool_loop_max_iterations` | `failed`, `error: budget_turns` |
| `max_cost_usd` (0 to 1000) | `autonomy.subagent_max_cost_usd` (0: no limit but the daily one) | `failed`, `error: budget_cost` |

The cost limit holds before a request to a cloud model is sent: the most it can cost must fit beside what the child has spent and what is set aside for a request that is not billed yet. A model without a known price does not fit, a model on your computer costs nothing, so `max_cost_usd: 0` means local models only. It counts model requests, not what a paid tool charges.

A child that uses up the hub's own number of rounds is asked once more, without tools, to write what it has; that text stays beside the error as `output`. One that was given `max_turns` makes no request beyond that number. A child whose turn ends because its time is over, a moment before the limit, is `timeout` too; when tools had run, `output` says which.

The time and turn limits hold for each run. The cost limit holds for the task: a child that goes on, after your approval or an interruption, starts with what the earlier runs spent.

`GET /api/subagents` has `limits` and `used` of each child (turns, model calls, tokens, cost, `spent_usd`; `complete` is false when a provider did not say what a request used). A child counts its own requests: two that run at the same time are not billed for each other, and the turn that delegated keeps all of them on its receipt. The same numbers stay on the durable row (`meter`).

### When a child does nothing

One that shows no activity for `autonomy.subagent_stall_seconds` is marked **stalled**, with the last thing it did. Activity is a tool event, a round of its tool loop, a piece of its model's answer (when that streams) or your guidance. What follows is `autonomy.subagent_stall_action`: `warn` (the default) leaves it to its time limit; `stop` ends it after another such period, as `failed` with `error: stalled`, writes what it was waiting for (`dumps/`) and frees its place. The other children do not notice. A local model that answers in one piece shows no activity while it computes: with `stop`, set the seconds above its slowest answer.

### Going on once after an interruption

One that was stopped at its time limit or in a stall can go on once, like one that a stop of the hub cut off (below): **resume once** on the page, `/delegations resume <id>` or `POST /api/subagents/{id}/resume`. A child that is stalled and still running is stopped first (**stop and go on once**), unless the continuation would be refused, by a pause, the approval mode or the spawns of this boot being used up; while it, or a tool it started, has not ended, the answer is `409 still_unwinding` and nothing new starts. One that you stopped, that failed at its task or that used up its turns or money is not run again, and neither is the program of an outside agent.

### How a background result arrives, once

A background result (and that of a child whose waiting parent died with the hub) is written into the conversation that started it, when that conversation is idle: one message for all that have ended, each answer quoted line by line as the sub-agent's own account, 24,000 characters together and at most 8,000 for one, and a cut says so. Nobody has to collect. Who asks first with `collect`, `/delegations collect` or the panel's claim button receives it instead.

Whoever hands a result over holds its row first (`leased_by`; a turn renews it while it lives) and records it as received only when the text is saved: a chat turn when its reply is, the conversation when the message is. A holder that dies loses its hold after 90 s and the result is offered again; if the message had been saved by then, it is recognised and not written twice. The claim route (`POST /api/subagents/completions/claim`) and a plugin that collects outside a chat turn receive at once: they cannot tell whether what they answered arrived. The row keeps the whole result (up to 256,000 characters) for `GET /api/subagents/{id}/result` and for the model's `{"action": "result", "spawn_id": "<id>"}`, which receive nothing.

Not written into a conversation: a result of a conversation that was deleted or whose id names another one now (a one-line notice instead), of a turn that is no owner's desktop or Telegram chat, more than 30 days old, or made from private notes or bank figures (it is named, without its text; one started by a turn that had read them is not named either). `/delegations collect` and a later turn of the agent get no text of such a result: the panel shows it.

### When the hub stops under a sub-agent

Its row is closed as `lost` once its heartbeat is 90 s old, and its conversation is told. It is never run again by itself. The owner continues it once with `POST /api/subagents/{id}/resume` (admin), `/delegations resume <id>` or **resume once** in the panel:

- It is the child it was: brief and context, `output_schema` or `answer_schema`, `limits`, model pin, principal, room, depth, a reviewer's read-only floor and folder, its worktree if that is still there, and no tool it did not have. What it may do was recorded when it started (`contract_json`); a row without that record goes on without any tool.
- It is told that it ran before and which tools that run had called (names and outcomes; arguments are not kept), and its action origin is tainted, so what it does with an effect asks.
- Two requests, or two hubs, start one continuation. One that could not start (no free slot, a pause, the approval mode `off`) can be asked for again. If the loss had not been told yet, only the continuation's result is; else that result says what it continues.

---

## Using `SubagentLifecycleAPI` from a Plugin

```python
from agents.core.subagent_lifecycle_api import SubagentLifecycleAPI

api = SubagentLifecycleAPI.for_orchestrator(
    orch,
    parent_agent="jarvis",
    parent_offer=offered_tool_names,
    session_id=session_id,
    plugin_id="release-auditor",
)

# Inspect live host capacity before fan-out
capacity = api.stats()  # {"cap": 4, "active": 0, "free_slots": 4, ...}
```

---

## Five Canonical Delegation Patterns

### 1. Focused Single Specialist (Context-Isolated Read/Analysis)
Use `spawn(...)` when one sub-problem requires reading large files or search results whose intermediate bytes would pollute the parent's context window.

```python
outcome = await api.spawn(
    "Extract breaking config changes between v1.4 and v1.5",
    context="Inspect docs/CHANGELOG.md and agents/core/settings_db.py",
    output_schema={
        "type": "object",
        "required": ["breaking_keys"],
        "properties": {"breaking_keys": {"type": "array", "items": {"type": "string"}}},
    },
)
```

### 2. Parallel Fan-Out / Fan-In (`spawn_batch`)
Use `spawn_batch(...)` (or `delegate_task` with multiple `tasks`) to investigate independent modules concurrently up to `stats()["free_slots"]`. Keep each item's `context` self-contained so workers never contend on shared state.

```python
batch = await api.spawn_batch([
    {"goal": "Audit auth guards in routers/auth.py", "context": "Focus on token scopes"},
    {"goal": "Audit SSRF checks in http_client.py", "context": "Focus on redirect hops"},
])
```

### 3. Maker-Checker / Read-Only Verifier (`read_only=True`)
Pair an author step with an independent read-only verifier (`read_only=True, confine=repo_path`) that receives only read-only file inspection tools confined to the target directory and cannot mutate files or reach the network.

```python
review = await api.spawn(
    "Verify that every edited route preserves admin_guard",
    read_only=True,
    confine="/path/to/worktree",
)
```

### 4. Background Fire-and-Collect (`background=True` + `collect`)
Start long-running research asynchronously (`background=True`) and continue foreground work. The results arrive in the conversation by themselves; `api.collect()` or `delegate_task` with `{"action": "collect"}` claims the ones that are ready before that. Each conversation receives only the results its own agent started there, at most 20 at a time; a turn that belongs to no conversation never receives a conversation's.

```python
started = await api.spawn("Index benchmark regressions across logs", background=True)
# ... perform other work ...
finished = await api.collect()
```

### 5. Steerable Iterative Worker (`list` / `steer` / `stop`)
For background sub-agents on steerable runners, inspect progress with `list`, refine direction mid-flight with `steer`, or cancel obsolete work early with `stop` to reclaim concurrency slots.

```python
running = api.list(status="running")
if running:
    child_id = running[0]["id"]
    api.steer(child_id, "Narrow focus to SQLite WAL lock timeouts only.")
    # Or cancel if no longer needed:
    api.stop(child_id, reason="superseded_by_new_scope")
```

For model turns, the same supervision verbs are exposed directly on `delegate_task`:
- `{"action": "list"}`
- `{"action": "steer", "spawn_id": "<id>", "message": "<guidance>"}`
- `{"action": "stop", "spawn_id": "<id>"}`
- `{"action": "collect"}`
- `{"action": "result", "spawn_id": "<id>"}`

A run of a coding agent that is not Nerva's ([OUTSIDE_AGENTS.md](OUTSIDE_AGENTS.md)) is in the same list, with `runtime` naming it. A model
turn can list, stop and collect it. Only you can `steer` it: the card you approved held the whole task.
