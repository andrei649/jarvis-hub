# Adding a tool to the agent

How to give the model a new built-in tool: the skill-or-tool decision, the files to
touch, the contract a handler keeps, and how to check it from the CLI. The tool loop
that calls your tool is described in [agent-loop.md](agent-loop.md); this page is the
how-to.

References below use `path::Symbol` and are checked by
`tests/test_h652_developer_docs.py`, so a rename that leaves this page behind fails a
test instead of misleading the next reader.

## Skill or tool?

Most new capabilities should be a **skill**, not a tool. A tool is code inside the hub
that every turn's schema pays for, that the approval and profile machinery has to know
about, and that only a release can change. A skill is text, or a small command
module, that the owner can install, switch off, sign and review.

**Make it a skill when**

- it can be said as instructions plus the tools the agent already has (`file_read`,
  `terminal_run`, `web_search`, `web_extract`, `execute_code`, ...);
- it wraps an external CLI or API the agent can reach through `terminal_run` or
  `web_extract`;
- it needs no Python integration of its own and no credential handling inside the
  hub;
- examples: a git workflow, a research recipe, a PDF procedure, a report format.

A Markdown skill is a `SKILL.md` (frontmatter or heading dialect, checked by
`agents/core/skills/validate.py::validate_skill_md`); the model reads it through
the `skills_list` / `skill_view` tools (`agents/core/skills/tools.py::register_skill_tools`). A
command skill is `skills/<name>/SKILL.md` plus `skills/<name>/main.py` (see the "Add a
skill" recipe in `docs/ARCHITECTURE.md`). `nerva skills lint PATH` checks one before you
ship it.

**Make it a tool when**

- it needs end-to-end integration: API keys from the vault, auth flows, a driver, a
  device;
- it needs custom processing that must run exactly the same way every time (parsing,
  validation, a state machine) rather than be re-derived by the model;
- it handles binary data, streaming or real-time events (images, audio, a camera);
- it acts on the hub's own state (the canvas, memory, the session's checklist) where
  the owner needs the approval queue, the audit log and the tool profiles to apply;
- example tools in the tree: `canvas_point` (`agents/core/pointer_tool.py`), `todo`
  (`agents/core/todo_tool.py`), `memory` (`agents/core/memory_tool.py`), the file
  tools (`agents/core/file_tools.py`).

**Not a built-in at all** when the capability is third-party code: that is a
declarative extension (`docs/EXTENSIONS.md`, `nerva extensions doctor|consent|activate`),
proved inside the acquisition sandbox before its tools appear, or an MCP server. The
host never imports third-party code.

## The two places you touch

1. **A module, `agents/core/<name>_tool.py`**, holding the name, the description, the
   JSON schema and a `register_<name>_tool(server, ...)` function that calls
   `agents/core/tool_rpc.py::ToolRPCServer.register_tool`. Mirror
   `agents/core/pointer_tool.py::register_pointer_tool`: module constants
   `TOOL_NAME`, `CAPABILITY_ID`, `DESCRIPTION`, `INPUT_SCHEMA`; the live objects the
   handler needs are passed in as zero-argument getters (read on every call, so a
   store that is replaced or switched off is never held stale).
2. **One call in the wiring**, inside
   `agents/core/autonomy_coordinator.py::AutonomyCoordinator._wire_agent_tool_runtime`,
   next to `register_todo_tool`, `register_memory_tool`, `register_skill_tools` and
   `register_pointer_tool`. Import inside the method, as they do, so boot does not
   pay for a tool that is never wired.

Then, depending on what the tool is:

- **A job toolset.** If scheduled jobs should be able to name it, add it to a group in
  `agents/core/job_toolsets.py::CATALOG` (Nerva's equivalent of Hermes'
  `toolsets.py`).
- **Who is offered it.** `agents/core/tool_profiles.py` decides per agent × surface ×
  principal. A gated tool reaches the owner at the operator surface only by default;
  a tool that touches the owner's HUD, memory or skills stays off inbound/guest turns
  unless the owner names it in `llm.guest_tools`. A session-scoped tool goes in
  `agents/core/tool_profiles.py::SESSION_SCOPED_TOOLS`; an owner-only one in
  `agents/core/tool_profiles.py::OWNER_OPERATOR_TOOLS`. Regenerate the pinned offer
  with `python tests/test_tool_profiles.py --update` and review the diff: a tool
  reaching a surface you did not intend is exactly what that snapshot is for.
- **What it looks like to the model and the capability board.** Regenerate
  `tests/_snapshots/tool_surface.json` and the generated tool table in
  `docs/ARCHITECTURE.md` with `python tests/test_tool_surface.py --update` and review
  the diff: its description, schema, gate and risk/rollback label are all in it. A doc
  that names a tool as a tool ("the `<name>` tool", "`<name>` ToolRPC tool", "the gated `<name>` …",
  a list after "tools:", "tools (…):" or "Registers", "Model-callable `<name>`",
  "registered beside `<name>`") must name a registered one with its real gate, and the
  `docs/ARCHITECTURE.md` module-index row for your file must name your tools, say only the
  gate they have, and name another file's tool only as one ("registered beside `<name>`",
  "`<name>`, registered in `<file>.py`"), or that test fails. Every other backticked name in
  those docs must be a registered tool or a name the code uses, and `--update` records each
  tool and input property that leaves the surface as retired in the snapshot — so a doc
  still naming a tool or parameter you renamed or removed goes red until it is corrected
  (or, named as removed, allowlisted in `RETIRED_TOOL_MENTIONS`). A registration that
  picks its description or schema from a host setting (as `execute_code` does when session
  kernels are composed) needs its other shape pinned as well: add the settings to `VARIANTS`
  and the file to `HOST_CHOSEN_SURFACES` in that test, or it fails.
- **What its schema costs.** The advertised tool surface is a token budget (H664).
  `tests/test_h664_tool_offer_budget.py` measures every registered tool and fails when one
  tool's spec costs more than 1,638 tokens at characters / 4 (the deferred-tool listing a
  32K model is allowed), or when the tools a default posture sends a 32K local model,
  counted the way the tool loop charges them against its context budget, take more than
  three quarters of that budget (12,288 of 16,384 tokens; the last quarter is the system
  prompt's and the conversation's). The owner at the HUD already takes most of that room
  (36 tools and the tool-search bridge, about 10,900 tokens). See what a tool costs with
  `python -m pytest tests/test_h664_tool_offer_budget.py -rP`: it prints every tool's cost,
  heaviest first, and what each posture's offer costs against the ceiling, and a failure
  names the tool or the posture that is over. `nerva prompt-size` does not count tool
  schemas (it does not boot a registry). Prefer one tool with an `action` argument to a
  family of one-verb tools.
- **A per-agent narrowing.** An agent's `tools:` list in `agents.yaml` (names or
  globs) narrows the posture further; it never widens it. So does the list the owner
  gives a channel in `llm.channel_tools` (H301). Both may name `@` toolsets
  (`docs/FLAGS.md`).

## The registration contract

`ToolRPCServer.register_tool(name, handler, *, gated, description, input_schema, ...)`:

| argument | what it decides |
|---|---|
| `description` | The one paragraph the model reads to decide whether to call the tool. Pinned, with the schema, in `tests/_snapshots/tool_surface.json`. |
| `gated` | `True` = external or mutating. The call never runs in the turn: it is enqueued as an ask-tier task, the model gets `{"ok": false, "reason": "approval_required", "task_id": ...}`, and the handler runs from `ToolRPCServer.execute` only after the owner approves. `False` = runs inline. |
| `input_schema` | JSON Schema the model sees. Use `"additionalProperties": false` and `required`; arguments that are not strict JSON objects are refused as `bad_tool_arguments` before your handler runs. |
| `capability_id` | A unique machine id (`tool:<name>`), read by the capability registry and planning. A tool without one is not on the capability board at all. |
| `risk`, `rollback` | What a call does to state, in the capability vocabulary (`agents/core/capability_manifests.py::RISK_LEVELS`, `agents/core/capability_manifests.py::RollbackContract`); the capability registry labels the tool with them (H325). **Every ungated tool declares one**: `risk="read_only"` for a pure read, otherwise the risk plus the contract that says how a call is put back (`agents/core/memory_tool.py::ROLLBACK` restores from its undo store, `agents/core/todo_tool.py::ROLLBACK` compensates). A gated tool may leave both out and keeps the gated contract; `register_tool` refuses a gated `read_only`, a read with a rollback, and a write without one. |
| `preflight` | An argument check that may also normalise: it runs on every call before approval intake or the handler, and again when an approved call executes. Return the arguments to use, or raise `agents/core/tool_rpc.py::ToolRPCValidationError` with a machine reason, so a malformed proposal never becomes an approval card. |
| `untrusted_output` | `True` when the result is content from outside the box (a page, a search hit). The loop fences it as data and raises the turn's taint, so an action built from it queues for approval. |
| `max_result_bytes` | How much of the context window one result may take before it is spilled to a file the model can page back with `file_read` (`agents/core/tool_result_store.py`). |
| `parallel_safe` | `False` makes every call a barrier the loop runs alone (a writer two concurrent calls could interleave on). Undeclared stays concurrent for an ungated tool and fails closed (barrier) for a gated one. |
| `schema_overrides` | A zero-argument hook that narrows the advertised schema to what this install can do now (registered targets, rooms with a speaker, the options of the image provider that is set up). It may give `description`, `properties` (tighter keys of declared arguments), `required` and `omit` (optional arguments of no use here now). An answer that widens anything is logged and the static schema is offered. `agents/core/tool_rpc.py::offered_model` names the model the list is built for, inside a turn. The hook runs several times a turn, so keep it cheap. The handler still checks every call. |
| `mcp_target` | `(server, tool)` for a tool that runs on a connected MCP server (H321); the model bridge sets it. A gated one crosses the Action Kernel as `mcp.mutating`, in the stop scope `mcp:<server>`, with the `class` its classifier gave as the authority the approval card is bound to, at the ask and again at the run. Without that class the call is refused as `mcp_authority_unknown`. |
| `visible` | A zero-argument predicate (G11): when given, the tool is left out of the offer and refused at `handle` unless it answers `True`. The model bridge uses it to offer an editor's session-only MCP server to that conversation's turns only. An approved card still runs through `execute`. A check that raises counts as no, and a `visible` that is not callable refuses the whole registration (H294). |
| `on_queued` | Called with the number of the card, in the turn that asked, when a call waits for approval (H246). The approved call runs outside any turn; while it runs, `agents/core/tool_rpc.py::running_card` answers the same number. `a2a_call` keeps the conversation this way, because another hub may answer hours later. |
| `available` | A zero-argument check of what the tool stands on (H294): `execute_code` needs an isolated sandbox, an `a2a_*` tool that reaches a peer needs a configured peer. While it does not answer true, a model turn is not offered the tool and a call to it is refused; the Inspector shows the reason `backend_unavailable`. The answer is kept for about 30 seconds, and a tool that worked stays offered for up to 60 seconds after a failed check; mark a cheap check with `agents/core/tool_profiles.py::no_cache_check_fn` to ask it every time. It does not guard a call made outside a model turn, so the handler still refuses on its own. A tool the owner can set up from its answer (an image provider, a search backend) declares nothing and stays offered: the answer and the Inspector name the step. |
| `place` | For a tool whose calls are about one file (H544): from the arguments, and after the run from the answer, it names that file and the lines, so the client of the turn can show them. It may read the file, so it is never called on the event loop. Leave it out for a tool that names no file. |
| `replace` | Whether this registration may take over a name that is already registered (H294). Left out, a registered name is refused with `ValueError` and the standing registration is untouched. `replace=True` swaps the whole registration and is logged. See "One name, one registration" below. |
| `classifier`, `gated_intake`, `gated_review`, `trusted_execution`, `consent_revision` | Gated-tool refinements: label a class of call on the approval card, or take over intake for a trusted tool. Read the docstring before using them; `register_tool` refuses inconsistent combinations. |

**One name, one registration.** A tool name belongs to whoever registered it first on
that server. A second `register_tool` call with the same name fails with
`ValueError: tool name already registered: <name>` and changes nothing: the first
handler still answers, a gated tool stays gated, and a tool hidden by its `visible`
check stays hidden. Before H294 the second call won without a word, so one stray
registration could turn an approval-gated tool into one that runs inline.

If you hit that error:

- you ran the same registrar helper twice on one server: wire it once;
- two tools want the same name: rename one of them;
- you do mean to swap a live tool: take the old one off first with
  `await server.unregister_tool(name)` and register again (the MCP bridge, acquired
  packages and extensions all work this way), or pass `replace=True`.

`replace=True` must be a real `True`, not a truthy value. It replaces everything about the
old registration (its gate, its `visible` and `available` checks and its declared `risk` are not carried
over, so declare them again), it is still refused with `RuntimeError` while a call to the
tool is running, and it writes a warning to the log naming the tool. The built-in wiring
never uses it.

An acquired package cannot take the name of another tool either, nor one of the tool-search
names (`tool_search`, `tool_describe`, `tool_call`). Its proposal is refused
before an approval card exists, and removing a package never removes a tool that only
shares its name.

**The handler.** `async def handler(args: dict) -> dict` (a sync function runs on a
worker thread). Return a JSON-able dict; the server wraps it as
`{"ok": true, "tool": name, "result": ...}` and strips invisible Unicode tag
characters. For an expected refusal return your own `{"ok": False, "reason": "<machine_reason>", ...}`
(see `canvas_point`'s `tip_or_tour` / `canvas_unavailable`): the loop's stall detector
reads failures by shape (`agents/core/tool_loop_guardrails.py::classify_failure`), so a
named reason lets it tell "same call failed again" from progress. An exception is not
the end of the world either: it becomes `{"ok": false, "reason": "tool_error", "error": "<one bounded, secret-scrubbed line>"}`
and is logged, but a raised error is a bug report, not a protocol.

**Whose call is it.** Read the turn's identity at call time, never from arguments:
`agents/core/tool_rpc.py::current_tool_actor` for the agent,
`agents/core/action_origin.py::current_action_origin` for whether an untrusted source
is in the turn, and the posture getter the coordinator passes in for owner / guest /
system. A tool that writes something another viewer will read marks it untrusted when
the turn was (see `pointer_tool._untrusted`).

## Tests

Write `tests/test_<name>_tool.py`, offline: a real `ToolRPCServer`, your register
function with fake getters, and `await server.handle({"tool": name, "args": {...}})`.
Pin: the schema the model sees, every refusal reason, the gated/ungated decision, and
the untrusted mark. `tests/test_h309_pointer.py` is a complete small example. To prove
the model can call it end to end, drive `agents/core/agent_runtime.py::AgentToolRuntime`
with a scripted backend that returns a `ToolTurn` carrying your `ToolCall`, as
`tests/test_agent_runtime_v2.py` does.

## Check it on a running hub

- `nerva inspect jarvis --section tools` — is it offered, to whom, gated or not, and
  which names were withheld for that principal (`--as guest`, `--as inbound`, ...).
- `nerva prompt-size` — the fixed floor every call pays before the conversation: one
  agent's soul plus the identity, host facts and per-turn scaffold every call shares. It
  does not count tool schemas; the schema-cost check above does.
- `nerva chat "use the <name> tool to ..."` with `llm.tool_loop_enabled` on, then
  `nerva tools -n 20` for the loop's trail (requested, started, result or failed).
- `nerva approvals list` for a gated tool's pending card.
- With `NERVA_SAVE_TRAJECTORIES=1`, `nerva sessions export <session> --sharegpt` shows
  the whole turn: your tool's definition in the system turn's `<tools>` block, your
  call's arguments, the result as the model read it, and the reply
  (`agents/core/trajectory.py`).

## Checklist

- [ ] It really is a tool, not a skill or an extension (the rule above).
- [ ] `agents/core/<name>_tool.py` with constants, schema and `register_<name>_tool`.
- [ ] Wired in `_wire_agent_tool_runtime`; job toolset entry if jobs may use it.
- [ ] `gated` / `untrusted_output` / `parallel_safe` declared on purpose; an ungated tool
      declares `risk` (and `rollback` when it writes).
- [ ] Refusals are `{"ok": False, "reason": ...}` dicts with machine reasons.
- [ ] `tests/_snapshots/tool_profiles.json` and `tests/_snapshots/tool_surface.json`
      (with the `docs/ARCHITECTURE.md` table) regenerated and the diffs reviewed.
- [ ] Offline tests for schema, refusals and identity.
- [ ] A row in `docs/ARCHITECTURE.md`'s module index.
