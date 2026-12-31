---
summary: See what Nerva wants to do before it does it, say yes or no, take a yes back, and stop everything at once.
pages: /v2, /v2/work, /v2/console/decision-inbox, /v2/console/permissions, /v2/console/kill-switch, /v2/trust, /v2/console/audit-anchors
commands: nerva approvals list, nerva approvals accept, nerva approvals reject, nerva approvals mode, nerva approvals allow, nerva approvals rules, nerva approvals revoke, nerva approvals test, nerva approvals suggest, nerva checkpoints list, nerva checkpoints diff, nerva checkpoints restore, nerva estop engage, nerva estop resume, nerva kernel explain
settings: autonomy.mode, autonomy.mode_floor, autonomy.agent_modes, autonomy.approval_expiry_minutes, system.autonomy_tick, security.unattended_policy
variables: NERVA_ACTION_KERNEL, NERVA_TASK_MEDIATION, NERVA_TERMINAL_CHECKPOINTS, NERVA_FILE_TOOLS
tests: tests/test_h065_chat_approvals.py, tests/test_h226_turn_waits_for_the_terminal.py, tests/test_h484_approval_mode.py, tests/test_h482_command_rules.py, tests/test_h020_what_a_command_becomes.py, tests/test_h066_chat_edit_permission.py, tests/test_h011_checkpoint_owner_pipeline.py, tests/test_h643_two_branches_rollback.py, tests/test_h442_remote_checkpoint.py, tests/test_estop.py, tests/test_audit_hardening.py, frontend/src/docket/Docket.test.tsx
---
# Tasks and approvals

Nerva reads and looks things up by itself. Before it changes a file, runs a command or acts in another program, it writes a request and waits for your answer.

## What it does

- **Collects every request in one place.** The list is on **Today** and under **Work → Decisions**. A request says what would happen, who asked, and what happens if you wait. Without an answer nothing runs.
- **Makes the answer fit the risk.** A request that only reads takes one click on **Sign**, one that can be undone takes two. For the rest you type a word, such as `sign`, `send` or `delete`. You can also press **Edit, then sign**, **Defer** or **Reject**, with a reason that goes back to whoever asked. A tool request that waits several times over can be denied in one press, with **deny all … alike**.
- **Takes answers in a chat too.** `/approve` lists what waits, and a short code approves one request exactly as you read it. There is no way to approve everything at once. `/deny all` refuses everything.
- **Asks where you are in the terminal.** `nerva chat` shows the request while the answer is being written and says how long it waits. After your yes the same answer goes on with the result; Enter leaves the request on the list. For a command that is `sudo` itself you can type your password with the yes. It is not shown, serves that one command, and is forgotten after two minutes at most.
- **Lets you choose how much waits.** With **Approval mode** on **Auto**, as shipped, the risk of each step decides. With **Ask**, everything that changes something waits. With **Off**, everything waits and Nerva starts nothing of its own. An agent can have a mode of its own, and a room can be stricter than the rest.
- **Can stop asking for one thing.** Allow one kind of command, for one agent in one folder, until you end it. Or allow file edits in one chat and one folder for 15, 30 or 60 minutes, under **Options** at the message box. For some commands, such as code written on the command line, the request itself offers **Allow this session** and **Allow always**.
- **Undoes changes to files**, one by one or all that one message led to. It keeps the text from before each edit. You can look at the difference first, and putting it back is a request like any other. A file you changed since is left as it is and named.
- **Stops at once.** **Stop all agents**, at the top of every page, needs no second click. **Trust → Emergency stop** says who is stopped, since when and why.
- **Keeps a record.** Each decision, yours or Nerva's, is one line in a chain, with the place you gave it: a page, the terminal, an editor or Telegram. **Trust** says **Intact**, or **Broken** when a line no longer fits the one before it.

## Example

The model wants to write a file, and you answer in a chat. `16` is the number of the request:

```
/approve 16
```

Nerva shows the whole request and its code:

```
Request 16: Tool 'file_write' via RPC
Tool: file_write. Asked by: jarvis. Effect: cannot be undone.
What it asks for:
  path: /home/me/notes/notes.txt
  content: "new text\n"
No time limit: it does not run until you answer.
Approve exactly this, once: /approve 16 0e712e
Refuse it: /deny 16 [reason]
```

To let one kind of command run without asking, in one folder, then end that again. `1` and `RULE` stand for what the lists show:

```bash
nerva approvals allow "cargo test *" --folder /home/me/project
nerva approvals accept 1
nerva approvals rules
nerva approvals revoke RULE
```

The rule is for the agent `jarvis` unless you name another with `--agent`. For `rm *` the first command answers "It always asks."

To see beforehand what would happen with a command, and which rule fits what you approved so far:

```bash
nerva approvals test "sh -c 'cargo test'"
nerva approvals suggest
```

The first runs nothing. It shows the commands inside the line (`reads as: cargo test`), each check, and the rule that covers it or the one you could ask for. The second lists rules for commands you approved three times or more, in whatever way they were written. `--apply 1` files a request for the first one, and it counts only after your yes.

To take back a change to a file, list the changes, look at the newest one, then ask for the text from before:

```
/rollback
/rollback diff 1
/rollback 1 --execute
```

The answers are written for programs. In the second one, look for the line `diff`: "-old text +new text". The third files a request, which you approve like the one above.

A line with `file changes of one turn` stands for all the file changes of one message or one sub-agent, and `branch` says in which branch of a git project. Use its `id` in place of the `1`. If you work in two worktrees at once, undoing in one leaves the other alone.

## Limits

- What you approve starts at Nerva's next round, up to a minute later, unless an open terminal chat waits for it. `system.autonomy_tick` sets the pause.
- Commands, steps in a browser and undos run only while the mode is **Auto**. Under **Ask** or **Off**, Nerva holds your approval back and tells you to switch to **Auto** first, so the request stays waiting instead of failing. A change to a file does run after your yes in every mode.
- Undo covers what Nerva's file tools changed. For commands that delete or move files, here or on a machine you reach over SSH, set `NERVA_TERMINAL_CHECKPOINTS=1`. Other programs, web pages and sent messages have no undo. [What is kept, and how to clear it](../FLAGS.md#jarvis_terminal_checkpoints). A request to write a file says "cannot be undone" even so.
- Putting a file back needs `NERVA_ACTION_KERNEL=1` and `NERVA_TASK_MEDIATION=enforce`; without them Nerva shows the difference and nothing more. The first also lets steps that can be undone run without a request. With the second, requests from before you set it do not run. The undo takes the last exchange out of the chat, and it is refused if you write there before it has run.
- There are two stops. **Stop all agents** ends under **Trust → Emergency stop**, where you type `DISENGAGE`. The one of `/pause` and `nerva estop engage` ends with `/resume` or `nerva estop resume`. Neither lifts the other. Both hold back new work, but a step that is already running goes on and chats still answer. Both end [programs in the background](files-and-code.md). `/stop` does the same and also ends the answer of the chat it is typed in.
- File edits without asking end with a restart. They also end when the chat holds more than your own words, the model's answers and files of that folder: a web page, an attached file, the result of a search.
- A request that holds something like a password, or that is too long to show, cannot be approved in a chat. Open it under **Decisions**.
- As shipped the record uses a key file on this computer: it shows damage, but somebody who can reach that folder could rebuild it. `NERVA_AUDIT_KEY`, a long secret of your own kept outside it, closes that (if you add it later, Nerva starts a new signed part of the record from where the old one ended). Once set, keep the same `NERVA_AUDIT_KEY`: if you change it or take it out, Nerva refuses new requests until you put it back.
- Nerva moves no money. **Trust → Payments** keeps budgets and answers only.

## More

- [Files, terminal and code](files-and-code.md)
- [What each switch allows, and what it costs](../FLAGS.md)
- [Every command in a chat](../SESSION_COMMANDS.md)
- [Answer from Telegram](telegram.md)
