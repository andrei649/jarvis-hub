---
summary: Let Nerva read and change files in the folders you name, run commands and scripts, and give work to a coding agent of your choice.
pages: /v2/console/terminal, /v2/console/execution-targets, /v2/console/processes, /v2/console/files, /v2/console/outside-agents, /v2/console/sandbox, /v2/console/code-intel, /v2/console/code-review, /v2/console/decision-inbox
commands: nerva chat, nerva processes list, nerva processes show, nerva processes stop, nerva processes restart, nerva outside add, nerva outside login, nerva outside run, nerva outside show, nerva lsp list, nerva lsp install, nerva lsp trust, nerva lsp definition, nerva kernel explain, nerva acp
settings: llm.tool_loop_enabled, llm.editor_tools, llm.project_dir, llm.execute_code, llm.execute_code_image, llm.execute_code_target, security.sandbox_timeout, security.sandbox_memory
variables: NERVA_FILE_TOOLS, NERVA_FILE_ROOTS, NERVA_FILE_WRITE_ROOTS, NERVA_TERMINAL_TARGETS, NERVA_TERMINAL_LOCAL_HOST, NERVA_TERMINAL_LOCAL_ROOTS
tests: tests/test_file_tools.py, tests/test_h241_operator_control.py, tests/test_h304_patch_matching.py, tests/test_h505_file_tool_confinement.py, tests/test_local_transport.py, tests/test_h302_background_processes.py, tests/test_h588_remote_terminal_job.py, tests/test_h138_browser_terminal.py, tests/test_h219_saved_target.py, tests/test_h280_target_limits.py, frontend/src/panels/terminal.test.tsx, tests/test_code_tools.py, tests/test_h305_remote_code.py, tests/test_h421_outside_agents.py, tests/test_lsp_rows.py, tests/test_h564_edit_diagnostics.py, tests/test_h055_lsp_cross_os.py, tests/test_h405_verification_gate.py, frontend/src/panels/files.test.tsx, tests/test_h142_move_and_replace.py, tests/test_h184_reveal_and_trash.py, tests/test_h216_file_preview.py, tests/test_h474_worktree_lifecycle.py, tests/test_h186_git_ship.py, frontend/src/panels/git-review.test.tsx, tests/test_h217_windows_wsl_launch.py, tests/test_h056_editor_lifecycle.py, tests/test_h542_editor_profile.py
---
# Files, terminal and code

Nerva can work in folders of yours: look for something, change a file, run the tests. It reads by itself, and asks you before it changes a file or runs a command on your computer.

## What it does

- **Reads and searches** in the folders you name. It reads the text of PDF, Office and other documents too ([Documents](documents.md)); a search looks into text files only. Files that look like they hold a password or a key are left out.
- **Changes files**: writes one, replaces a passage or deletes one, each after your yes. A passage that stands in more than one place, or that is only similar to what the model remembers, is not replaced: the model hears where it stands and looks again. The text from before is kept, and you can [take a change back](tasks-and-approvals.md).
- **Runs a command** in a folder you name, after your yes. The request says in words what the command would do, such as "High risk: recursive delete". A few commands, such as erasing a whole disk, are refused whoever approves them.
- **Runs commands where you choose**: on this computer, in a container without your files and without the internet, or on a machine you reach over SSH. You choose it under **Build → Execution targets**, and each request names the place. **limits…** there says how long a command may take, and how much memory and disk it may use. **Keep a session** gives the container a folder that stays from one command to the next.
- **Keeps a long program going** while you write on: a build, a server, a download. It has a time limit, and the chat hears when it ends. On a machine you reach over SSH it goes on when the connection breaks or Nerva is off, and you read on later.
- **Goes on when a test fails.** When a check of the project fails after a change, the model gets the turn back and repairs it, or says what still fails. The line under the answer says when changed code was not checked. `/verify on-stop off` in a chat stops the first, and `/verify ledger` lists the checks that ran.
- **Gives you a terminal in the app.** Under **Build → Terminal** you type a command, approve it there and see what it writes as it comes. The terminal is still there after another page or a reload.
- **Runs a script it wrote** in a container, without your files and without the internet, to count or compare a lot of data. The request shows the whole script. When you keep values between scripts, one yes starts a session, and later scripts of that chat go on in it without asking. You can name another machine of yours for scripts; then they run in a container there and not here.
- **Checks code after a change** with a language server, and tells the model which new mistakes the change brought in, with file and line, also in the other files it changed in that project since the server started. After you take a change back, the next check is of the files as they are then. What you or another program change in a file that Nerva did not edit can stay unseen until `nerva lsp stop`; the next edit starts the server again.
- **Gives a chat its own copy of a git project.** After `/worktree new login`, this chat changes files in a second folder on a branch of its own, so two chats do not get in each other's way. `/worktree use login` goes on there later, with whatever is not committed. In the app, **Projects** beside the chat does the same with a list of branches to begin at ([Chat](chat.md)).
- **Shows what changed in a git project, and takes it to a pull request.** **Build → Code review** shows what is not committed, what a branch added, or what the last turn of an agent changed. Tick files to stage, unstage or discard them, then commit, push and open a pull request on GitHub. Each step stays on a list there, with an undo that says how far it goes. The page also lists the copies of the project.
- **Is the coding agent of your editor.** In Neovim, Emacs or another editor that speaks the Agent Client Protocol you chat with Nerva beside your code. It works in the folder that is open, shows each change to a file as a diff and writes it after your yes there. Closed chats can be opened again. A chat in the editor has the coding tools only, and you can change that list. The editor's mode picker has **Read only**, in which nothing is changed or run. [Nerva in your editor](../ACP_EDITORS.md) has the settings.
- **Gives a task to a coding agent of another maker**, which works on its own copy of your project. You get its changes as a branch of git and merge them if you like them.
- **Shows files in the app.** Under **Settings → Files** you look into folders that you list in `NERVA_FILE_BROWSER_DIRS`: read a text, see a picture, play a sound or a video, download and upload. When a name is taken, you see the file that has it and keep both or replace it; a replaced file goes to the trash of the computer. **show beside the conversation** keeps a file in view while you chat. **download** asks where to save, where the browser has such a dialog, and a copied picture can be pasted on the list. Renaming, moving to another folder, **to trash…** and deleting there make a request; only deleting is for good. On the computer Nerva runs on, **show in folder** opens the file manager with the file selected.

## Example

Put this in the file `.env` in Nerva's folder, with a folder of yours, and start Nerva again. The first two lines are for files, the rest is for commands:

```
NERVA_FILE_TOOLS=1
NERVA_FILE_ROOTS=/home/me/project
NERVA_ACTION_KERNEL=1
NERVA_TERMINAL_TARGETS=1
NERVA_TERMINAL_LOCAL_HOST=1
NERVA_TERMINAL_LOCAL_ROOTS=/home/me/project
```

Let the model use its tools:

```bash
nerva config set llm.tool_loop_enabled true
```

For a file, ask in a chat: "Put today's date on top of notes.txt." The request shows the file and the new text, and the file changes only after your yes.

For a program that takes long: "Run build.py in the background, for ten minutes at most." The request under **Work → Decisions** names the command, `local-host` for this computer, and the ten minutes. After your yes, the program is under **Build → Background programs** and here:

```bash
nerva processes list
nerva processes show PROGRAM
nerva processes stop PROGRAM
```

The first prints "proc_47e93a70 running python3 build.py" and until when. The last answers "Ended after 61 s: you stopped it." **Background work** beside the message box lists the programs of the open chat alone, with **Stop**; `/processes stop here` ends them all.

To run commands yourself, press Ctrl+` on any page of the app, choose **New terminal** and type `python3 build.py`. **Ask to run** shows the request in place, and **Run it** starts it. Tick **Let me type into it while it runs** for a program that asks questions. `cd` and `clear` need no yes. Ctrl+Shift+` opens another terminal, Ctrl+Shift with an arrow goes to the next, and Ctrl+Shift+W closes one where the browser leaves that key to the page.

To have Python code checked, install a language server and allow it in one git project. The first command makes a request that you approve too:

```bash
nerva lsp install pyright
nerva lsp trust /home/me/project
```

After a change with a mistyped name, the model then reads `shop.py:4:16-20` and `"itens" is not defined`. If you approve the change later, it reads that at the start of its next turn. You can ask the server too, here where the name at line 4, column 16 is defined:

```bash
nerva lsp definition /home/me/project/shop.py 4 16
```

To start a chat in its own copy of the project, begun at the newest main branch, and to go on in it later:

```bash
nerva chat -w login --fetch "Fix the login test."
nerva chat -w login "Now add one for a wrong password."
```

The first line says where the copy is and at which commit it began.

## Limits

- As shipped there are no file tools and no terminal: you switch them on as above. `NERVA_FILE_WRITE_ROOTS` keeps changes to fewer folders than reading. `NERVA_ACTION_KERNEL` also lets steps that can be undone run without a request.
- One chat at a time works in a copy of a project. `--fetch` connects to the address of the project's remote; Nerva gives it no sign-in, so for a private repository run `git fetch` yourself and leave `--fetch` out. Work that is not committed, pushed or merged is never removed with a copy.
- In Code review, staging and a new branch happen at your click. Discarding, a commit, a push and a pull request wait under **Work → Decisions**, and nothing is done when anything changed since you looked, or outside `NERVA_FILE_WRITE_ROOTS` when you set it. Nerva does not push to `main` and the like, overwrites no commits of others, does not run the project's own git hooks and does not sign commits. To push to GitHub or open a pull request, store a key as `github_pr_token` under **Settings → Secrets**; it needs to write contents and pull requests of that repository. What the last turn changed is known for changes made with the file tools, and for commands with `NERVA_TERMINAL_CHECKPOINTS=1`.
- A command starts in the folder you named, but it runs with your rights and can reach the rest of the computer. Read it before you say yes. Commands run only while the [approval mode](tasks-and-approvals.md) is **Auto**.
- A command is one program with its arguments. For `&&` or a pipe, Nerva has to write a script first. A command that does not run in the background is ended after a minute, or after up to ten when the request says so.
- The limits of **Execution targets** stop a program on this computer that runs away, not one that works around them. For that, use the container. On a machine behind SSH only the time, and what a program in the background prints, can be limited, and on Windows only the times of this computer.
- The terminal of the app is no shell: each line is one program and one request, on the computer that Nerva runs on. What you type into a running program is not asked about again, so a shell is not offered that. Programs that draw on the whole screen, such as `vim`, may look wrong. A terminal without a program ends when no page has shown it for half an hour, and all of them end with Nerva.
- On Windows a command that begins with `npm`, `npx` or another `.cmd` script takes no word with one of `& | < > ^ % ! "`, and `bash` needs Git for Windows. Under WSL a plain name starts the program of the Linux, never the one of Windows. A refusal says what to do instead.
- At most eight programs run in the background, each for a day at most. They end with Nerva, and with `/pause` in a chat. Those on another machine do not end with Nerva; while that machine does not answer, a stop waits until it does. **Stop all agents** in the app does not end them.
- Scripts in a container need Docker, `llm.execute_code` on, and a restart of Nerva. To keep values between two scripts, also name an image with its digest in `llm.execute_code_image`. A session ends after a quarter of an hour without use, and the next script asks again.
- For scripts on another machine, name it in `llm.execute_code_target`, as it is called under **Execution targets**. It needs Docker and that image, which you pull there once. The scripts, and what Nerva's tools answer them, go to that machine; your project folder and your keys do not. An account that may use Docker can usually do anything on its machine, so take a machine you keep for this.
- Coding agents of others need Linux with `bubblewrap`, a git project in `llm.project_dir`, and usually an account of yours with their maker. Nerva installs none of them. What such an agent does inside its copy is not asked for step by step, and it can send your project to the hosts you allow. The tests use a small program in place of a real agent.
- Language servers start only in a git project that you trusted, and each is shut in: it reads that project, writes only a folder of its own and has no internet. Linux needs `bubblewrap` for that; macOS and Windows bring what is needed, but that has not been tried on such a computer yet; where it does not hold a server, none starts. `pyright` also needs Node.js. On Windows only the servers that `nerva lsp list` shows as "via npm" can start.

## More

- [Coding agents of other makers](../OUTSIDE_AGENTS.md)
- [A copy of the project for one chat](../SESSION_COMMANDS.md#worktree--a-copy-of-the-project-for-this-conversation-h474)
- [Programs in the background](../SESSION_COMMANDS.md#processes--programs-that-run-in-the-background-h302)
- [Every switch for files, terminal and code](../FLAGS.md)
- [Tasks and approvals](tasks-and-approvals.md)
