# Keep a chat reply through a lost connection

A reply belongs to the hub, not to the page that asked for it. If the
connection drops, the page reloads or the tab closes, the hub goes on writing
the reply and keeps it. The page picks it up again from the word it stopped at,
without sending the question a second time.

This is on by default for every question the owner sends from desktop Chat,
including those with images, attachments or reviewed sources. To turn it off
in this browser, open **Options** and press **Reconnect text replies**. With it
off, a lost connection stops the reply. A command that moves the chat to
another conversation, such as `/retry`, `/undo` or `/compress`, is picked up in
the conversation it left; the page then follows it to the new one. **Stop**
always stops the reply, whichever page asked.

An image question is sent alone: the page that sent it keeps other messages in
the message box until the answer arrives. When a separate vision model describes the images, the
answer is not saved in the chat. The hub keeps such an answer for the same
time, until a page has shown it. After that, reloading the page no longer shows
it, so copy what you need.

A reply that nobody reads is kept for 30 minutes, counted from the moment the
hub notices that the page is gone. The `channels.web_detached_seconds` setting
changes that time (0 to 3600 seconds). At 0 a reply stops as soon as its page
goes away, and a chat cannot move to another window while a reply is running.

### Resume the same reply

| What happened | What the page does |
| --- | --- |
| The connection drops | Shows **Reconnecting to the same reply** and how long the hub keeps it, and tries again, more slowly the longer it takes. If the hub never confirmed the question, it says that the question may not have arrived. **Reconnect now** tries at once. So does coming back online or returning to the tab. Once the page has heard from the hub again, a later drop gets the full time anew, even if the reply was silent in between. |
| The page reloads, or you open the chat again | Reads the saved messages, then draws the running reply from its first word and follows it. Questions waiting behind it are shown too, and each reply follows in turn. |
| You open another chat meanwhile | The hub finishes the reply, and saves it unless it is an unsaved image answer as described above. Open the first chat again to follow it. |
| The reply finished while no page was reading | Shows the saved reply. If it could not be saved, the hub still replays it within the 30 minutes. |
| Another window or device is reading it | Says so and offers **Continue here**. Nothing is taken until you press it. |
| The hub restarted | Says so. The fragment stays on screen and the saved conversation is read again. |
| The time ran out | Says so, with the same check of the saved conversation. |

If a reply could not be recovered, check history and activity before you
decide whether to send another message. An action may have finished even if its
confirmation never arrived.

A question that Nerva asks you waits until a page has received it. One that was
answered or withdrawn in the meantime is not asked again when a page returns.

Some replies appear all at once. For example, when Nerva needs the complete
text to check for private values, it can wait until generation finishes
before displaying the first word. Reconnection also works during that wait.

What the hub keeps:

- The running reply lives in the hub's memory only. A restart of the hub ends
  it. The words that were already shown are also
  [kept on disk](#read-an-interrupted-answer-after-reopening) until the whole
  reply is saved.
- Only the sign-in that sent the question can see, continue or stop its reply.
  The page that has a reply holds a random key for it, never written to browser
  storage. When another page takes the reply over, the earlier key stops
  working.
- At most 16 replies are kept at a time. A finished one that nobody is reading
  makes room first. If all 16 are still being written, a new question uses the
  ordinary stream, which ends with its page.
- A very long reply keeps its start in one piece and its last events one by
  one. Beyond about 2 MB that no page has received, the model waits for a page
  to return.

For a client of the hub API: `GET /chat/stream/live?session_id=` lists the
caller's own kept replies with the seconds each is kept unread
(`kept_seconds`), `POST /chat/stream/attach` continues one from its
start with a new `X-Nerva-Reconnect` key, and `POST /chat/stream/resume`
continues after `Last-Event-ID` with the key the page already has. Add
`X-Nerva-Replay: 1` there if the client can draw a long reply again from its
start; otherwise falling too far behind answers 409. While a kept reply says nothing, the
hub sends the comment `: ping` every 2 seconds, without an event number: a client that
hears nothing for about 7 seconds has lost the connection and can resume. A client that prefers one
two-way connection can use the [chat wire](chat-wire.md).

### In the terminal and in an editor

`nerva chat -i` and an editor connected through `nerva acp` pick up a dropped
connection by themselves. The terminal says that the connection dropped and
goes on with the same reply; it prints nothing twice. After each drop both keep
trying for up to 5 minutes, also while the hub is unreachable. After that, or if
the hub restarted, they say that the reply stopped. **Stop** in the editor and `Ctrl+C`
in the terminal still end the turn on the hub at once. If the terminal is
killed instead, the hub goes on with the reply for the time described above, and
the next `nerva chat -i` [offers to read it on](cli-chat-receipts.md#after-a-crash-h223).

A single question, `nerva chat "..."`, and an image sent from the terminal use one
plain connection, without this. If it drops, look at the conversation before you ask again.

If the conversation open in `nerva chat -i` was deleted in another window, the
terminal says so at your next message. That message was not sent and waits, with
any you type after it. `/switch` lists your conversations. `/switch N` or
`/switch new` goes on there and sends what waits once, in order. `/queue clear`
drops it.

### Use a two-way connection

In desktop Chat, **Options → Use a two-way connection** carries new replies
over a WebSocket. It is off by default and remembered in this browser. The hub
then waits for Chat to confirm each part of a reply, and either side notices a
dead connection within about 10 seconds. A dropped connection is recovered as
described above. If the socket cannot be opened, for example because a proxy
blocks it, the question goes over the ordinary connection. A question with an
image is always sent that way, and a window opened on another gateway always
uses the ordinary connection.

### When a chat save cannot be confirmed

If the native app cannot open Chat at all, follow the
[desktop startup steps](../desktop/README.md#if-the-desktop-cannot-start).

A reply can arrive even if the hub cannot write its chat history. If a save
fails, desktop Chat keeps the question and reply in a warning above the composer.

1. Choose **Copy exchange** and paste the text somewhere safe. If clipboard
   access fails, copy the selected text manually. Attachments are separate.
2. If the warning mentions space, free space on the machine running the hub.
   Otherwise check that the hub can write its local history.
3. Check the conversation and any actions before repeating a request. A later
   successful save can include earlier messages still held by the hub.
   An answer visible in an open tab alone does not establish that it was saved.
4. Choose **Dismiss warning** after keeping the text you need.

Each warning keeps its own copy in this tab, including when you switch chats
or refresh saved messages. The copy is lost on reload, closing the tab or
changing accounts. Browsers may skip the prompt before leaving. If the page itself
breaks, it does not reload over such a copy, a message you are typing or follow-ups you
hold: the [recovery screen](TROUBLESHOOTING.md#symptom-cause-fix) shows them to copy. A disconnected
client must receive the final notice to show the warning. No question is
automatically resent to repair a write.

### Find, name or copy a conversation from Chat

Use these commands in a signed-in owner chat. Finish the current reply and send the command on its own. Leave attachments out.

| Type | What happens |
| --- | --- |
| `/sessions` | List up to five recent conversations with IDs. |
| `/title` or `/title Trip notes` | Read the saved name or give the selected conversation a one-line name of up to 100 characters. |
| `/open Trip notes` | Open by title in this desktop tab. An exact ID, a unique prefix or `latest` also works. Choose from the matches if the name is ambiguous. |
| `/open` | Enter a name or ID. With an empty composer you can also choose **Options → Open a saved chat**. |
| `/branch` | Review the redacted messages, select the last one to copy, optionally choose a project and create the copy. **Open copy** switches this tab. The original stays intact. |
| `/new`, `/undo [N]`, `/retry`, `/compress`, `/save` | Start again, take exchanges back, send the last message again, summarise the older messages, or save a file. See [Session commands](SESSION_COMMANDS.md#manage-the-conversation-from-chat). |
| `/context` | Inspect the estimated context budget for this conversation. |

**Keep emergency controls separate.** Bare `/resume` and `/unpause` lift the hub emergency stop. Supplying an argument refuses that action. Use `/open` to continue a conversation.

Opening a chat reads up to 20 recent messages without changing the shared default or archive state. Check the recipient before sending the next question. The desktop handles `/open` and `/branch` locally. Neither needs a model call. The branch review uses the same limits and retry receipt as [Sessions](hermes-preview.md#branch-a-chat-or-move-it-to-a-project).

### Bookmark a conversation

On the Chat page the address in the browser names the conversation you see. Bookmark it, or
copy it, and it opens that conversation again after a refresh, in another tab or in another browser
where you are signed in. Opening it only reads: the conversation that the rest of Nerva uses does not
change. When you choose another conversation or start a new one, the address follows. **Back** to an
entry of the Chat page opens the conversation of that entry. If you have unsent text or an attachment there,
the page stays on the current conversation and says so.

If the conversation was deleted, or another one later took its place, the page says so and shows no
other conversation until you choose **Open current chat**. An address that names no conversation, or
one of [another hub](GATEWAYS.md), shows the current chat with a line that says why.

Whoever reads the address learns only the conversation's identifier. The messages still need your
sign-in. The hub's own page count leaves the identifier out.

### Find a session, a project or a skill

Press **Ctrl K** (**Cmd K** on a Mac) and type a few words. One list, best match first, holds the pages of
Nerva, your sessions, your projects (the boards in Workshop) and your installed skills. Each row says
which of these it is. **Enter** opens the row: a session at its own address, a project on its board, a skill
on the Skills page.

Words may be in any order, without accents. All saved sessions are searched by title, archived ones too, and
an earlier title of a continued session leads to where it continues. To search what was said, use the search in
**Sessions**. You can also paste a whole session ID, or at least its first eight characters. A conversation in
which only visitors or guests wrote is found by its whole session ID alone.

Opening a session changes nothing else: the conversation that the rest of Nerva uses stays. If you have
unsent text or a reply is still being written, the page stays on the current conversation and says so.
If something could not be searched, for example because you are not signed in as the owner, a line under
the list names it.

### Be told when a reply is ready

A browser that has Nerva open can tell you when you look at another page or application: a reply is
ready or did not finish, Nerva asks you a question, or an action waits for your decision. Turn it on under
**Settings → Personalisation → Notifications in this browser**. It is off until then. The browser asks for
its own permission at that moment, and **Send a test** shows one at once.

A click, or the button **Open the conversation**, returns to the conversation it is about: in the tab that shows it, or
in a new one if none does. Other tabs stay on their own conversation. A decision leads to its card
through **Review in Nerva**. A notification never approves, denies or sends anything, and its text names
no conversation, request or message, because a lock screen shows it to anyone.

Each reply, question or decision is announced once in a browser, also when several tabs are open. A
new announcement about a conversation takes the place of the earlier one. It goes away
when you open the conversation yourself, when the decision was made (one that stands for several goes away when
no decision waits any more), or when you sign in as somebody else.

- A Nerva page must stay open. With none open, nothing is shown, although the hub goes on with the reply.
- A reply is announced by the tab that waits for it. If you open another conversation in that tab, the hub goes on with
  the reply, but nothing announces it.
- Browsers allow this over `https` or on the computer that runs Nerva (`localhost`). Over plain `http` on
  your local network they do not, and the settings say so.
- Safari and Firefox may show no buttons on the notification. A click on it does the same.
- A decision on [another hub](GATEWAYS.md), after its page was closed, leads to the Gateways page, where you choose
  that hub first.
- The desktop application shows its own notifications, for decisions only.
  A click there opens the list of decisions on Linux; on macOS and Windows it does nothing yet.

### Open the same chat in another window

In a saved conversation, choose **Options → Open chat in a new window**.
Allow pop-ups for your hub if the browser blocks it. The new window opens
the saved conversation and checks that the selected agent is still available
to the signed-in user. Your unsent draft stays in the original window.

One window writes in a conversation at a time. The new window takes over: a
reply that is still being written moves there and continues from its first
word, and **Send**, **Steer** and **Stop** work there. The original window
shows the saved messages and says **This chat is open in another window**.
Approvals can be answered in either, and `/new` starts a fresh chat from either.

To bring the chat back:

- Choose **Bring back here** in the original window. The running reply and the
  text you were typing in the other window come along. Your own draft stays,
  with the moved text below it.
- Or close the other window. The original becomes the writer again, reads what
  was saved and continues a reply that is still running. Text left in the
  closed window arrives too when the browser delivers it before closing.

The moved text keeps the agent it was written to. If your message box is empty, **To** changes to
that agent. If it already holds something for another agent, the page asks who gets it all, and
**Send** waits for your answer. When that agent is not available, when your own words have no agent
yet, or when a window of an older Nerva does not say whom the text was for, nothing is sent until
you choose.

Reloading the other window is not closing it. It takes the chat back, together
with the text typed there. The text stays here if you edited it in the
meantime or the reload took longer than 30 seconds.
The original window then offers **Continue here**, which does the same as
**Bring back here**.

Nothing is sent again when a chat moves, and the hub never writes the same
reply twice. If the other window is doing something that cannot be moved, such
as a question the hub has not confirmed yet, it keeps the chat until it
finishes and this window says so. A window that crashed or does not answer
loses the chat within a second.

In the desktop app, choose **Options → Open chat in the floating window**. The
app opens no other windows, so one chat at a time can be outside the main
window. The floating window takes over the reply and the chat in the same way.
Both windows must be open on the same [gateway](GATEWAYS.md).
**Bring back here**, or **Open in app** in the floating window, returns them
with the text typed there. **Open in app** also works when the main window went
on to another chat: it opens the moved one. If the main window holds unsent
text, an attachment, waiting messages or work that cannot be moved, it stays
where it is, says so and shows the floating window again. If the floating
window holds unsent text, an attachment or a running reply of another chat, it
keeps that chat and the main window says so.

The same rule covers ordinary tabs. Click into
the message box to write there. The other tab gives way by itself when it is
idle and has no unsent text. Otherwise choose **Continue here**.

Windows find each other through the browser's own locks, which need `https` or
`localhost`. Over a plain `http` address on the local network, or in another
browser or device, windows cannot see each other. The hub still lets only one
of them read a running reply and offers it to the others with **Continue here**.
Use **Options → Refresh saved messages** there to see replies saved elsewhere.
Refresh reads the latest 20 messages.

Opening, refreshing or reloading a paired window does not select a new
default chat on the hub or unarchive a conversation. **Resume** in Sessions
still does both when needed. If a conversation was deleted or replaced,
check the notice and choose what to open.

The two windows share the browser's sign-in. Each keeps its own selection
in tab storage. The new window receives the conversation identifier, its
instance and the saved recipient choice. The address contains none of them.
Closing the last window can lose unsent text. Enable [encrypted draft recovery](#recover-unsent-text)
first if you need it.

### Correct a running local reply

While a text reply is running in Chat, type a short correction and choose
**Steer** (**Ghidează**). For example, ask for the amounts in euros. This
queues guidance for the active turn. A request already in flight cannot
change. The confirmation means the hub accepted the message.

If the model fails before showing text and an [allowed fallback model](model-fallbacks.md#order-the-fallback-models)
can retry, Nerva includes pending corrections in order. Each request can
take up to 32. The replacement must have room for the updated request.
In a tool loop, earlier tool results stay in the conversation. Guidance
cannot approve an action. A partial streamed answer prevents automatic replay.

Chat keeps a copy below the conversation until it can match the correction
to a successful model request. The model may still ignore the instruction.
If you press **Stop**, lose the connection or get a final answer before the
next request, look for **Correction**. A copy can remain even when the model
received the text, for example if the receipt was lost. Check the reply and
any actions first.

Open the copy. Once the turn ends, return to the same conversation and agent,
clear the message box and choose **Move to composer**. Edit the text and
decide whether to send it. If the original conversation cannot be confirmed,
copy the text manually. **Discard copy** removes the local reminder only.
Neither action starts a turn. A new question still follows your usual model,
approval and hold settings. [Workshop tasks](#return-a-workshop-correction-to-chat)
have a separate, explicit return action.

Copies normally last only in this tab. To keep readable text across reloads,
enable [encrypted recovery](#recover-unsent-text) before the interruption.
Opening a saved copy never resumes the request.

For clients, a successful `POST /chat/steer` includes a random `steering.queue`
for that live turn and a one-based `steering.position`. A terminal stream
event can report the same queue and `steering.consumed`, the number taken
from the front in order. Only clear a matching copy at or below that count.
Keep it when either receipt is missing. These fields contain no message text.

### Return a Workshop correction to Chat

1. Open a saved conversation and choose the agent. In the same browser,
   open **Workshop → Board tasks**. Check the conversation link notice
   before launching a task. Older tasks and tasks launched without a
   confirmed conversation support manual copying.
2. Select **Save correction** on the task. This shares up to 2,000 characters
   with everyone who can read the board. Keep private chat details out of it.
   The latest saved instruction can enter a planned run or one retry after
   a local model failure, within the original time limit. Saving alone
   starts no work and cannot change a request already sent.
3. Check the result. A receipt records which revision went to the model
   for that saved draft. Read the draft before applying it. A later correction
   stays available. If another window edited it, compare both versions before
   replacing the saved one.
4. To continue in Chat, stop the task or wait for it to finish. With the
   original conversation and agent selected, choose **Return to Chat** on
   a held correction. Open the unsent copy, choose **Move to composer** when
   the box is empty, edit and send when ready. No card or permission travels
   with the text. A second window cannot claim that revision again.

The board keeps the text after return. If the reply was lost, check Chat
first and copy the text manually if needed. The return link uses a random
value kept in this browser and checks the signed-in identity, agent and
exact conversation instance. Changing identity or clearing browser storage
can break the link. Treat the board as shared even when the link is unavailable.
Discarding a board correction cannot recall an earlier request or erase a
copy already moved into Chat.

### Read an interrupted answer after reopening

A question whose reply was cut off says so when you open the conversation again:
after a Stop, a lost connection, an error or a restart of the hub. For your own
questions in desktop Chat, `nerva chat -i` and an editor, the hub also keeps the
words that were already on screen. This is on by default.

| What you see under the question | What it means |
| --- | --- |
| **Saved interrupted text** | The reply stopped after these words. |
| **This reply was cut off. None of its text is saved.** | It stopped before a word was shown, or its text was not kept. |
| **This reply was still being written** | The hub was answering when the page read the chat. Refresh the saved messages for the rest. |

Check activity and approvals before you send the question again: a tool may
already have run. The text is only for you to read. It is not part of the
conversation, so the model does not know it, and it is in no summary, search or
later question. When a whole answer is saved, the hub removes it.

The terminal shows it when you resume a conversation or `/switch` to one, an
editor when it loads one, and the preview in **Sessions** under each question.
Conversations that move with `/undo`, `/branch` or `/compress` take it along for
the questions they keep. A question that `/compress` summarised keeps its
fragment in the original conversation.

What is kept, and what is not:

- At most 64 KiB for each reply, written to the checkpoint database on this hub
  about four times a second. If the hub is killed, the last quarter second can be
  missing. Recognised credentials are masked, and a last word that may be the
  start of one is left out.
- The newest eight interrupted replies of a conversation keep their words, the
  newest 64 the mark. Chat opens the latest 20 messages.
- Bank figures and answers from your private notes are never kept: the text ends
  before them. Some privacy checks hold a reply back until it is complete. If it
  is cut off then, there are no words to keep.
- A question sent with `POST /chat`, in Telegram or by voice is marked without its
  words. An image question is saved together with its answer, so an interrupted
  one is not in the saved conversation at all.
- Only the owner reads it. For someone who signs in with their own key nothing is
  kept unless they choose it, and then the owner can read it.
- Deleting the conversation or clearing its history removes it. Existing backups
  may hold earlier copies.

To keep no words, turn off **Save interrupted text to this hub** in **Options**:
this browser remembers it. For the terminal, editors and every browser, turn off
**Keep on this hub the words of a chat reply that was cut off** in the channel
settings (`channels.keep_interrupted_replies`). The question is still marked.

For API clients, `X-Nerva-Save-Partial` on `POST /chat/stream` decides for one
request: `0` keeps nothing, `auto` is the default described above, also for a
sign-in that is not the owner, and `1` keeps the words of ordinary typed text and
reports when they could not be saved. Without the header the owner's requests
count as `auto` and others as `0`. The owner's `GET /memory`,
`GET /sessions/{id}/view`, `POST /sessions/resume` and
`GET /sessions/{id}/transcript` can include an `interrupted_reply` object on a
user row. Show its `text` as plain text. It is empty when only the mark is kept.
`truncated` means that the saved words end early, `live` that the reply is still
being written.
Use the separate browser option below for unsent text.

### Read what a reply did, in order

Under a reply that did more than write, desktop Chat has the line **What this reply
did, in order**. It opens by itself while an approval in it waits for you. The list
holds, in the order they happened:

- each tool call, with its name and how it ended, never what it was given or answered;
- the model's own thinking, when the model sends it. LM Studio, Ollama, Anthropic and
  servers that speak OpenAI's format can. These are the model's words: they are not
  checked, are not part of the answer, and no later question brings them to a model;
- each approval the reply asked for. While it waits, it is the same entry the docket
  shows, with the same signature, and you can decide it here. Afterwards it says what
  became of it. The floating window sends you to the main one to decide.

The list grows while the reply is written, and is there again when you reopen the
conversation, also under a question whose reply broke off. Only the owner sees it. It
stays on this hub, is masked for credentials like the conversation, is copied when you
branch and is erased when you clear or delete the conversation. A reply made from your
private notes or bank figures keeps no thinking. A turn lists at most 200 steps and
keeps about 32,000 characters of thinking, and says when something was left out. The newest
200 turns of a conversation keep their steps.

To keep no thinking, turn off **Keep on this hub what a model said it was thinking** in
the channel settings (`channels.keep_model_thinking`). You still see it while the reply
is written. What was kept before stays until you clear that conversation.

For a client of the hub API: `"turn_events": true` in the body of `POST /chat/stream`
adds `turn_event` frames for the owner. Each has an `event` with its number `seq` and
its `kind`: `tool` (`tool`, `state`, `reason`), `thought` (`text`, `cut`) or `approval`
(`task_id`). A number sent again replaces the earlier row. The owner's `GET /memory`,
`GET /sessions/{id}/view` and `POST /sessions/resume` give the saved rows as `events` on
the reply, and `GET /sessions/{id}/turns/{exchange}/events` those of one turn, each
approval with its `status` now.

### Edit a message, or have it answered again

Point at one of your messages and choose **Edit and send again**, or open **More** under
a reply and choose **Answer again**. Nerva copies the conversation up to that
message into a new one, goes on there and sends the message like any other, to the agent
you are writing to. The first version is not changed. `/open` with the ID that Chat shows
takes you back to it.

- What the first reply did is not undone, and its tools may do it a second time. Chat
  says so before you go on. A request that still waits for your decision keeps waiting.
- Reminders and results that Nerva sent on its own since then come along, as with `/undo`.
- A message that came with a file, a picture, a page or a saved source cannot be sent
  again this way, because the attachment is not kept with it. Chat says so.
- **Answer again** sends only words you sent yourself. Words of somebody else can be
  edited and sent as yours.
- A message saved by a much older version has no such choice, and neither has a conversation
  imported from another tool or held by an editor.

For a client: `POST /sessions/{id}/revise` (owner) with the `exchange` of the message,
from the `end` frame or the saved rows, and `text` for new words. It answers
`session_id`, `session_instance` and the `text` to send there as an ordinary message.
Nothing is sent by the call itself.

### Check what an interrupted tool did

Together with the interrupted text the hub records short tool labels and
outcomes. Reopen the conversation as the owner. Look under the original
question for **Saved tool outcomes**, even if no reply text appeared. Under a
question that was answered in full, only what went to an approval is listed.
Check again after an approval or a delayed action. Opening history never
retries an action.

| What you see | What to do |
| --- | --- |
| Outcome unknown | Check the actual file, destination and activity before repeating anything. A worker can finish after Stop. |
| Read-only | The registered built-in only reads. Completion is still unconfirmed. |
| Awaiting approval | Review the matching task. Avoid submitting a second request. |
| Not run | The request was rejected or expired, and it had never started. Ask again if you still want it. |
| Started after approval | The task was started. Its effect is not verified. Check the task and the destination before repeating. |
| Verified file change | Nerva verified this attempt when it ran. Inspect the current file before relying on its contents. |
| Refused file change | This particular attempt was refused. Check other attempts separately. |

No row is also inconclusive. The hub needs a durable native question and
working checkpoint storage. Recovery covers calls through ToolRPC, including
the period before an approval decision. Other action paths can have separate
records. A normal handler return or a cancelled wait cannot establish whether
a change took effect. Every tool counts as able to change something unless it
is one of the reviewed built-in read handlers for files, echo and time. A
tool's own read-only claim does not change that. Custom names appear as a
generic tool. A tool cannot confirm its own write by putting a receipt in its
output.

For file writes, patches and deletes, reopening checks the signed origin and
a single matching signed mutation record in the local approval queue.
The web owner, conversation instance, original approval turn, task and
operation must agree. A missing, changed, expired or ambiguous association
can leave an unknown outcome. A crash between queuing and saving the task
link can do the same.

For any other tool that needs approval, such as an external MCP tool, a
terminal command or a paid image, reopening reads the matching task in the
same queue. **Not run** needs a durable mark that the task was never started,
for file changes too. A task that started and was refused later still reads as started; a file change
that started and left no recorded result stays unknown. A task that is approved but has not started yet
stays unknown too, because it can still run.
So does a task you edited before approving, and a request that was queued by a
hub from before this check. A queue without a signing key confirms none of
these outcomes.

Ordinary requests retain their existing permissions. A user-tier request can leave an owner-visible warning without an owner
approval link. No new approval is granted by enabling recovery.

A client that sends `X-Nerva-Save-Partial: 1` gets the outcomes only with
`X-Nerva-Save-Tool-Outcomes: 1` beside it, and then also those of answered
questions. With `auto` they come along. Owner history can include `tool_outcomes` on a user row, with a
short `tool`, an `outcome` and an optional `task_id`. Keep this display
data outside subsequent prompts, summaries and replay. The recovery table
stores identifiers and classifications without tool arguments, file paths
or results. Normal activity and approval retention still apply separately.

The hub keeps at most eight recent questions with tool attempts per chat.
After 32 attempts on one question the display ends with a generic unknown
warning. Desktop history opens the latest 20 turns. Clearing history or
deleting the conversation removes its live recovery records. A backup can
still contain earlier copies.

### After Stop, new messages wait

Pressing **Stop** ends the reply and pauses that chat for you. What you write
there next, and any message that was still waiting behind the reply, is kept on
the hub instead of being run. Nerva answers each one once: *Held, not sent
(#1)*. Nothing is sent until you say so.

Above the message box, **Messages waiting on the hub** lists them:

- **Send this message** sends one, once. The others keep waiting. Sending the
  last one ends the pause.
- **Discard** removes one without sending it.
- **Resume chat** lets new messages run again. It sends nothing: what waits
  stays until you send or discard it.

The list is kept with the conversation on the hub, so another window, a reload,
the terminal, Telegram and a restarted hub all show the same one. If two
windows send the same message at the same moment, one turn runs and the other
window is told that it was already sent. A message goes to the agent it was
written for, with the words you saw. If you chose another recipient meanwhile,
the page asks you to choose that agent again first.

| Where | Stop and pause | List | Send one | Change one | Drop one | Resume |
| --- | --- | --- | --- | --- | --- | --- |
| Desktop Chat | **Stop** | above the message box | **Send this message** | **Edit** | **Discard** | **Resume chat** |
| `nerva chat -i` | `Ctrl+C` | `/queue` | `/queue send 1` | `/queue edit #1 new words` | `/queue drop #1` | `/queue resume` |
| Telegram, or typed in Chat | `/stop` | `/queue` | `/queue send 1` | `/queue edit 1 new words` | `/queue drop 1` | `/queue resume` |

`/stop` also engages the emergency stop for autonomous work, and it does not
wait for the reply it is meant to stop. `/resume` lifts that and the pause
together. `/queue hold <message>` keeps a message unsent on purpose, without a
Stop. In a group, `/stop` pauses the chat for you; other people's messages
still get an answer.

A few things to know:

- **Commands still work in a paused chat**: `/status`, `/title` or `/approve`
  act at once. `/plan` with an instruction, a skill and a bundle ask the model,
  so they wait. `/retry` sends the stopped message again and, when nothing
  waits, ends the pause.
- **A message with an attachment, an image or a reviewed source cannot wait.**
  It is not sent, and the answer says so, also when it was already waiting
  behind the reply you stopped. Resume the chat first.
- **If a message was sent and its reply was cut off**, for example because the
  hub stopped, the list says so. It may have had effects. Check the
  conversation and activity; it is never sent again by itself.
- **Pressing Stop while the hub is out of reach**: the page and the terminal
  offer the Stop again until the hub answers, then say what happened. The page
  does so while it stays open, the terminal for up to 5 minutes. Until then the
  hub can go on with the reply. A message you type in that chat meanwhile waits in
  the page, and goes to the list on the hub, still unsent, once the hub answers.
  In the terminal it waits there, with what was queued before the Stop, until you
  press Enter after the hub has answered.
- At most 32 messages wait per conversation, each up to 32 KB. A further one is
  neither sent nor kept, and Nerva says so.
- `/undo`, `/retry`, `/compress` and `/new` move a chat to another conversation,
  and what waits goes along. After `/new` the chat is no longer paused. If you
  type one of them in Telegram while Telegram shares the desktop's conversation, the
  messages stay in the one the desktop shows. `/branch` and `/open` leave them
  where they are; `/queue` names conversations where more of yours wait.
- A chat where messages wait, or that is paused, is not reset by time. Deleting
  or forgetting a conversation removes what waits in it.
- A message for a strictly local agent is neither shown nor sent through
  Telegram. It waits in Nerva's own window or terminal.
- Only you see and send your messages. Another sign-in has its own list and is
  not paused by yours.
- **Stop** in an editor connected through `nerva acp` ends the turn without a
  pause. `/loop`, reminders and jobs follow their own controls and the
  emergency stop. Requests to the OpenAI-compatible API are not held.

To go back to a Stop that only stops, turn off **After Stop, keep new messages
in that chat waiting** in the channel settings (`channels.hold_after_stop`).

Stop, send, edit, discard and resume are written to the signed intent log with the
conversation and the door they came from, without the words of any message.

### Queue, change and steer while a reply runs

While a reply is being written, type the next message and choose what happens
to it:

- **Send** (**Trimite**) sends it to the hub now. It runs after the current reply and cannot be
  changed any more.
- **Hold** (**Păstrează**) keeps it unsent. It waits above the message box until
  you choose **Send this message**. Nothing sends it by itself.
- **Steer** (**Ghidează**) gives it to the reply that is running. See
  [Correct a running local reply](#correct-a-running-local-reply).
- **Redirect** (**Schimbă direcția**) stops the model at once, and the same reply goes on with your
  words. What its tools did stays; a tool that is running finishes first. In `nerva chat -i`, on Telegram
  and in Chat, `/redirect <message>` does the same.

A held message offers **Edit** (**Editează**), also while the reply runs. It
keeps its number, its agent and its place. If it was sent, removed or changed in
another window before you saved, the page says so and your new words stay on
screen. **Steer with this** (**Ghidează cu acesta**) gives a held message to the running reply and removes it
from the list once the hub accepted it. Only plain text can be held, and an
edit follows the same rule: no command and no `@file:` or `@url:` reference.

In Telegram and in Chat, `/queue hold <message>` and `/queue edit 1 <new words>`
do the same and answer while the reply runs. In `nerva chat -i`, a message typed
during a reply waits in the terminal and is sent when the reply ends;
`/queue edit 1` takes it back into your draft. `/queue edit #1 <new words>`
changes one that waits on the hub.

### Hold every follow-up while a reply runs

In **Options**, enable **Hold follow-ups** before typing a second question.
Then a message typed while a reply runs is not sent after it; it waits in the
same list, for every window. Only plain typed text can wait. This option starts
off in each new tab.

In a new chat that has no saved conversation yet, or with a hub that cannot
keep messages, they wait in this tab instead, under **Held follow-ups**. That
list is lost on reload, when the tab closes and when the sign-in changes, so
copy what you need. If the recipient or conversation changed, review and copy
the text before discarding it.

### Hold messages from a client

`POST /chat/interrupt` takes `hold: true` beside `turn_id` or `session_id`, and
answers `held`. The hold is saved before the turn is stopped. Without it, Stop
works as before. In a paused conversation `POST /chat` and the `end` event of
`POST /chat/stream` answer with `held`: `state`, `id`, `number` and `waiting`.
`held` and `already_held` mean that the message waits; `already_sent`,
`unconfirmed`, `dropped`, `full` and `refused` say why nothing ran. Sending the
same text with the same `X-Nerva-Turn-Id` again returns the first receipt.

| Request | What it does |
| --- | --- |
| `GET /chat/held?session_id=` | Your own waiting messages in this conversation, and whether it is `paused`. |
| `POST /chat/held` | Keeps `text` for `agent` unsent. The same `request_id` keeps it once. |
| `POST /chat/stream` or `/chat` with `held_id` | Sends that message. `message` and `agent` must be the ones listed, else 409 `held_message_changed`. If it is edited while the send waits behind a reply, it is not sent: `held.state` is `changed` and it still waits. |
| `POST /chat/held/{id}/edit` | New words (`text`) for a message that still reads `was`. Else 409, with `held.state` `changed`, or what became of it. |
| `POST /chat/held/{id}/drop` | Removes one. A message being answered is not touched. |
| `POST /chat/held/resume` | New messages run again. |

### Recover unsent text

In desktop Chat, open **Options → Recover unsent text**. Enter a separate
passphrase of at least 12 characters, choose **Start saving** and wait for
the stop button before closing the dialog. Saving starts off. It stops on
reload or a change of recipient, conversation or conversation instance.
While enabled, it also saves unconfirmed corrections, labelled separately
from ordinary follow-ups. A saved copy can outlive a later confirmation.
If a first send assigns the chat an ID, enable saving again in that chat.
Wait for **Unsent text saved** before leaving. Text typed during a pending
or failed write may be missing. A stale copy can include a message already sent.

After reopening, use the same browser profile and site address. Select the
copy by its start time, enter the passphrase and choose **Unlock**. Check
the displayed chat and recipient against history. Select and copy the text
you need. Unlocking leaves your current typing untouched and sends nothing.
Of the files, images and vault notes that were attached to the draft the copy
holds only the names. **Unlock** lists them as lost, so attach them again. The
live queue, permissions and reply settings are omitted too. Start saving again
if needed.

Each activation writes a separate encrypted copy. Clearing all text
and attachments while saving removes its copy. Stopping keeps the last saved
copy. Use **Delete copy** and confirm to remove one, including after deleting a conversation
or signing out. Deleting the active copy stops its writer. Deletion in another
tab can take a moment to appear. Clear browser site data to remove all
copies along with other site settings.

Use a trusted browser on localhost or HTTPS with Web Crypto, Web Locks and
persistent site storage. The recovery feature writes only to browser local
storage. Nerva does not keep the passphrase. Anyone with browser access
can see times, counts and approximate sizes, delete copies or try passwords
offline. Use a long unique phrase and check browser password manager settings.
Encryption cannot protect an unlocked page or compromised browser. A lost
phrase, private browsing, quota limits or eviction can prevent recovery.

The format uses PBKDF2-SHA256 with 600,000 iterations and a fresh salt per
activation, then AES-GCM with a new random nonce per write. A copy holds
at most 1,000 waiting texts and 1,000,000 bytes of serialized content.
Keep separate backups of important work.

### When no model answers

If the program that serves your local model is not running, the reply says so
and the chat offers what to do under it. **Ask again** sends the same question
once more, to the same agent in the same conversation. **Open Model setup in a
new tab** lets you choose another model and keeps your draft. Nothing is sent
until you choose. A command, a spoken question and a question with a file,
an image or a reviewed source have no **Ask again**: send them yourself. The
same holds when a tool already ran for the question, or a step of it waits for
your approval: the chat then asks you to check what was done first. The offer
is for the newest question and goes away when the page is reloaded.

While the hub believes that the local server runs, a question that fails there is
answered by a cloud model only if you made [a list of stand-ins](model-fallbacks.md).
That changes within five minutes: the hub then knows that no local model runs, and
a saved key can be enough. With one for Gemini, or with a provider you chose, most
agents send their next question there, and the first answer in the conversation says
so. To keep them here, set `llm.cloud_fallback` to `never`. Vision, Steve and Athena
are made for a provider and use theirs all the same; `NERVA_STRICT_LOCAL=1` stops
every agent.

### When a conversation is replaced

A conversation can be deleted and recreated with the same ID. Desktop Chat
also checks the instance returned with the selected history. A held question
keeps its original instance. It cannot follow a replacement automatically.
If the hub refuses a plain text send, choose **Open current chat**, check the
recipient and review the recovered text. Only a deliberate send submits it.
When an older hub cannot confirm a selected chat, update the hub and reload
after saving your drafts.

API clients can pass `expected_session_instance` alongside `session_id` on
`/chat` and `/chat/stream`. Use the `session_instance` from the history or
reply. An early mismatch returns HTTP 409 with `session_replaced`. A queued
stream may end with a `session_replaced` event. Clients that omit the field
retain their previous behavior. This check covers admission. It cannot undo
work already started. If the replay connection closes after a replacement,
check activity before retrying. The hub withholds replay when its binding
changes, so the client may never receive the refusal.

### What survives

The page submits one prompt. On a broken stream it asks for events after
the last complete event it handled. The hub keeps the same producer and
turn ID. A new reader replaces a half-open reader. An unexpected sequence, a
reply kept too long or a missing conversation ends recovery without executing
the prompt again. Clients that do not send `X-Nerva-Reconnect` still cancel
generation on disconnect.

The hub keeps at most 16 such streams per process and at most 2 MiB or
2,048 numbered frames per stream, whichever limit is reached first. A slow
reader can lose the ability to replay an older prefix. A single oversized
frame or overflowing progress queue can interrupt delivery. This buffer
lives in memory. Normal chat history and activity records keep their usual
retention. A reload keeps the reply. Restarting the hub or switching workers
loses it. Use a single hub process for this option.

### HTTP contract

Send a fresh random 32-byte lowercase hex value in `X-Nerva-Reconnect`
alongside the normal `X-Nerva-Turn-Id` on `POST /chat/stream`. Keep both
out of URLs, logs and persistent storage. An accepting hub replies with
`X-Nerva-Reconnect: 1` and SSE IDs starting at 1. Comments are keepalives.

The routes for a reviewed image question, `POST /api/vlm/composer/chat-prepared`,
`/selected-chat` and `/describe-prepared`, take the same two headers and then
answer with the same kind of stream in place of one JSON object. Its `end` event
has the answer in `text` and an `image` object with the model, backend and
destination, or with `error`. In `GET /chat/stream/live`, `saves: false` marks
an answer that is not among the saved messages. Without the headers these
routes answer with JSON as before and stop when the client goes away.

Use the same credentials, CSRF protection and two private headers on
`POST /chat/stream/resume`. Supply `Last-Event-ID` as a decimal cursor,
starting at zero if no frame arrived. Send no prompt. A 404 means the
stream is unavailable to this caller. A 409 can mean the cursor is outside
the retained window. On completion or abandonment, send the same credentials
and private headers to `POST /chat/stream/discard` to release the buffer
and cancel remaining work.

The [incomplete turn tests](../tests/test_h678_incomplete_turns.py) cut a reply
off before its last word, compress the conversation, restart the hub and find the
words once, under a question that is marked. The
[Stop test](../tests/test_h395_stop_while_disconnected.py) does the whole journey
with no option turned on. The
[interrupted reply tests](../tests/test_interrupted_reply.py) reopen both
local databases after a stopped chat and a later approved file write. The
[storage tests](../tests/test_interrupted_reply_store.py) also exit the process
inside a handler after it writes a disposable marker. The outcome stays
unknown without a trusted receipt. The desktop trial checks an approval
before and after the worker changes a temporary file and stops a separate
turn after the model receives the clock result.

The [server regressions](../tests/test_chat_reconnect.py) exercise disconnect,
ordering, Stop, expiry, erasure, identity changes and a lost final frame after
a recorded effect. The [desktop trial](../frontend/e2e/routing-consent.spec.ts)
cuts the reply after visible text, refuses the first resume attempt and checks
the reconstructed text before releasing the final confirmation. After reload
it checks the same saved reply and one request to the loopback model. A second
trial breaks the stream before the first word appears. These cover
short interruptions for H140 and H177. The [socket regressions](../tests/test_h177_reconnect_replay.py)
cut a real TCP connection under the two-way connection, `nerva chat` and
`nerva acp`, or lose the hub's bytes without closing it, and compare the reply
event by event. A separate H060 and H395 trial sends
two questions behind a running reply, cuts the reply during Stop, checks the
interruption receipt and finds both waiting on the hub in two tabs. Both tabs
send the same one; the model and history each see it once. The trial then
reloads, finds the other one still waiting, and unlocks the encrypted copy of
the draft. The [hold tests](../tests/test_h060_hold_after_stop.py) do the same
over the chat routes, Telegram and the terminal, with a second hub started on
the same files. The
[SW-03 trial](../frontend/e2e/sw03-finish-and-resume.spec.ts) kills the hub after
a Stop with two questions waiting, an unfinished draft and an attached file, and
starts it again on the same address. The open tab and a chat opened again both
show the two questions, which the hub kept. The open tab also keeps the draft and
the file. A chat opened again shows the saved conversation and the fragment,
recovers the draft and names
the lost file. The model server counts one request for each question that was
released by hand and none for the restart, besides the single token the hub asks
for to have the model loaded. Attachment contents, actions outside ToolRPC and native
mobile remain open. Further trials reload the page, open another window and
move to the floating window with one reply running and one question waiting,
and compare both replies with the saved text. Another reloads the page during
an image question and checks the answer and one request to the model. The
floating window trials use two browser pages in place of the desktop shell. The follow-up controls
can be reverted separately from reconnect. Neither needs a storage migration.
