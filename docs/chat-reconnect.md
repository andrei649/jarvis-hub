# Recover a short break in a desktop text reply

In desktop Chat, open **Options** and enable **Reconnect text replies**.
The choice resets on reload. It applies to ordinary typed text. Voice, images,
reviewed sources and attachments keep their existing delivery behavior.
The commands `/reset` and `/undo` use the ordinary stream because they can
change the conversation while a reply is running.

With this option on, a model or tool can keep working for up to ten seconds
after the hub detects a disconnect. A silent socket can take longer to detect.
Use **Stop** to interrupt deliberately. An action already in progress may
still finish. If recovery fails, inspect the conversation, approvals and
activity before deciding whether to send another message.

### Resume the same reply

Leave the tab open. When you see **Reconnecting to the same reply**, Nerva
asks for the text and events after the last one it received. You can still
choose **Stop**. If the reply is unavailable or the retry window ends, read
the visible fragment and check history and activity. An action may have
finished even if its confirmation never arrived.

Some replies appear all at once. For example, when Nerva needs the complete
text to check for private values, it can wait until generation finishes
before displaying the first word. Reconnection also works during that wait.

The desktop retries a broken connection or a temporary gateway error on
resume for up to ten seconds. It respects a server request to wait. Getting
another numbered event gives a later interruption a fresh window. Empty
connections do not extend it. If the first request returns a gateway error
(502 or 504), the desktop can look for that same turn even before seeing
any text. It never submits the prompt again during recovery.

This works in the original tab while the hub still has the reply in memory.
After a reload, open history for a completed reply. To keep unfinished text
on the hub, enable the separate interrupted-text option before starting.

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
changing accounts. Browsers may skip the prompt before leaving. A disconnected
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

### Open the same chat in another window

In a saved conversation, choose **Options → Open chat in a new window**.
Allow pop-ups for your hub if the browser blocks it. The new window opens
the saved conversation and checks that the selected agent is still available
to the signed-in user. Your unsent draft stays in the original window.

Use **Options → Refresh saved messages** to see replies saved in the other
window without losing what you are typing. Refresh reads the latest 20
messages. Check any unfinished reply before refreshing. A live stream and
its Stop control stay in the window where you sent the question.

Opening, refreshing or reloading a paired window does not select a new
default chat on the hub or unarchive a conversation. **Resume** in Sessions
still does both when needed. If a conversation was deleted or replaced,
check the notice and choose what to open. If a reply is still running, wait
for it to finish and refresh again.

The two windows share the browser's sign-in. Each keeps its own selection
in tab storage. The new window receives the conversation identifier, its
instance and the saved recipient choice. The address contains none of them.
Closing a window can lose unsent text. Enable [encrypted draft recovery](#recover-unsent-text)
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

In desktop Chat, open **Options** and enable **Save interrupted text to this hub**.
This separate choice starts off in each tab and works with or without reconnect.
Use it only if the hub owner may read the reply. The hub writes visible text
locally as the model answers. It removes the temporary copy when the ordinary
answer is saved. A stopped turn, a lost connection or a hub restart can leave
a fragment beside the original question.

Reopen the conversation as the owner. Look for **Saved interrupted text**.
The text may still be arriving in another window. Check activity and approvals
before sending another request. A tool may already have run. Reading a fragment
does not continue the model, repeat the question or add the fragment to future
model context.

Only eligible typed chat on an updated hub supports this option. Commands,
attachments and explicitly reviewed context are outside this path. The hub
needs a saved native question and the same conversation instance. Some providers
or privacy checks hold the entire answer until completion. This can happen when
the hub stores a provider key. Stop reports when it could not confirm any saved
text. Hidden output stays out of the fragment. The hub stores
up to 64 KiB of the visible prefix per question in the local checkpoint database.
Only recent questions can show fragments. The hub retains up to eight entries
per conversation and desktop history opens the latest 20 turns. A completed
answer takes precedence. Closing the tab resets the option. Delete the
conversation to remove its fragments from the live database. Existing backups
may retain earlier copies. Save important work separately.

API clients opt in per request with `X-Nerva-Save-Partial: 1` on
`POST /chat/stream`. Older hubs ignore the header. Owner responses from
`GET /memory` and `POST /sessions/resume` may include an `interrupted_reply`
object on the corresponding user row. Render its `text` as plain text, indicate
`truncated` when true and keep the fragment out of answer actions. The live stream ends on reload.
Use the separate browser option below for unsent text.

### Check what an interrupted tool did

On an updated desktop and hub, **Save interrupted text to this hub** also
records short tool labels and outcomes on eligible typed requests. Reopen
the conversation as the owner. Look under the original question for
**Saved tool outcomes**, even if no reply text appeared. Check again after
an approval or a delayed action. Opening history never retries an action.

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

Updated clients send both `X-Nerva-Save-Partial: 1` and
`X-Nerva-Save-Tool-Outcomes: 1`. The text header alone keeps its original
meaning. Owner history can include `tool_outcomes` on a user row, with a
short `tool`, an `outcome` and an optional `task_id`. Keep this display
data outside subsequent prompts, summaries and replay. The recovery table
stores identifiers and classifications without tool arguments, file paths
or results. Normal activity and approval retention still apply separately.

The hub keeps at most eight recent questions with tool attempts per chat.
After 32 attempts on one question the display ends with a generic unknown
warning. Desktop history opens the latest 20 turns. Clearing history or
deleting the conversation removes its live recovery records. A backup can
still contain earlier copies.

### Keep follow-ups unsent

In **Options**, enable **Hold follow-ups** before typing a second question.
It works with or without reconnect. When the button says **Hold**, the
message stays in this tab. The first message after Stop also waits. Open a
held message to check its text, agent and conversation. Once the active
reply ends, choose **Send this follow-up** or discard it. Sending one leaves
the others waiting and preserves a separate draft in the composer.

Only plain typed text can wait. If a message needs attachments, a command,
a direct reply or reviewed context, finish the held items first. Voice,
steering and other clients have separate controls. Messages already sent
before enabling this option may still run. Check activity after Stop.

Copy anything you need before reloading, closing the tab or changing
accounts. Those actions lose the held list. If the recipient or conversation
changed, or the first turn never established a session, review and copy the
text before discarding it. This option starts off in each new tab.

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
Reattach files and review context separately. The live queue, permissions,
attachment contents and reply settings are omitted. Start saving again if needed.

Each activation writes a separate encrypted copy. Clearing all text while
saving removes its copy. Stopping keeps the last saved copy. Use **Delete
copy** and confirm to remove one, including after deleting a conversation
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
turn ID. A new reader replaces a half-open reader. An unexpected sequence,
expired window or missing conversation ends recovery without executing the
prompt again. Ordinary clients still cancel generation on disconnect.

The hub keeps at most 16 such streams per process and at most 2 MiB or
2,048 numbered frames per stream, whichever limit is reached first. A slow
reader can lose the ability to replay an older prefix. A single oversized
frame or overflowing progress queue can interrupt delivery. This buffer
lives in memory. Normal chat history and activity records keep their usual
retention. Reloading the page, restarting the hub or switching workers loses
the connection. Use a single hub process for this option.

### HTTP contract

Send a fresh random 32-byte lowercase hex value in `X-Nerva-Reconnect`
alongside the normal `X-Nerva-Turn-Id` on `POST /chat/stream`. Keep both
out of URLs, logs and persistent storage. An accepting hub replies with
`X-Nerva-Reconnect: 1` and SSE IDs starting at 1. Comments are keepalives.

Use the same credentials, CSRF protection and two private headers on
`POST /chat/stream/resume`. Supply `Last-Event-ID` as a decimal cursor,
starting at zero if no frame arrived. Send no prompt. A 404 means the
stream is unavailable to this caller. A 409 can mean the cursor is outside
the retained window. On completion or abandonment, send the same credentials
and private headers to `POST /chat/stream/discard` to release the buffer
and cancel remaining work.

The [interrupted reply tests](../tests/test_interrupted_reply.py) reopen both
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
short interruptions for H140 and H177. A separate H060 and H395 trial holds
two questions, cuts the reply during Stop, checks the interruption receipt
and releases only the second question. Its model and history each see that
question once. The same trial reloads, unlocks the remaining question and
draft, then deletes the copy with new typing intact. Attachment recovery,
other clients, already submitted queues, actions outside ToolRPC and native
mobile remain open. The follow-up controls
can be reverted separately from reconnect. Neither needs a storage migration.
