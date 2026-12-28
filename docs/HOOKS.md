# Owner event hooks (G17)

An owner hook is a program you name that Nerva runs when something happens: before or after
a tool call, before an answer over changed code goes out, when a message arrives or a turn ends, when a session starts or ends, after a
slash command, and when an approval is asked for or decided. It is how you make Nerva fit
your machine without writing a plugin: log every command the agent runs, ping your phone
when a turn fails, or refuse a tool call your own script does not like.

Hermes rows: H163 (the HUD section), H514 (consent once, in writing), H021 (`hooks`
verbs), H408 (the lifecycle hooks and their wire protocol). Code: `agents/core/hooks/`,
`agents/core/routers/hooks.py`, `frontend/src/panels/hooks.tsx`, `nerva hooks`.

## Adding a hook

From the HUD (Connect → **Hooks**), or:

```bash
nerva hooks add tool.before --guard --matcher 'terminal_*' -- /usr/bin/python3 /home/me/hooks/guard.py
```

Adding a hook **does not make it run**. It queues an approval card in the decision inbox at
the irreversible tier. The card shows the exact command, the event, the tool matcher,
whether the hook is a guard, its timeout, and every file that runs (the program and, for a
shell or an interpreter, its script) with its size and sha256. The hook runs only after a
person accepts that card as it is. A machine decision, an edited card, or a card whose
files changed since you asked is refused.

The hub refuses to define or run hooks until it has an **admin credential**
(`NERVA_ADMIN_TOKEN` or a minted admin token). A hub without one trusts every local program
as the owner, so a hook could decide approval cards for itself.

What a command may be:

- `argv[0]` is an absolute path to a regular file that only you (or the system) can write;
- a launcher that runs something else from its arguments (`env`, `sudo`, `xargs`, `find`,
  `npx`…) is refused; a shell (`/bin/bash`) or an interpreter (`python3`, `node`…) is
  allowed only with a script named by absolute path right after it (no `-c` / `-e`), and
  that script is bound by its hash like the program;
- the hardline denylist applies, and an argument that looks like a key is refused (a
  command line is visible to every process on the host);
- the arguments are fixed. **Nothing from an event is ever put on the command line**: there
  is no placeholder syntax and no shell.

Changing a script after approval stops the hook (`changed_since_approval` in its last run,
"files changed" in the HUD and `nerva hooks doctor`) until you approve it again: **re-approve…**
in the HUD or `nerva hooks enable <id>` queues the card with the new digests in one step (a
guard keeps blocking until then). Approval binds the files on the card, not what they load: a
bound script can still import modules, read files or run programs that are not on it.
Switching a hook off and removing it apply at once. Turning it back on is a new card. To change a hook,
add the new one with `--replaces <id>`: the old one keeps running until the new card is
accepted.

## Approving several hooks

`nerva hooks review` goes through the hooks that wait, one after another, without opening the HUD. It
prints each card whole (when the hook runs, the exact command, and every file with its size and sha256)
and asks for that hook alone: accept, reject, defer, or Enter to leave it waiting. A hook you
deferred is asked about again the next time. It needs a terminal with a person at it. Piped input approves nothing.

Hermes also has `--accept-hooks`, which approves every hook nobody has seen. Nerva has no such switch on
any command, and this is a decision (H021), not a gap: a hook is a program that runs on every matching
event with the hub's rights, and blanket approval stays out of Nerva (H489). One answer per hook gives
the same result for hooks you know, because an approved hook is not asked about again until its files
change.

## Events

| Event | Hermes name | Blocking | What `extra` carries |
|---|---|---|---|
| `tool.before` | `pre_tool_call` | yes | `agent_id` (plus top-level `tool_name`, `tool_input`, `session_id`) |
| `tool.after` | `post_tool_call` | no | `status` (plus `tool_name`; never the arguments or the result) |
| `verify.before_stop` | `pre_verify` | yes | `root`, `status`, `changed_paths` (at most 50), `changed_count`, `attempt` (plus top-level `session_id`) |
| `message.received` | `pre_llm_call` | no | `channel`, `chars` (never the text) |
| `turn.completed` | `post_llm_call` | no | `channel`, `status` (`ok`, `refused`, `error`), `duration_ms` |
| `session.started` / `session.ended` | `on_session_start` / `on_session_end` | no | — |
| `command.completed` | `pre_command` | no | `command`, `status` |
| `approval.requested` | `pre_approval_request` | no | `request_id`, `surface`, `command`, `description` (secrets masked) |
| `approval.decided` | `post_approval_response` | no | the same plus `choice`, `decided_by` |

`--matcher` (tool events only) is a tool name or a glob such as `terminal_*`.

## What a hook reads and may answer

stdin is one JSON object, the same shape Hermes uses, so scripts move between the two:

```json
{"hook_event_name": "pre_tool_call", "event": "tool.before", "tool_name": "terminal_run",
 "tool_input": {"command": "rm -rf build"}, "session_id": "…", "cwd": "<data>/hooks/run",
 "extra": {"agent_id": "jarvis"}, "nerva": {"hook_id": "hk-…", "occurred_at": 1762862400.0, "guard": true}}
```

`tool_input` is the tool call's arguments, cut to size (16,000 characters per string, 48,000
in all) and masked with the same scanners as the approval events: recognised keys, tokens and
catalogue identifiers come through as redaction markers. A secret-scanning guard sees the
masked form.

A `tool.before` hook blocks the call with **exit code 2** (the first 400 characters of
stderr are the reason) or by printing `{"action": "block", "message": "…"}` or
`{"decision": "block", "reason": "…"}`. The model is told the call was blocked by an owner
hook; the reason is masked the same way and handed over fenced as untrusted text, not as
instructions.

A `verify.before_stop` hook answers the same way, and may say `continue` for `block` as Hermes's
`pre_verify` scripts do. It runs when the model wants to end a turn of a conversation that changed code
which these hooks have not let pass yet, and it holds the model's answer: the model gets the message and
goes on. It can do that at most twice for the same changes; then the answer goes out, and the app says that
your program did not let it pass. Each run is a row in the evidence ledger (`/verify ledger`). A hook that
lets the answer pass does not mark the code as checked. It does not run in plan mode.

Nothing else is honoured. `allow`, `approve` and `modify` answers are recorded as ignored:
**a hook can never allow a call** that the approval queue or the Action Kernel would refuse
(it runs before them and they still decide everything they decided before), and it cannot
change a call's arguments. For every other event, nothing a hook prints is read.

**Guards.** If a hook fails (timed out, crashed, exited with neither 0 nor 2, printed
something that is not a JSON object, its files changed since approval, the hub has no admin
credential, the action contract or one of the refusals in the next section stopped it, or the
tool call's hooks used up their 60-second budget), a
hook you marked as a guard (`--guard`, for `tool.before` and `verify.before_stop`) blocks the call or holds
the answer: it fails closed. Any other hook lets it through and the failure is audited (it fails open). A hook store
that cannot be read blocks every tool call and holds an answer over changed code (its guards cannot run) until it is fixed or
removed; malformed rows in it are dropped, never run, and audited.

**Off is not a failure.** With `NERVA_HOOKS=0`, in safe mode or while the emergency stop is on,
no hook runs and nothing is blocked, not even by a guard.

## How a run is governed

Before each run: `NERVA_HOOKS` is on (default on; `0` switches every hook off), safe mode is
off, the emergency stop is off, the hub has an admin credential, the hook is still active and
its files still have the approved content, and **the approval queue still holds a person's
acceptance of this exact hook**: the task that activated it is a `hooks.define` card decided
accept by a person, and its stored payload is this hook's whole definition (event, argv,
matcher, guard, timeout, name, every file and its sha256). `hooks.json` is never its own
proof: a row any other program wrote there does not run.

Every run is then checked against the `hook.exec` action contract, with `NERVA_ACTION_KERNEL`
on or off. The run must be on the event you approved (a hook approved for `tool.after` never
runs as `tool.before`). It must use the approved argv, pass the hardline denylist, start in
`<data>/hooks/run`, stay within the approved timeout and carry the approval that activated
it. Otherwise it is refused as `contract_denied:<reason>`. With the kernel on, the Action
Kernel then grants the run as `hook.exec` (risk tier 3), only through that receipt, re-checked
against the queue.

`<data>/hooks` is kept closed to other writers: it is 0700 and `hooks.json` 0600, the HUD file
browser never shows it, and a model file write refuses it (and any `hooks.json` under the data
root) with `hooks_store_protected`.

The run goes through the governed local host transport: the argv verbatim, no shell, the
private working directory `<data>/hooks/run`, an environment with every secret-looking
variable removed (no `*_TOKEN`, `*_KEY`, `*_SECRET`… and no `NERVA_*`/`JARVIS_*` except the
home and profile), the hook's timeout (default 10 s, at most `NERVA_HOOKS_MAX_TIMEOUT_S`,
30 s by default, ceiling 120 s), and output capped at 8 KB. The program runs in its own
process group: at the timeout the whole group is killed (what the hook started too), and a
running hook's group is killed as soon as hooks are switched off, safe mode or the emergency
stop comes on, or the hook is switched off or removed. `tool.before` hooks and observers each
have four slots, so observers never make a tool call wait; all `tool.before` hooks of one call
share a 60-second budget, and so do all `verify.before_stop` hooks of one answer; at most 32 observer runs wait.

While you refuse websites or list the only hosts programs may reach, a hook's connections are held to
that, and where the machine cannot do this the hook does not run (`child_network_not_held`) until you add
`hooks` to `security.child_network_open` (`docs/EGRESS_INVARIANTS.md`).

What this does **not** do: a hook runs as the hub's operating-system user. It can read
whatever that user can read, and Nerva does not sandbox it further. Approve only programs
you trust.

Every run is audited: an intent-log row `hook.run` (actor `hook:<id>`) with the outcome,
reason, exit code and duration, and the last 200 runs in the HUD and `nerva hooks list`. The
intent-log row also carries the run's receipt: `contract` (`hook.exec`), `approved_task_id` (the
approval card that activated the hook), `binding_sha256` (the digest of everything that card
showed), `argv_sha256`, and `kernel` (`on` or `off`). For a refused run these are what the hook's
stored row claimed; the outcome says it was not accepted.

### Refusals that hold with the kernel on or off

The kernel is off by default. Hooks get the same refusals either way. In each case the hook
does not start, the refusal is in its `hook.run` row, and a guard blocks the tool call.

| Kernel off | Kernel on | When |
|---|---|---|
| `plan_mode` | `kernel_denied` | the conversation is in plan mode |
| `read_only_review` | `kernel_denied` | the run comes from a read-only review |
| `approval_mode_off` | `kernel_queued` | the approval mode is `off` (`ask` and `auto` keep the hook running) |
| `receipt_mismatch` | `kernel_queued` | the hook was switched off, removed or changed after this tool call listed it |
| `governance_unavailable` | `governance_unavailable` | no approval policy is loaded |

With the kernel off, Nerva reads these conditions itself and never calls the kernel, so no
`authorize:hook.exec` audit row is written. The `hook.run` row is then the whole record of the run,
and its receipt names the approval that allowed it.

## Commands

| | |
|---|---|
| `nerva hooks list` | every hook, its state, guard, matcher, file drift and last run; whether hooks can run here |
| `nerva hooks add <event> [--guard] [--matcher G] [--timeout S] [--name N] [--replaces ID] -- <argv…>` | queue the card |
| `nerva hooks test <id> [--tool T] [--payload-file F]` | run one active hook once on a synthetic event, through the same gates and evaluation (audited as a test) |
| `nerva hooks disable <id>` / `enable <id>` / `remove <id>` | switch off now / ask to turn on or re-approve changed files (a card) / delete now |
| `nerva hooks doctor` | exits non-zero when a hook's files changed or hooks cannot run here |
| `nerva hooks review` | show each hook that waits for approval and ask about it; exits non-zero while one still waits |

HTTP: admin-only `GET /api/hooks`, `POST /api/hooks`, `POST /api/hooks/{id}/disable`,
`POST /api/hooks/{id}/enable`, `POST /api/hooks/{id}/test`, `DELETE /api/hooks/{id}`; writes
must come from this origin as JSON.

## Not built (yet)

- Hermes's other events (context injection before a model call, `transform_*`, stream,
  sub-agent, kanban, gateway platform events, `pre_command`).
- Rewriting a tool call's arguments (`modify`): refused by design for now.
- Python plugin hooks that veto or rewrite (H080): signed extensions still only observe.
