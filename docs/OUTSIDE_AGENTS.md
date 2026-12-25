# Outside agents: Codex, Claude Code, Gemini CLI and others on a copy of your project

Some coding agents bring an agent loop of their own. Nerva can give one of them a task and take its answer and its changes back.
The program does the work; Nerva decides what it can reach.

Nothing of this runs until you add an agent. Nerva installs none, and no account is connected by itself.

## What you need

- Linux with [bubblewrap](https://github.com/containers/bubblewrap) (`apt install bubblewrap`) and user namespaces. Nerva shuts the
  program into its folder with the first and into its list of hosts with the second. On macOS and Windows, and where one of the two
  is missing, no outside agent starts. There is no setting that starts one anyway. **Console → Build → Outside Agents** says what is missing.
- A git project as `llm.project_dir`, inside your file folders (`NERVA_FILE_ROOTS`).
- The agent's program, installed by you, with an [Agent Client Protocol](https://agentclientprotocol.com) (ACP) mode.

## Add one

```bash
nerva outside add gemini --host generativelanguage.googleapis.com --host oauth2.googleapis.com -- gemini --acp
nerva outside add opencode --host api.openai.com -- opencode acp
nerva outside add codex --host api.openai.com --host chatgpt.com --host auth.openai.com -- codex-acp
```

Or use the page **Console → Build → Outside Agents**.

What stands after `--` starts the program in ACP mode. The protocol's own
[list of agents](https://agentclientprotocol.com/get-started/agents) gives `gemini --acp` and `opencode acp`. For Codex and Claude it
names adapters, `codex-acp` and `claude-agent-acp`, which are programs of their own.

`--host` names what the program may reach, once for each host. An entry covers the host and everything below it; `*.example.com` is a
pattern, `example.com:443` one port. The hosts above are examples: a run says which hosts it asked for and did not get. For a model on
this computer write the port, for example `--host localhost:11434`. A name that leads to this computer or into your home network is
refused unless the entry names that very host. The port Nerva itself answers on (`JARVIS_PORT`) is refused on every address of this
computer, whatever name leads there. A web server you put in front of Nerva has a port of its own: do not list that one.

`--show FOLDER` lets the program read a folder outside the project. Your home folder and Nerva's data cannot be shown.

## Sign it in

The program gets no key of Nerva. It signs in by itself, in a home folder of its own under `<data>/outside_agents/<name>/`:

```bash
nerva outside login codex -- codex login
```

This starts the program's own login command in your terminal, on the computer the hub runs on. It runs there like any program you start,
not shut in. When a sign-in is missing, the run ends and says so.

## Give it a task

- In a chat: ask for it. The model sees the tool `outside_agent` once you have added an agent, and its call waits for you. The card shows
  the program, the hosts it may reach and the whole task. If you change the agent after the card was made, the card no longer runs.
- Yourself: `nerva outside run codex "fix the failing tests" --wait 600`, or **Start** on the page. That needs no card.

A run is a [sub-agent](DELEGATION_PATTERNS.md) with another program behind it. It counts against the same limits, and you see it in the same
list. It may take up to an hour.

| You want to | Command |
|---|---|
| see the agents and their runs | `nerva outside list` |
| read a whole answer | `nerva outside show RUN` |
| see what it did | `nerva outside show RUN --events`, or **What it did** on the page |
| end a run now | `nerva outside stop RUN` |
| take an agent off the list, and its folder with the sign-in too | `nerva outside remove NAME --forget` |

## What comes back

- **The answer** is told in the chat that asked, quoted, as another agent's words. Nerva takes it for text from outside, not for your word.
- **The changes** are one commit on a branch `sub/…`, in a folder below `.worktrees/`. Your project is as it was. Read them with
  `git diff HEAD...sub/…` and merge them if you want them. More than 5,000 files or 64 MB are left in the folder uncommitted, and the
  run says so. Files that your `.gitignore` names, and what lies in a submodule, are not committed.
- **What it did** is in the run's transcript: its plan, each tool it used with the files it named, each question it asked and the answer
  it got, and what it says it used. A thought is counted, not kept.

## What it can do, and what Nerva does not see

Inside its own loop, Nerva's approvals and the Action Kernel see nothing. So the limits are around the program:

- It writes in its own copy of the project and in its own home folder, and nowhere else. Of this computer it sees the system's programs
  and, of your home, only the way to its own folders. The project's git history is not there, so a program that wants `git log` does without.
- It reaches the hosts on its list. Every connection goes through Nerva's gate, is in the network monitor as `child:agent:<name>`, and
  follows your refused websites and your proxy too.
- An hour is its limit. Processor time, memory and disk space are not limited.
- It gets no key, no tool, no memory and no chat of Nerva, and no terminal or file access through Nerva.
- When it asks for permission, Nerva answers for that once: yes to reading, searching, editing, deleting, moving and running programs,
  because it can only do that in its own folder, and no to everything else. It never answers "always".
- `nerva outside stop`, the emergency stop and the kill switch end it with everything it started. So does the end of the hub.

What is left to you: what it sends to the hosts you listed is sent, your project's files among it. Its provider's prices and terms apply,
and the cost in the transcript is the program's own figure. Read its changes before you run them: they are a stranger's code.

A run that was going when the hub ended is reported as lost. Nerva does not go on with it by itself, because you approved one run of that
program and not Nerva's own agents in its place.
