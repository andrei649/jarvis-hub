---
summary: Talk to Nerva in the app or the terminal, keep many conversations, find one again, copy it, and steer or stop an answer.
pages: /v2/chat, /v2/console/sessions, /v2/console/context-meter, /v2/console/transcript, /v2/projects
commands: nerva chat, nerva sessions list, nerva sessions search, nerva sessions branch, nerva sessions move, nerva sessions transcript, nerva sessions restore, nerva sessions undelete
settings: llm.project_dir, llm.kanban, channels.web_detached_seconds, channels.hold_after_stop, channels.keep_interrupted_replies, memory.context_window, memory.session_titles, memory.auto_archive_days, sessions.reset_mode, llm.operating_guidance, llm.tool_loop_enabled, channels.pending_inputs_enabled, agents.clarify_timeout_seconds
variables: NERVA_FILE_ROOTS, NERVA_CHAT_HISTORY, NERVA_CHAT_EDITOR, NERVA_SESSION_BACKUP_KEEP
tests: frontend/src/test/chat-history-search.test.tsx, frontend/src/test/chat-held-on-hub.test.tsx, frontend/src/test/composer-steer.test.tsx, frontend/src/test/sessions-transfer.test.tsx, tests/test_btw_command.py, tests/test_h316_questions_as_shipped.py, tests/test_session_branch.py, tests/test_h236_session_control_plane.py, tests/test_chat_reconnect.py, tests/test_h441_resume_selectors.py, tests/test_h388_surface_contexts.py, tests/test_h196_repo_lanes.py, frontend/src/projects/project-lanes.test.tsx, tests/test_h223_crash_resume.py, tests/test_h654_terminal_session.py, tests/test_h243_command_completion.py, tests/test_h225_editable_queue.py, tests/test_h224_line_editor.py, frontend/src/test/h232-keyboard-pickers.test.tsx
---
# Chat

You write, Nerva answers. The app and the terminal show the same conversations, so you can start in one and go on in the other.

## What it does

- **Keeps every conversation** until you delete it, with a name made from your first message. **Work → Sessions** lists them; there you **pin**, **rename**, **archive** or **resume** one, and **close** ends what it still runs and puts it away. In a chat, `/new` starts another and `/open Kettle` goes to the one with that name.
- **Asks when your request can be read in two ways.** The question stands under the chat with its choices, and **Other** takes your own words. The same answer goes on with what you chose.
- **Finds what was said.** **Search earlier conversations**, above the chat, looks through the saved messages. You read the place it found, then press **Continue this conversation** or **Use in this chat**.
- **Copies a conversation**, so that you can try another way. Type `/branch`. In the app you then choose the last message that goes along; in the terminal all of it does. The original stays as it is.
- **Chooses with the keyboard.** Press Ctrl+K and run **Choose a conversation…**, **Choose a model…** or **Choose a skill…**. Type to narrow the list, move with the arrow keys, press Enter. The conversation opens; a model or a skill is written at the start of the message box, and you send it. In `nerva chat -i`, `/switch`, `/model` and `/skills` open the same kind of list.
- **Completes commands.** Type `/` and the first letters of a command, and those you may run are listed over the message box; Tab takes one, and then its next word. In `nerva chat -i` Tab does the same. A mistyped command is not run: the answer names the closest ones.
- **Answers a side question.** `/btw what did I ask first?` is answered by a model on this computer. Neither the question nor the answer becomes part of the conversation.
- **Lets you steer or stop.** While an answer is being made, type a correction and press **Steer**, which the model reads at its next step, or **Redirect**, which stops it at once and goes on with your words. **Stop this reply** ends it, and **stop reply** in Sessions ends one that you started on another device. After a stop, what you write next waits under **Messages waiting on the hub** until you press **Send this message** or **Resume chat**.
- **Goes on when the connection breaks.** Nerva keeps writing for up to 30 minutes with no page open. The page picks the answer up at the word where it stopped and does not send your question again.
- **Takes files and pictures.** Under **Attach**, **Whole file** sends the text of a PDF, Office or text file and keeps the file with the chat; **Files** lets you choose a passage ([Documents](documents.md)). **Images…** takes up to eight pictures of 4 MB each, once you have [a model that can see](pictures.md). In the text, `@file:PATH` and `@url:ADDRESS` add a text file, a document or a web page to one message.
- **Fits the answer to the place where you read it.** The model is told that the app draws headings, lists, tables and code, that a terminal shows plain text, and that an answer to the microphone of the computer Nerva runs on is heard. `llm.operating_guidance` turns this off or takes your own words for a place.
- **Files a conversation under a project** of the [Workshop](workshop.md), and moves one to another Nerva as a file.
- **Gives a chat a lane in a git project.** Open **Projects** in the side column of the chat page. **New lane…** makes a second folder of the repository on a branch of its own, begun at the **base branch** you pick, with a new chat or this one in it. **Move this chat here** puts the chat you have open into a lane that is there. From its next message on, its file tools read and change files only in that lane. This does not hold a terminal command: that runs in the folder it asks for, or else in the first one the terminal may use. `@file` reads the file you name.

## Example

In a terminal: a new conversation, a question, a name, a side question, and a copy to try something else. Without `/new`, `nerva chat` goes on in the conversation that is open, often the one in the app.

```bash
nerva chat "/new"
nerva chat "The kettle is broken. Write a note to the shop."
nerva chat "/title Kettle"
nerva chat "/btw what did I ask first?"
nerva chat "/branch A shorter note"
nerva sessions search kettle
```

`/branch` answers "Copied this conversation into a new one and switched to it. The original (…) is unchanged." `nerva sessions list` now shows both, **Kettle** and **A shorter note**. For a chat that stays open in the terminal, type `nerva chat -i`, and then `/help` for its commands. It names each tool while it runs, and Ctrl+C stops the answer without leaving the chat. What you type meanwhile waits: `/queue` lists it, and Up takes it back into the draft to change it where it stands. Ctrl+G opens the draft in your editor, `/keys` lists the other keys, and `/mouse on` lets you click in the draft. If its window was closed or the program was killed, the next `nerva chat -i` names the conversation and says what to type to go on with it, also in an answer that is still being written. `nerva chat -i -r ID` opens it at once, and says there which approvals asked for in it still wait for you.

To carry a conversation to another Nerva, write it to a file. `ID` is the first word of its line in `nerva sessions list`:

```bash
nerva sessions transcript ID --transfer --out kettle.json
nerva sessions restore kettle.json
```

The second command, on the other computer, changes nothing yet. It shows the name, the number of messages, and the line to type to confirm. In the app, press **preview** and then **download portable JSON** in Sessions, and use **Restore portable chats** on the other side.

## Limits

- Nerva needs a [model](models.md). Without one on this computer, and without a key for a provider, the reply says so and nothing is sent. `/btw` always needs one on this computer.
- The model does not read the whole conversation again each time. It gets the six newest messages, yours included. The saved conversation stays whole. `memory.context_window` changes the number, and `/context` shows how much of what the model can read is in use. A provider gets less: see [What leaves this computer](local-and-cloud.md).
- A correction reaches the model at its next step. An answer that is written in one go has none left: press **Redirect** there. With **Steer** your text stays below the chat as **Correction**, for you to send yourself. It is gone when you reload the page.
- A question comes only from an agent that may use tools (`llm.tool_loop_enabled`, off as shipped). It waits an hour, or as long as `agents.clarify_timeout_seconds` says, and then the answer goes on without yours. `channels.pending_inputs_enabled` turns questions off.
- An answer that is being written does not survive a restart of Nerva. The words you already had are kept, marked as cut off.
- As shipped no model that can see is set, and the page says "Vision model unavailable". A photo in HEIC format and an animated picture are refused with the reason. **Files**, **Whole file** and `@file` take a PDF, and `@url` reads one from the web. `@file` reads only from the folders you shared with Nerva: as shipped, a folder `workspace` in its data folder, which you make yourself. `NERVA_FILE_ROOTS` names others. See [Files and code](files-and-code.md).
- The file for another Nerva holds the text of the last 100 messages at most. Pictures, tools, approvals and the project stay behind, and known secrets are masked.
- One chat at a time works in a lane. A lane with work that is not committed, pushed or merged is not removed. Only folders you shared with Nerva can be projects. The folder set as `llm.project_dir` is listed as shipped; to give projects names of your own, turn on the board (`llm.kanban`).
- A deleted conversation can come back with `nerva sessions undelete`, as long as it is among the ten newest deletes.
- In a terminal, Shift+Enter makes a new line only where the terminal tells it from Enter; Alt+Enter always does. `NERVA_CHAT_EDITOR=readline` runs the terminal chat on GNU readline if its own keys do not suit your terminal.

## More

- [Keep a chat reply through a lost connection](../chat-reconnect.md): windows, waiting messages, cut-off answers
- [Chat commands](../SESSION_COMMANDS.md): `/compress`, `/plan`, `/loop` and the others
- [Find, delete, export and import conversations](../foreign-session-resume.md), also from Claude Code and Codex
- [What leaves this computer](local-and-cloud.md)
